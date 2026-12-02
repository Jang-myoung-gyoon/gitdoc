"""Read-only status page mounted on the local LangGraph Agent Server."""

import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import os

from httpx import HTTPError
from starlette.applications import Starlette
from starlette.routing import Route

from gitdoc_dev_graph.github_events import actions_completed
from gitdoc_dev_graph.handoff import source_urls, sweep
from gitdoc_dev_graph.progress_workers import progress_routes

async def handoff_loop(url, sources):
    while True:
        try:
            await asyncio.to_thread(sweep, url, sources)
        except (HTTPError, ValueError, OSError):
            logging.getLogger(__name__).warning("GitDoc candidate intake is temporarily unavailable.")
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(_app):
    sources = source_urls()
    url = os.environ.get("GITDOC_DEV_DELIVERY_URL", "").rstrip("/")
    worker = None
    if sources and url and os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1":
        worker = asyncio.create_task(handoff_loop(url, sources))
    try:
        yield
    finally:
        if worker is not None:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker


app = Starlette(lifespan=lifespan, routes=[
    *progress_routes,
    Route("/gitdoc-actions-completed", actions_completed, methods=["POST"]),
])
app.state.include_local_worker = True
