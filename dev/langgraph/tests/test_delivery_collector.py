import os
import unittest
from unittest.mock import MagicMock, patch

from gitdoc_dev_graph.stages import batch_route, merge_route, wake_garbage_collector


class DeliveryCollectorTests(unittest.TestCase):
    env = {
        "GITDOC_DEV_GITHUB_WRITES": "1",
        "GITDOC_DEV_DELIVERY_URL": "http://127.0.0.1:2045",
        "GITDOC_DEV_GARBAGE_COLLECTOR_URL": "http://127.0.0.1:2047",
    }
    sha = "1" * 40

    def test_only_verified_completion_routes_to_collector(self):
        merge = {"status": "features_merged", "github_merge": {"merge_shas": [self.sha]}, "cleanup_heads": [self.sha]}
        release = {"status": "released", "github_release": {"phase": "released", "sha": self.sha},
                   "cleanup_heads": [self.sha]}
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(merge_route(merge), "wake_garbage_collector")
            self.assertEqual(merge_route(merge | {"release_batch": {"tag": "v1.0.0"}}), "github_release")
            self.assertEqual(batch_route(release), "wake_garbage_collector")
            self.assertEqual(batch_route(release | {"status": "github_refresh"}), "github_release")

    def test_wakes_separate_worker_and_reuses_the_preview(self):
        state = {"status": "features_merged", "github_merge": {"merge_shas": [self.sha, "2" * 40]}}
        client = MagicMock()
        client.__enter__.return_value = client
        client.runs.list.side_effect = [[], [{"run_id": "existing"}]]
        with (patch.dict(os.environ, self.env, clear=True),
              patch("gitdoc_dev_graph.stages.wake") as wake, patch("gitdoc_dev_graph.stages.connect", return_value=client)):
            first = wake_garbage_collector(state)["collector_handoff"]
            state["github_merge"]["merge_shas"].reverse()
            second = wake_garbage_collector(state)["collector_handoff"]
        self.assertEqual(first, second)
        wake.assert_called_with(self.env["GITDOC_DEV_DELIVERY_URL"], "garbage_collector",
                                self.env["GITDOC_DEV_GARBAGE_COLLECTOR_URL"])
        client.runs.create.assert_called_once_with(first["thread"], "gitdoc_garbage_collector", input={},
                                                   multitask_strategy="reject")

    def test_failed_wake_does_not_undo_delivery_or_run_for_read_only_workers(self):
        state = {"status": "released", "github_release": {"sha": self.sha}}
        with (patch.dict(os.environ, self.env, clear=True),
              patch("gitdoc_dev_graph.stages.wake", side_effect=OSError("not reachable")) as wake):
            self.assertEqual(wake_garbage_collector(state)["collector_handoff"]["status"], "unavailable")
            self.assertNotIn("collector_handoff", wake_garbage_collector({"status": "cancelled"}))
            os.environ["GITDOC_DEV_GITHUB_WRITES"] = "0"
            self.assertNotIn("collector_handoff", wake_garbage_collector(state))
        wake.assert_called_once()
