import asyncio
import unittest
from uuid import uuid4

import httpx

from gitdoc_dev_graph.progress_workers import load_pool


class WorkerProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_merges_live_worker_pools_and_keeps_work_visible_on_partial_outage(self):
        thread_id, other_id, candidate_id = map(str, (uuid4(), uuid4(), uuid4()))

        def handle(request):
            port = request.url.port
            if port == 2029:
                return httpx.Response(503)
            if request.url.path == "/threads/search":
                return httpx.Response(200, json=[
                    {"thread_id": thread_id, "status": "busy", "metadata": {"graph_id": "gitdoc_workflow"}},
                    {"thread_id": candidate_id, "status": "idle", "metadata": {"graph_id": "gitdoc_development"}},
                    {"thread_id": other_id, "metadata": {"graph_id": "unrelated"}},
                ])
            if request.url.path == f"/threads/{thread_id}/runs":
                return httpx.Response(200, json=[{"status": "running"}])
            if request.url.path == f"/threads/{thread_id}/state":
                return httpx.Response(200, json={"values": {"task": "A"}, "tasks": [{"name": "Implementation",
                    "state": {"values": {"stage": "implementation", "work_items": [{"role": "ui"}, {"role": "web"}],
                                         "implementation": {"web": {"passed": True}}},
                              "tasks": [{"name": "implement_ui"}]}}]})
            if request.url.path == f"/threads/{candidate_id}/state":
                return httpx.Response(200, json={"values": {"status": "ready_for_release_handoff"}})
            self.fail(str(request.url))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            slots = asyncio.Semaphore(2)
            delivery, implementation = await asyncio.gather(*(load_pool(client, port, slots) for port in ("2029", "2030")))
        self.assertTrue(delivery["unavailable"])
        active, candidate = implementation["runs"]
        self.assertEqual((active["title"], active["kind"], active["stage"]), ("A", "running", "구현"))
        self.assertEqual(active["roles"], [{"role": "ui", "state": "running"}, {"role": "web", "state": "complete"}])
        self.assertEqual(active["url"], f"/gitdoc-progress?worker=2030&thread={thread_id}")
        self.assertEqual(candidate["kind"], "candidate")

    async def test_activity_distinguishes_idle_pending_running_and_unknown_workers(self):
        thread_id = str(uuid4())

        def handle(request):
            port = request.url.port
            if request.url.path == "/threads/search":
                return httpx.Response(200, json=[] if port == 2047 else [
                    {"thread_id": thread_id, "status": "busy", "metadata": {"graph_id": "gitdoc_workflow"}},
                ])
            if request.url.path.endswith("/runs"):
                status = {2045: "running", 2046: "pending"}.get(port)
                return httpx.Response(200, json=[{"status": status}] if status else [])
            return httpx.Response(200, json={"values": {"work_items": [{"role": "ui"}]},
                                              "tasks": [{"name": "implement_ui"}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            active, queued, idle, unknown = await asyncio.gather(*(
                load_pool(client, str(port), asyncio.Semaphore(1)) for port in (2045, 2046, 2047, 2099)))
        self.assertEqual(active["activity"]["status"], "running")
        self.assertEqual(queued["activity"], {"status": "idle", "running": 0, "queued": 1,
                                              "waiting": 0, "unavailable": 0})
        self.assertEqual(queued["runs"][0]["roles"], [{"role": "ui", "state": "waiting"}])
        self.assertEqual(idle["activity"]["status"], "idle")
        self.assertEqual(unknown["activity"]["status"], "unknown")

    async def test_agent_graph_uses_live_research_and_maintenance_nodes(self):
        from gitdoc_dev_graph.progress_workers import summarize
        state = {"next": ["Research"], "tasks": [{"name": "Research",
                 "state": {"next": ["research"], "values": {"stage": "design"}}}]}
        research = summarize({"status": "busy"}, state, {"status": "running"})
        self.assertEqual((research["stage"], research["node"]), ("설계", "research"))
        collector = summarize({"status": "idle", "metadata": {"graph_id": "gitdoc_garbage_collector"}},
                              {"values": {"status": "preview"}}, {})
        self.assertEqual((collector["kind"], collector["node"]), ("complete", "maintenance"))

    async def test_graph_assets_are_served_by_the_progress_app(self):
        from starlette.testclient import TestClient
        from gitdoc_dev_graph.progress_workers import standalone
        client = TestClient(standalone)
        for suffix, content_type in (("js", "text/javascript"), ("css", "text/css")):
            response = client.get(f"/gitdoc-progress/graph.{suffix}")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["content-type"].startswith(content_type))
            self.assertIn("agent-graph", response.text)
