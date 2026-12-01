"""Read-only status page mounted on the local LangGraph Agent Server."""

from starlette.applications import Starlette
from starlette.routing import Route

from gitdoc_dev_graph.github_events import actions_completed
from gitdoc_dev_graph.progress_workers import progress_routes

app = Starlette(routes=[
    *progress_routes,
    Route("/gitdoc-actions-completed", actions_completed, methods=["POST"]),
])
app.state.include_local_worker = True
