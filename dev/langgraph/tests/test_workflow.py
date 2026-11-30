import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from gitdoc_dev_graph.workflow import build_graph


class DevelopmentWorkflowTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-b", "work")
        (self.root / "docvers.py").write_text("# GitDoc fixture\n", encoding="utf-8")
        self.git("add", "docvers.py")
        self.git("-c", "user.name=GitDoc QA", "-c", "user.email=qa@example.invalid", "commit", "-m", "Fixture")
        environment = patch.dict(os.environ, {"GITDOC_DEV_ROOT": str(self.root), "LANGSMITH_TRACING": "false"})
        environment.start()
        self.addCleanup(environment.stop)
        self.graph = build_graph(InMemorySaver())
        self.config = {"configurable": {"thread_id": "check"}}

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)

    def start(self):
        result = self.graph.invoke({"task": "Improve the documentation", "profile": "docs"}, self.config)
        pause, = result["__interrupt__"]
        self.assertNotIn("Improve the documentation", str(pause.value))
        self.assertEqual(self.graph.get_state(self.config).next, ("implement",))

    def resume(self, action, **values):
        return self.graph.invoke(Command(resume={"action": action, **values}), self.config)

    def test_success_pauses_for_review_before_finishing(self):
        self.start()
        ready = self.resume("ready", note="Updated documentation.")
        pause, = ready["__interrupt__"]
        self.assertNotIn("Updated documentation.", str(pause.value))
        self.assertEqual(ready["status"], "awaiting_review")
        self.assertTrue(ready["checks"][0]["passed"])
        self.assertEqual(self.graph.get_state(self.config).next, ("review",))
        self.assertEqual(self.resume("approve")["status"], "ready_for_pr")
        self.assertEqual(self.graph.get_state(self.config).next, ())

    def test_failed_check_returns_to_implementation_then_validates_again(self):
        self.start()
        (self.root / "docvers.py").write_text("# Regression \n", encoding="utf-8")
        failed = self.resume("ready", note="Introduced trailing whitespace.")
        self.assertEqual(failed["status"], "checks_failed")
        self.assertFalse(failed["checks"][0]["passed"])
        self.assertEqual(self.graph.get_state(self.config).next, ("implement",))
        (self.root / "docvers.py").write_text("# Fixed\n", encoding="utf-8")
        self.assertEqual(self.resume("ready", note="Removed whitespace.")["status"], "awaiting_review")

    def test_review_changes_require_another_implementation_and_validation_pass(self):
        self.start()
        self.resume("ready", note="First implementation.")
        rework = self.resume("revise", note="Clarify the example.")
        self.assertEqual(rework["review_note"], "Clarify the example.")
        self.assertEqual(self.graph.get_state(self.config).next, ("implement",))
        self.assertEqual(self.resume("ready", note="Updated the example.")["status"], "awaiting_review")

    def test_missing_implementation_summary_does_not_run_checks(self):
        self.start()
        again = self.resume("ready")
        self.assertEqual(again["checks"], [])
        self.assertEqual(self.graph.get_state(self.config).next, ("implement",))
        self.assertEqual(self.resume("cancel")["status"], "cancelled")

    def test_branch_switch_blocks_validation(self):
        self.start()
        self.git("switch", "-c", "different")
        result = self.resume("ready", note="Implementation finished.")
        self.assertEqual(result["status"], "checks_failed")
        self.assertEqual(result["checks"][0]["name"], "Worktree")


if __name__ == "__main__":
    unittest.main()
