import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gitdoc_dev_graph import recovery
from gitdoc_dev_graph.worktree import git, rev


class RecoveryTests(unittest.TestCase):
    def test_retries_known_transport_failures_only_on_safe_nodes(self):
        state = {"tasks": [{"name": "Release Preparation", "state": {"tasks": [
            {"name": "github_merge", "error": "IncompleteRead(1 bytes read)"}]}}]}
        self.assertTrue(recovery.retryable_checkpoint(state))
        leaf = state["tasks"][0]["state"]["tasks"][0]
        leaf["name"] = "merge_feature"
        self.assertFalse(recovery.retryable_checkpoint(state))
        leaf["name"] = "github_merge"
        leaf["interrupts"] = [{"value": "owner decision"}]
        self.assertFalse(recovery.retryable_checkpoint(state))

    def test_completed_main_wait_rechecks_exact_sha_and_ancestry(self):
        sha = "a" * 40
        state = {"tasks": [{"name": "Release Preparation", "state": {
            "next": ["github_merge_gate"], "values": {"github_merge": {"phase": "wait_main", "merge_sha": sha}}}}]}
        client = Mock()
        cache = {}
        with (patch("gitdoc_dev_graph.recovery.github.required_runs",
                    return_value=("passed", {"editor": {"id": 9, "run_attempt": 2}})) as required,
              patch("gitdoc_dev_graph.recovery.github.compare", return_value=True) as ancestry):
            self.assertEqual(recovery.passed_main_wait(state, client, cache), f"{sha}:9/2")
            self.assertEqual(recovery.passed_main_wait(state, client, cache), f"{sha}:9/2")
            required.assert_called_once()
            ancestry.assert_called_once_with(client, sha, "main")
            state["tasks"][0]["state"]["next"] = ["github_gate"]
            self.assertIsNone(recovery.passed_main_wait(state, client, cache))

    def test_duplicate_recovery_receipts_and_current_runs_are_ignored(self):
        client = Mock()
        client.runs.list.return_value = [{"assistant_id": "graph", "run_id": "run-1", "status": "error", "metadata": {}}]
        self.assertEqual(recovery.resume(client, "thread", "run-1", preview=True), "would_resume")
        self.assertEqual(recovery.resume(client, "thread", "run-1"), "resumed")
        client.runs.create.assert_called_once_with("thread", "graph", multitask_strategy="reject",
                                                  metadata={"gitdoc_recovery_of": "run-1"}, input=None)
        client.runs.list.return_value[0]["metadata"] = {"gitdoc_recovery_of": "run-1"}
        self.assertEqual(recovery.resume(client, "thread", "run-1"), "already_attempted")
        client.runs.list.return_value[0]["status"] = "pending"
        self.assertEqual(recovery.resume(client, "thread", "run-2"), "not_ready")

    def test_legacy_candidates_with_unrelated_changes_are_recoverable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            git(root, "init", "-b", "main")
            (root / "main.txt").touch()
            git(root, "add", ".")
            self.commit(root)
            base = rev(root)
            git(root, "switch", "-c", "candidate")
            (root / "candidate.txt").write_text("work")
            git(root, "add", ".")
            self.commit(root)
            head = rev(root)
            git(root, "switch", "main")
            (root / "main.txt").write_text("new work")
            git(root, "add", ".")
            self.commit(root)
            main = rev(root)
            paths = {head: recovery.changed(root, base, head)}
            with patch("gitdoc_dev_graph.recovery.handoff.candidate", return_value=(head, base, {"docs"})):
                self.assertEqual(recovery.legacy_action(root, {}, main, set(), paths), "legacy_handoff")
                self.assertEqual(recovery.legacy_action(root, {"task": "릴리스 묶음 준비"}, main, set(), paths),
                                 "legacy_review")
                self.assertEqual(recovery.legacy_action(root, {}, main, {"candidate.txt"}, paths), "legacy_overlap")
                peers = paths | {"other": {"candidate.txt"}}
                self.assertEqual(recovery.legacy_action(root, {}, main, set(), peers), "legacy_overlap")

    def commit(self, path):
        git(path, "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
            "commit", "-m", "Synthetic")
