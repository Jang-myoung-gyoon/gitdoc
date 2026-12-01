"""Read-only status page mounted on the local LangGraph Agent Server."""

from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Route

from gitdoc_dev_graph.github_events import actions_completed


async def progress(_request):
    return FileResponse(Path(__file__).with_name("progress.html"), media_type="text/html",
                        headers={"Cache-Control": "no-store"})


app = Starlette(routes=[
    Route("/gitdoc-progress", progress, methods=["GET"]),
    Route("/gitdoc-actions-completed", actions_completed, methods=["POST"]),
])
