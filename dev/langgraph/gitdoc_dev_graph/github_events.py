"""Authenticated Actions completion signals for interrupted delivery threads."""

import asyncio
import hashlib
import hmac
import json
import os
from collections import OrderedDict
from urllib.parse import urlsplit

from httpx import HTTPError, HTTPStatusError
from langgraph_sdk import get_client
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse

from gitdoc_dev_graph import github_release as github


_received = OrderedDict()
_guard = asyncio.Lock()


def waiting_shas(state):
    release = next((task.get("state") for task in state.get("tasks", [])
                    if task.get("name") == "Release Preparation"), None)
    if not isinstance(release, dict):
        return set()
    values = release.get("values", {})
    if not set(release.get("next", ())) & {"github_merge_gate", "github_gate"}:
        return set()
    merge, batch = values.get("github_merge", {}), values.get("github_release", {})
    receipts = [merge, *merge.get("blockers", []), batch]
    return {receipt.get("merge_sha") or receipt.get("sha") for receipt in receipts
            if receipt.get("phase") in {"wait", "wait_main"}}


async def resume_delivery(client, sha):
    offset = count = 0
    pending = []
    while threads := await client.threads.search(status="interrupted", limit=100, offset=offset):
        pending.extend(thread["thread_id"] for thread in threads)
        if len(threads) < 100:
            break
        offset += len(threads)
    for thread_id in dict.fromkeys(pending):
        state = await client.threads.get_state(thread_id, subgraphs=True)
        if sha not in waiting_shas(state):
            continue
        try:
            await client.runs.create(thread_id, "gitdoc_workflow", command={"resume": {"action": "refresh"}},
                                     multitask_strategy="reject")
        except HTTPStatusError as error:
            if error.response.status_code != 409:
                raise
        else:
            count += 1
    return count


async def dispatch(url, key, sha):
    async with _guard:
        if key in _received:
            return None
        count = await resume_delivery(get_client(url=url), sha)
        if count:
            _received[key] = None
            if len(_received) > 2048:
                _received.popitem(last=False)
        return count


async def replay_after_checkpoint(url, key, sha):
    # The notification may arrive as the graph writes its interrupt checkpoint.
    for delay in (1, 3):
        await asyncio.sleep(delay)
        try:
            if await dispatch(url, key, sha) != 0:
                return
        except HTTPError:
            return


async def actions_completed(request):
    secret = os.environ.get("GITDOC_DEV_ACTIONS_WEBHOOK_SECRET")
    if not secret:
        return JSONResponse({"status": "disabled"}, 404)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024 * 1024:
            return JSONResponse({"status": "payload_too_large"}, 413)
        body.extend(chunk)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    supplied = request.headers.get("x-hub-signature-256", "")
    if not supplied.isascii() or not hmac.compare_digest(expected, supplied):
        return JSONResponse({"status": "invalid_signature"}, 401)
    try:
        data = json.loads(body)
        run = data.get("workflow_run") or {}
        sha = run.get("head_sha", "")
        valid = (request.headers.get("x-github-event") == "workflow_run"
                 and data.get("action") == "completed"
                 and data.get("repository", {}).get("full_name") == github.REPO
                 and run.get("status") == "completed"
                 and run.get("name") in (*github.REQUIRED, github.PACKAGING)
                 and isinstance(sha, str) and github.SHA.fullmatch(sha))
    except (ValueError, TypeError, AttributeError):
        return JSONResponse({"status": "invalid_payload"}, 400)
    if not valid:
        return JSONResponse({"status": "ignored"}, 202)
    url = urlsplit(os.environ.get("GITDOC_DEV_AGENT_URL", "http://127.0.0.1:2024"))
    if url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password or url.path not in ("", "/"):
        return JSONResponse({"status": "invalid_agent_url"}, 503)
    # Deduplicate by authenticated workflow identity, not by unsigned headers.
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or type(attempt) is not int:
        return JSONResponse({"status": "invalid_run_identity"}, 400)
    key = (run_id, attempt)
    try:
        count = await dispatch(url.geturl(), key, sha)
    except HTTPError:
        return JSONResponse({"status": "agent_unreachable"}, 503)
    if count is None:
        return JSONResponse({"status": "duplicate"}, 202)
    retry = BackgroundTask(replay_after_checkpoint, url.geturl(), key, sha) if count == 0 else None
    return JSONResponse({"status": "accepted", "resumed": count}, 202, background=retry)
