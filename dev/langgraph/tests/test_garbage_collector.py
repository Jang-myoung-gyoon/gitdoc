import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from gitdoc_dev_graph import garbage_collector as collector
from gitdoc_dev_graph import stages
from gitdoc_dev_graph.worktree import cleanup_merged_worktrees, git, rev


class GarbageCollectorTests(unittest.TestCase):
    def test_manual_requests_use_the_collector_branch_of_the_main_graph(self):
        with (patch.object(stages, "collect_state", return_value={"status": "preview", "plan": {}}) as collect,
              patch.object(stages.steps, "design") as design):
            result = stages.build_graph().invoke({"collect_garbage": True, "collection_plan_id": "selected"})
        collect.assert_called_once_with({"expected_plan": "selected"})
        design.assert_not_called()
        self.assertEqual(result["garbage_collection"]["status"], "preview")
        self.assertFalse(result["collect_garbage"])
        self.assertEqual(result["collection_plan_id"], "")

    def test_collection_requires_exact_passed_main_and_matching_plan(self):
        root, main, client = Path("/gitdoc"), "a" * 40, Mock()
        client.call.return_value = {"commit": {"sha": main}}
        inventory = {"id": "exact", "targets": {"local_branches": {"codex/test": main}}}
        with (patch.object(collector, "gitdoc_root", return_value=root),
              patch.object(collector.github, "owner_client", return_value=client),
              patch.object(collector, "collection_main", return_value=main),
              patch.object(collector, "process_directories", return_value=set()),
              patch.object(collector, "inventory", return_value=(inventory, set())),
              patch.object(collector, "apply_plan", return_value={}) as apply,
              patch.object(collector.github, "required_runs", return_value=("waiting", {})) as checks,
              patch.dict(os.environ, {"GITDOC_DEV_GC_WRITES": "1"})):
            self.assertEqual(collector.graph.invoke({"expected_plan": "exact"})["status"], "waiting_for_main_checks")
            checks.return_value = ("passed", {})
            self.assertEqual(collector.graph.invoke({})["status"], "preview")
            self.assertEqual(collector.graph.invoke({"expected_plan": "old"})["status"], "inventory_changed")
            apply.assert_not_called()
            self.assertEqual(collector.graph.invoke({"expected_plan": "exact"})["status"], "collected")
            apply.assert_called_once()

    def test_pulse_only_submits_new_eligible_passed_inventory(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger"
            plan = {"id": "one", "main": "a" * 40, "targets": {"worktrees": {"/tree": "b" * 40}}}
            with (patch.object(collector, "collect_state", return_value={"status": "waiting_for_main_checks"}) as scan,
                  patch.object(collector, "new_collection", return_value="thread") as submit,
                  patch("langgraph_sdk.get_sync_client")):
                self.assertFalse(collector.pulse("http://127.0.0.1:2047", ledger, apply=False)["submitted"])
                scan.return_value = {"status": "preview", "plan": plan}
                self.assertTrue(collector.pulse("http://127.0.0.1:2047", ledger, apply=False)["submitted"])
                self.assertEqual(collector.pulse("http://127.0.0.1:2047", ledger, apply=False)["status"], "unchanged")
                submit.assert_called_once()

    def test_local_collection_protects_active_ignored_and_arbitrary_detached_worktrees(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            root = base / "repo"
            root.mkdir()
            git(root, "init", "-b", "main")
            (root / ".gitignore").write_text("local-data\n")
            git(root, "add", ".gitignore")
            git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Fixture")
            main = rev(root)
            git(root, "remote", "add", "origin", str(root))
            git(root, "update-ref", "refs/remotes/origin/main", main)
            git(root, "branch", "codex/unused")
            git(root, "branch", "codex/release-0.1.8")
            git(root, "branch", "codex/open-pr")
            graph = base / ("gitdoc-graph-" + "a" * 32)
            graph.mkdir()
            clean, active, dirty, other = [graph / name for name in ("qa-1-ui", "qa-2-ui", "qa-3-ui", "release-1")]
            for worktree in (clean, active, dirty, other):
                git(root, "worktree", "add", "--detach", str(worktree), main)
            (dirty / "local-data").touch()
            preview = cleanup_merged_worktrees(root, main, active_paths={active}, dry_run=True, detached_checks=True)
            self.assertEqual(preview["heads"], {str(clean): main})
            self.assertTrue(all(path.is_dir() for path in (clean, active, dirty, other)))
            keep = {"codex/open-pr"}
            local = collector.local_branches(root, main, keep)
            self.assertEqual(local, {"codex/unused": main})
            with patch.object(collector.github, "cleanup_remote_branches", return_value={}):
                result = collector.apply_plan(root, Mock(), main, {active}, keep, {
                    "worktrees": preview["heads"], "local_branches": local, "remote_branches": {}})
            self.assertEqual(result["worktrees"]["removed"], [str(clean)])
            self.assertEqual(result["local_branches"]["removed"], ["codex/unused"])
            self.assertTrue(all(path.is_dir() for path in (active, dirty, other)))
            self.assertEqual(set(collector.local_branches(root, main, set())), {"codex/open-pr"})
