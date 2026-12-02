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
from gitdoc_dev_graph.on_demand import configured_workers, wake_worker
from gitdoc_dev_graph.progress_workers import progress_routes

async def handoff_loop(url, sources):
    while True:
        try:
            await asyncio.to_thread(sweep, url, sources)
        except (HTTPError, ValueError, OSError):
            logging.getLogger(__name__).warning("GitDoc candidate intake is temporarily unavailable.")
        await asyncio.sleep(30)


async def park_workers(workers):
    while True:
        await asyncio.sleep(10)
        for worker in workers.values():
            try:
                await worker.park_if_idle()
            except (OSError, ValueError, TimeoutError):
                logging.getLogger(__name__).warning("Could not park the GitDoc %s worker.", worker.role)


@asynccontextmanager
async def lifespan(_app):
    sources = source_urls()
    url = os.environ.get("GITDOC_DEV_DELIVERY_URL", "").rstrip("/")
    worker = None
    _app.state.on_demand = configured_workers()
    parking = asyncio.create_task(park_workers(_app.state.on_demand)) if _app.state.on_demand else None
    if sources and url and os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1":
        worker = asyncio.create_task(handoff_loop(url, sources))
    try:
        yield
    finally:
        for task in (worker, parking):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


app = Starlette(lifespan=lifespan, routes=[
    *progress_routes,
    Route("/gitdoc-worker-wake/{role}", wake_worker, methods=["POST"]),
    Route("/gitdoc-actions-completed", actions_completed, methods=["POST"]),
])
app.state.include_local_worker = True
