"""Start local implementation and maintenance workers only for submitted work."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
from urllib.parse import urlsplit

import httpx
from starlette.responses import JSONResponse


ROLES = {"implementation": ("IMPLEMENTATION", "2030", 3),
         "garbage_collector": ("GARBAGE_COLLECTOR", "2047", 1)}
IDLE_SECONDS = 90


def loopback_port(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
            or parsed.username or parsed.password or parsed.path not in {"", "/"}
            or parsed.query or parsed.fragment):
        raise ValueError("Use a local loopback worker URL with a port.")
    return str(parsed.port)


class Worker:
    def __init__(self, root, url, slots, role):
        self.root, self.url, self.slots, self.role = root, url, slots, role
        dedicated = root / "langgraph-collector.json"
        self.config = dedicated if role == "garbage_collector" and dedicated.is_file() else root / "langgraph.json"
        self.port = loopback_port(url)
        self.process = None
        self.last_activity = 0
        self.lock = asyncio.Lock()
        self.last_pool = None

    async def online(self, client):
        try:
            return (await client.get(self.url + "/info")).is_success
        except httpx.RequestError:
            return False

    async def wake(self):
        async with self.lock, httpx.AsyncClient(timeout=2, trust_env=False) as client:
            self.last_activity = monotonic()
            if await self.online(client):
                return
            if self.process is not None:
                await self.stop()
            self.process = await asyncio.to_thread(self.launch)
            for _ in range(30):
                if self.process.poll() is not None:
                    break
                if await self.online(client):
                    return
                await asyncio.sleep(.5)
            await self.stop()
            raise RuntimeError("The requested worker did not become ready.")

    def launch(self):
        env = {"GITDOC_DEV_GITHUB_WRITES": "0", "GITDOC_DEV_GC_WRITES": "0"}
        if self.role == "implementation":
            env["GITDOC_DEV_WORKERS"] = "codex"
            env["GITDOC_DEV_PYTHON"] = os.environ.get("GITDOC_DEV_PYTHON", sys.executable)
        folder = self.root / ".langgraph_api"
        folder.mkdir(mode=0o700, exist_ok=True)
        with (folder / "on-demand.log").open("ab") as log:
            return subprocess.Popen(
                [str(Path(sys.executable).with_name("langgraph")), "dev", "--config", self.config.name, "--host", "127.0.0.1",
                 "--port", self.port, "--n-jobs-per-worker", str(self.slots), "--no-browser", "--no-reload"],
                cwd=self.root, env=os.environ | env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
            )

    async def stop(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            await asyncio.to_thread(self.process.wait, timeout=15)
        self.process = None

    async def park_if_idle(self, confirm=None):
        async with self.lock:
            if self.process is None:
                return
            if self.process.poll() is not None:
                self.process = None
                return
            if monotonic() - self.last_activity < IDLE_SECONDS:
                return
            try:
                async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
                    response = await client.post(self.url + "/threads/search", json={"status": "busy", "limit": 1})
                    response.raise_for_status()
                    active = response.json()
            except (httpx.HTTPError, ValueError):
                return
            if active:
                self.last_activity = monotonic()
            elif confirm is None or await confirm(self):
                await self.stop()


def configured_workers():
    if os.environ.get("GITDOC_DEV_GITHUB_WRITES") != "1":
        return {}
    workers = {}
    delivery = loopback_port(os.environ.get("GITDOC_DEV_DELIVERY_URL", "http://127.0.0.1:2029"))
    ports = {delivery}
    for role, (key, default, slots) in ROLES.items():
        if path := os.environ.get(f"GITDOC_DEV_ON_DEMAND_{key}_DIR"):
            root = Path(path).resolve(strict=True)
            url = os.environ.get(f"GITDOC_DEV_{key}_URL", f"http://127.0.0.1:{default}").rstrip("/")
            worker = Worker(root, url, slots, role)
            if not worker.config.is_file() or worker.port in ports:
                raise ValueError("Configure a distinct port and a LangGraph directory for each on-demand worker.")
            if role == "garbage_collector" and "gitdoc_garbage_collector" not in json.loads(
                    worker.config.read_text(encoding="utf-8")).get("graphs", {}):
                raise ValueError("The collector config must register the garbage collection graph.")
            ports.add(worker.port)
            workers[role] = worker
    return workers


async def wake_worker(request):
    if (request.client is None or request.client.host != "127.0.0.1"
            or request.headers.get("x-gitdoc-worker-request") != "1"):
        return JSONResponse({"error": "Local worker endpoint."}, status_code=403)
    worker = getattr(request.app.state, "on_demand", {}).get(request.path_params["role"])
    if worker is None:
        return JSONResponse({"error": "Worker is not managed on demand."}, status_code=404)
    try:
        await worker.wake()
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return JSONResponse({"error": "Worker could not start."}, status_code=503)
    return JSONResponse({"url": worker.url}, headers={"Cache-Control": "no-store"})


def wake(delivery_url, role, target_url):
    loopback_port(delivery_url)
    loopback_port(target_url)
    if role not in ROLES:
        raise ValueError("Unknown GitDoc worker role.")
    with httpx.Client(timeout=35, trust_env=False) as client:
        response = client.post(f"{delivery_url.rstrip('/')}/gitdoc-worker-wake/{role}",
                               headers={"X-GitDoc-Worker-Request": "1"})
        if response.status_code == 404:
            return  # Existing unmanaged hosts remain usable.
        response.raise_for_status()
        if response.json().get("url") != target_url.rstrip("/"):
            raise ValueError("The delivery server did not wake the requested worker URL.")
