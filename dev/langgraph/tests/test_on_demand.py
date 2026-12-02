import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from gitdoc_dev_graph.on_demand import Worker, configured_workers, loopback_port


class OnDemandTests(unittest.IsolatedAsyncioTestCase):
    def test_configured_roles_only_run_on_delivery(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "langgraph.json").write_text("{}")
            env = {"GITDOC_DEV_ON_DEMAND_IMPLEMENTATION_DIR": temp, "GITDOC_DEV_GITHUB_WRITES": "0"}
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(configured_workers(), {})
                os.environ["GITDOC_DEV_GITHUB_WRITES"] = "1"
                worker = configured_workers()["implementation"]
                self.assertEqual((worker.port, worker.slots), ("2030", 3))
                self.assertIsNone(worker.process)

    def test_collector_uses_its_dedicated_graph_config(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "langgraph.json").write_text('{"graphs":{"gitdoc_workflow":"fixture"}}')
            env = {"GITDOC_DEV_ON_DEMAND_GARBAGE_COLLECTOR_DIR": temp, "GITDOC_DEV_GITHUB_WRITES":"1"}
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(ValueError, "register"):
                    configured_workers()
                dedicated = folder / "langgraph-collector.json"
                dedicated.write_text('{"graphs":{"gitdoc_garbage_collector":"fixture"}}')
                self.assertEqual(configured_workers()["garbage_collector"].config, dedicated.resolve())

    def test_loopback_urls_with_routes_or_credentials_are_not_used(self):
        for url in ("http://localhost:2046", "http://test@127.0.0.1:2046", "http://127.0.0.1:2046/other"):
            with self.assertRaises(ValueError):
                loopback_port(url)

    async def test_busy_workers_remain_running_and_idle_processes_park(self):
        worker = Worker(Path("."), "http://127.0.0.1:2046", 3, "implementation")
        worker.process = Mock()
        worker.process.poll.return_value = None
        worker.stop = AsyncMock()
        response = Mock()
        with (patch("gitdoc_dev_graph.on_demand.monotonic", return_value=1234),
              patch("gitdoc_dev_graph.on_demand.httpx.AsyncClient") as factory):
            factory.return_value.__aenter__.return_value.post.return_value = response
            response.json.return_value = [{"status": "busy"}]
            await worker.park_if_idle()
            worker.stop.assert_not_awaited()
            worker.last_activity = 0
            response.json.return_value = []
            await worker.park_if_idle()
            worker.stop.assert_awaited_once()
