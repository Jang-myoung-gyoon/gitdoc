"""Read the GitDoc worker pools for the local progress page."""

import asyncio
import os
from pathlib import Path
from uuid import UUID

import httpx
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route


DEFAULT_POOLS = {"2029": "배포", "2030": "구현"}
GRAPHS = {"gitdoc_workflow", "gitdoc_development"}
STAGES = {"design": "설계", "implementation": "구현", "verification": "검증", "deployment": "배포 준비"}
FINISHED = {"released": "공개 출시 완료", "features_merged": "GitHub 병합 완료",
            "queue_empty": "처리할 PR 없음", "cancelled": "취소",
            "handoff_already_integrated": "이미 반영된 후보"}
NO_STORE = {"Cache-Control": "no-store"}


async def progress(_request):
    return FileResponse(Path(__file__).with_name("progress.html"), media_type="text/html", headers=NO_STORE)


def worker_ports(request):
    configured = os.environ.get("GITDOC_DEV_PROGRESS_PORTS")
    if configured is None:
        ports = list(DEFAULT_POOLS)
        if getattr(request.app.state, "include_local_worker", False) and (server := request.scope.get("server")):
            ports.append(str(server[1]))
    else:
        ports = configured.split(",")
    result = {}
    for port in map(str.strip, ports):
        if port.isascii() and port.isdecimal() and 1 <= len(port) <= 5 and 1 <= int(port) <= 65535:
            result[str(int(port))] = None
    return list(result)


def snapshot_path(thread_id):
    return f"/threads/{thread_id}/state?subgraphs=true"


def summarize(thread, snapshot, run):
    values = dict(snapshot.get("values") or thread.get("values") or {})
    node_names = set()
    tasks = []
    while snapshot:
        node_names.update(snapshot.get("next") or ())
        current = snapshot.get("tasks") or []
        tasks.extend(current)
        snapshot = next((task["state"] for task in current if isinstance(task.get("state"), dict)
                         and "values" in task["state"]), {})
        values.update(snapshot.get("values") or {})
    status, state = values.get("status"), thread.get("status")
    receipt = values.get("github_merge") or values.get("github_release") or {}
    if state == "error":
        kind, detail = "blocked", "실행 오류"
    elif state == "busy":
        kind, detail = ("queued", "워커 배정 대기") if run.get("status") == "pending" else ("running", "")
    elif state == "interrupted":
        detail = receipt.get("detail") or {
            "release_gate": "로컬 후보 인계 대기", "design_review": "설계 조사 확인 대기",
        }.get(next((name for name in ("release_gate", "design_review") if name in node_names), ""),
              "재개 조건 확인 대기")
        kind = "waiting"
    elif status in FINISHED:
        kind, detail = "complete", FINISHED[status]
    elif status in {"handoff_needs_review", "handoff_retryable"}:
        kind, detail = "blocked", (values.get("handoff_receipt") or {}).get("detail", "후보 인계 중단")
    elif status == "ready_for_release_handoff":
        kind, detail = "candidate", "로컬 검증 완료 · GitHub 검토 후보"
    else:
        kind, detail = "queued", "실행 시작 대기"
    implementation = values.get("implementation") or {}
    active_roles = {task["name"].removeprefix("implement_") for task in tasks
                    if task["name"].startswith("implement_") and not task.get("interrupts")}
    if state != "busy":
        active_roles.clear()
    metadata = thread.get("metadata") or {}
    return {
        "source_thread": (values.get("candidate_handoff") or {}).get("thread"),
        "title": str(metadata.get("title") or values.get("task") or "제목 없는 실행")[:220],
        "stage": STAGES.get(values.get("stage"), ""),
        "kind": kind, "detail": str(detail)[:300], "updated": thread.get("updated_at") or "",
        "roles": [{"role": item["role"], "state": "complete" if implementation.get(item["role"], {}).get("passed")
                   else "running" if item["role"] in active_roles else "waiting"}
                  for item in values.get("work_items") or []],
    }


async def load_pool(client, port, slots):
    base = f"http://127.0.0.1:{port}"
    pool = {"label": DEFAULT_POOLS.get(port, f"워커 {port}"), "port": port, "runs": []}

    async def get(path):
        async with slots:
            response = await client.get(base + path)
            response.raise_for_status()
            return response.json()

    async def run_status(thread):
        try:
            thread_id = str(UUID(thread["thread_id"]))
        except (TypeError, ValueError, KeyError):
            return None
        try:
            snapshot = await get(snapshot_path(thread_id))
            runs = await get(f"/threads/{thread_id}/runs?limit=1") if thread.get("status") == "busy" else []
            result = summarize(thread, snapshot, runs[0] if runs else {})
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            result = {"title": str((thread.get("metadata") or {}).get("title") or "실행 상태 확인 불가")[:220],
                      "stage": "", "kind": "unavailable", "detail": "이 실행의 상태를 읽을 수 없습니다.",
                      "roles": [], "updated": thread.get("updated_at") or ""}
        return result | {"thread": thread_id, "url": f"/gitdoc-progress?worker={port}&thread={thread_id}"}

    threads = []
    try:
        for offset in range(0, 1000, 100):
            async with slots:
                response = await client.post(base + "/threads/search", json={"limit": 100, "offset": offset})
                response.raise_for_status()
                rows = response.json()
            threads.extend(row for row in rows if (row.get("metadata") or {}).get("graph_id")
                           in GRAPHS)
            if len(rows) < 100:
                break
        else:
            pool["partial"] = True
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pool["partial" if threads else "unavailable"] = True
    pool["runs"] = [row for row in await asyncio.gather(*(run_status(thread) for thread in threads)) if row]
    return pool


async def workers(request):
    slots = asyncio.Semaphore(12)
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        pools = await asyncio.gather(*(load_pool(client, port, slots) for port in worker_ports(request)))
    handoffs = {row["source_thread"]: row for pool in pools for row in pool["runs"]
                if row.get("source_thread")}
    for pool in pools:
        for row in pool["runs"]:
            if row["kind"] == "candidate" and (delivery := handoffs.get(row["thread"])):
                row["handoff_url"] = delivery["url"]
                row["detail"] = "로컬 검증 완료 · 배포 인계됨"
    return JSONResponse({"pools": pools}, headers=NO_STORE)


async def worker_run(request):
    port = request.query_params.get("worker")
    try:
        thread_id = str(UUID(request.query_params.get("thread", "")))
        if port not in worker_ports(request):
            raise ValueError
    except ValueError:
        return JSONResponse({"error": "Invalid worker or run."}, status_code=400, headers=NO_STORE)
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            response = await client.get(f"http://127.0.0.1:{port}" + snapshot_path(thread_id))
            response.raise_for_status()
            data = response.json()
            if (data.get("metadata") or {}).get("graph_id") not in GRAPHS:
                thread = await client.get(f"http://127.0.0.1:{port}/threads/{thread_id}")
                thread.raise_for_status()
                if (thread.json().get("metadata") or {}).get("graph_id") not in GRAPHS:
                    return JSONResponse({"error": "GitDoc run not found."}, status_code=404, headers=NO_STORE)
        return JSONResponse(data, headers=NO_STORE)
    except (httpx.HTTPError, ValueError, TypeError):
        return JSONResponse({"error": "Worker run unavailable."}, status_code=502, headers=NO_STORE)


progress_routes = [
    Route("/gitdoc-progress", progress, methods=["GET"]),
    Route("/gitdoc-progress/workers", workers, methods=["GET"]),
    Route("/gitdoc-progress/run", worker_run, methods=["GET"]),
]
standalone = Starlette(routes=[Route("/", progress, methods=["GET"]), *progress_routes])
