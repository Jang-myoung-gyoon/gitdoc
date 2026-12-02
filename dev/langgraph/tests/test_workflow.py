import os
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from gitdoc_dev_graph.research import collect
from gitdoc_dev_graph.stages import build_graph
from gitdoc_dev_graph.workflow import merger, refresh_main
from gitdoc_dev_graph.worktree import git as worktree_git


class DevelopmentWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / "repo"
        self.root.mkdir()
        self.git(self.root, "init", "-b", "work")
        self.git(self.root, "config", "user.name", "GitDoc QA")
        self.git(self.root, "config", "user.email", "qa@example.invalid")
        (self.root / "docvers.py").write_text("# Fixture\n")
        self.release_workflow = self.root / ".github/workflows/release.yml"
        self.release_workflow.parent.mkdir(parents=True)
        self.release_workflow.write_text("name: Fixture\n")
        self.commit(self.root)
        self.baseline = self.git(self.root, "rev-parse", "HEAD")
        self.git(self.root, "branch", "main")
        self.remote = Path(self.folder.name) / "origin.git"
        self.git(self.root, "clone", "--bare", str(self.root), str(self.remote))
        self.git(self.root, "remote", "add", "origin", str(self.remote))
        origins = patch("gitdoc_dev_graph.workflow.MAIN_ORIGINS", {str(self.remote).lower().removesuffix(".git")})
        origins.start()
        self.addCleanup(origins.stop)
        env = patch.dict(os.environ, {"GITDOC_DEV_ROOT": str(self.root), "GITDOC_DEV_WORKERS": "manual",
                                      "LANGSMITH_TRACING": "false", "GITDOC_DEV_STAGE_ADVICE": "0"})
        env.start()
        self.addCleanup(env.stop)
        temporary_root = patch("gitdoc_dev_graph.workflow.gettempdir", return_value=self.folder.name)
        temporary_root.start()
        self.addCleanup(temporary_root.stop)
        self.config = {"configurable": {"thread_id": "check"}, "recursion_limit": 100}
        self.graph = build_graph(InMemorySaver())

    @staticmethod
    def git(path, *args):
        return subprocess.run(["git", *args], cwd=path, capture_output=True,
                              check=True, text=True).stdout.strip()

    def commit(self, path):
        self.git(path, "add", "-A")
        self.git(path, "commit", "-m", "Synthetic change")

    def start(self, *, roles=("ui", "web"), **extra):
        self.graph.invoke({"task": "Improve the synthetic fixture", "work_items": [
            {"role": role, "scope": f"Implement {role}", "profile": "docs"} for role in roles
        ], **extra}, self.config)
        return self.current()

    def current(self):
        parent = self.graph.get_state(self.config, subgraphs=True)
        if parent.tasks and parent.tasks[0].state:
            return parent.values | parent.tasks[0].state.values
        return parent.values

    def resume(self, action, **values):
        self.graph.invoke(Command(resume={"action": action, **values}), self.config)
        return self.current()

    def change(self, state, role, value="fixture\n", name=None):
        path = Path(state["work_paths"][role])
        (path / (name or f"{role}.txt")).write_text(value)
        self.commit(path)
        return path

    def test_run_refreshes_origin_main_and_never_uses_current_branch(self):
        self.git(self.root, "checkout", "main")
        (self.root / "new.txt").write_text("new remote main")
        self.commit(self.root)
        upstream = self.git(self.root, "rev-parse", "HEAD")
        self.git(self.root, "push", "origin", "main")
        self.git(self.root, "update-ref", "refs/remotes/origin/main", self.baseline)
        self.git(self.root, "checkout", "work")
        (self.root / "local.txt").write_text("uncommitted work")
        result = self.start(roles=("logic",))
        self.assertEqual(result["base"], upstream)
        self.assertEqual(self.git(self.root, "branch", "--show-current"), "work")
        self.assertEqual((self.root / "local.txt").read_text(), "uncommitted work")

    def test_missing_remote_main_cannot_fall_back_to_stale_ref_or_head(self):
        self.assertEqual(refresh_main(self.root), self.baseline)
        self.remote.rename(self.remote.with_name("unavailable.git"))
        with self.assertRaisesRegex(ValueError, "Could not refresh GitDoc origin/main"):
            refresh_main(self.root)

    def test_distinct_worktrees_and_parallel_workers_then_one_verified_candidate(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        together = threading.Barrier(2)
        visited = {}

        def worker(path, item, *_):
            together.wait(timeout=10)
            role = item["role"]
            visited[role] = path
            (path / f"{role}.txt").write_text("fixture\n")
            return {"status": "ready"}

        registration = threading.Lock()

        def checked_git(root, *args, **kwargs):
            if args[:2] != ("worktree", "add"):
                return worktree_git(root, *args, **kwargs)
            self.assertTrue(registration.acquire(blocking=False), "worktrees were registered concurrently")
            try:
                time.sleep(.03)
                return worktree_git(root, *args, **kwargs)
            finally:
                registration.release()

        self.graph = build_graph(InMemorySaver(), worker=worker)
        with patch("gitdoc_dev_graph.worktree.git", side_effect=checked_git):
            state = self.start()
        self.assertEqual(state["status"], "ready_for_release_handoff")
        self.assertEqual(len(set(visited.values())), 2)
        self.assertEqual(state["merge"]["sha"], state["candidate"])
        self.assertEqual(state["deployment"]["sha"], state["candidate"])
        self.assertEqual(self.git(Path(state["merge"]["worktree"]), "rev-parse", "HEAD"), state["candidate"])
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.baseline)
        self.assertTrue(all((Path(state["candidate_path"]) / f"{role}.txt").exists() for role in visited))

    def test_independent_check_returns_only_failed_role_for_rework(self):
        state = self.start()
        self.change(state, "ui", "bad whitespace \n")
        self.change(state, "web")
        failed = self.resume("ready")
        self.assertEqual(failed["active"], ["ui"])
        self.assertFalse(failed["verified"]["ui"]["passed"])
        good_head = failed["verified"]["web"]["sha"]
        retry = self.resume("retry")
        self.change(retry, "ui", "clean\n")
        ready = self.resume("ready")
        self.assertEqual(ready["status"], "ready_for_release_handoff")
        self.assertEqual(ready["verified"]["web"]["sha"], good_head)

    def test_deployment_failure_reuses_worktree_after_implementation_fix(self):
        def package(path):
            passed = (path / "ui.txt").read_text() == "fixed\n"
            return {"name": "Fixture package", "passed": passed, "detail": "Synthetic result"}

        self.graph = build_graph(InMemorySaver(), package_runner=package)
        state = self.start(roles=("ui",), package_macos=True)
        self.change(state, "ui")
        blocked = self.resume("ready")
        self.assertEqual(blocked["status"], "rework")
        self.assertIn("Fixture package", blocked["feedback"])
        self.assertFalse(blocked["candidate"])
        self.change(self.resume("retry"), "ui", "fixed\n")
        ready = self.resume("ready")
        self.assertEqual(ready["status"], "ready_for_release_handoff")
        self.assertTrue(ready["deployment"]["passed"])

    def test_package_staging_and_local_merge_run_concurrently_for_verified_sha(self):
        together = threading.Barrier(2)
        expected = {}

        def release_merge(state):
            expected["merge"] = state["candidate"]
            together.wait(timeout=10)
            return merger(state)

        def package(path):
            expected["package"] = self.git(path, "rev-parse", "HEAD")
            together.wait(timeout=10)
            return {"name": "Synthetic package", "passed": True, "detail": "OK"}

        with patch("gitdoc_dev_graph.workflow.merger", release_merge):
            self.graph = build_graph(InMemorySaver(), package_runner=package)
            state = self.start(roles=("ui",), package_macos=True)
            self.change(state, "ui")
            result = self.resume("ready")
        self.assertEqual(result["status"], "ready_for_release_handoff")
        self.assertEqual(expected, {"merge": result["candidate"], "package": result["candidate"]})

    def test_conflicting_features_leave_main_and_feature_worktrees_clean(self):
        state = self.start()
        for role in ("ui", "web"):
            self.change(state, role, f"{role}\n", name="docvers.py")
        failure = self.resume("ready")
        self.assertEqual(failure["status"], "rework")
        self.assertIn("docvers.py", failure["feedback"])
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.baseline)
        for path in failure["work_paths"].values():
            self.assertEqual(self.git(path, "status", "--porcelain"), "")

    def test_design_and_implementation_research_return_to_requesting_stage(self):
        def researcher(query, _):
            return {"passed": query["kind"] == "web", "detail": str(query)}

        self.graph = build_graph(InMemorySaver(), researcher=researcher)
        state = self.start(design_research=[{"kind": "web", "query": "Official PDF layout docs"}])
        self.assertEqual(self.graph.get_state(self.config, subgraphs=True).tasks[0].state.next, ("design_review",))
        self.assertTrue(state["evidence"]["design"][0]["passed"])
        self.resume("proceed")
        state = self.resume("research", role="ui", request={"kind": "rea", "artifact": "fixture.asar"})
        self.assertEqual(self.graph.get_state(self.config, subgraphs=True).tasks[0].state.next, ("implementation_gate",))
        self.assertFalse(state["evidence"]["ui"][0]["passed"])
        self.assertNotIn("web", state["evidence"])

    def test_automatic_worker_can_request_and_receive_evidence(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        received = []

        def worker(path, item, task, feedback, evidence):
            if not evidence:
                return {"status": "research", "research": {"kind": "web", "query": "API specification"}}
            received.extend(evidence)
            (path / "ui.txt").write_text("fixture\n")
            return {"status": "ready"}

        self.graph = build_graph(InMemorySaver(), worker=worker,
                                 researcher=lambda q, root: {"passed": True, "detail": "Official source"})
        state = self.start(roles=("ui",))
        self.assertEqual(state["status"], "ready_for_release_handoff")
        self.assertEqual(received[0]["detail"], "Official source")

    def test_default_budget_reaches_verification_after_more_than_five_failures(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        attempts = 0

        def worker(path, *args):
            nonlocal attempts
            attempts += 1
            if attempts < 8:
                return {"status": "blocked"}
            (path / "actual.txt").write_text("verified\n")
            return {"status": "ready"}

        self.config.pop("recursion_limit")
        self.graph = build_graph(InMemorySaver(), worker=worker)
        state = self.start(roles=("ui",))
        self.assertEqual(state["status"], "ready_for_release_handoff")
        self.assertEqual(state["attempt"], 8)
        self.assertEqual(state["max_retries"], 12)

    def test_explicit_retry_at_cap_grants_another_block(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        calls = 0

        def worker(*args):
            nonlocal calls
            calls += 1
            return {"status": "blocked"}

        self.graph = build_graph(InMemorySaver(), worker=worker)
        state = self.start(roles=("logic",), max_retries=2)
        self.assertEqual((state["status"], state["attempt"], calls), ("blocked", 3, 3))
        state = self.resume("retry")
        self.assertEqual((state["status"], state["attempt"], calls), ("blocked", 6, 6))
        self.assertEqual(self.resume("cancel")["status"], "cancelled")

    def test_reject_out_of_range_retry_budget(self):
        with self.assertRaisesRegex(ValueError, "max_retries"):
            self.start(max_retries=31)

    def test_stage_models_are_used_for_work_plan_rea_checks_and_handoff(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        os.environ["GITDOC_DEV_STAGE_ADVICE"] = "1"
        stages = []
        def adviser(stage, instruction, context):
            stages.append(stage)
            return {"model": stage, "passed": True, "detail": "Synthetic note"}
        def worker(path, item, task, feedback, evidence):
            self.assertIn("Advisory design notes", feedback)
            self.assertEqual(evidence[0]["model_analysis"]["model"], "rea")
            (path / "done.txt").write_text("fixture")
            return {"status": "ready"}
        self.graph = build_graph(InMemorySaver(), worker=worker,
                                 researcher=lambda *_: {"passed": True, "detail": "Fixture evidence"})
        with patch("gitdoc_dev_graph.workflow.stage_advice", side_effect=adviser):
            state = self.start(roles=("logic",), design_research=[{"kind": "rea", "artifact": "fixture.app"}])
        self.assertEqual(state["status"], "ready_for_release_handoff")
        self.assertEqual(stages, ["design", "rea", "verification", "deployment"])
        self.assertEqual(state["model_assignments"]["design"], "gpt-6.2-astra")
        self.assertTrue(all(model == "gpt-6.2-sol" for stage, model in state["model_assignments"].items()
                            if stage != "design"))

    def test_only_the_affected_run_and_role_wait_for_owner_decision(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        visited = []
        def worker(path, item, task, feedback, evidence):
            role = item["role"]
            visited.append((task, role))
            if task == "Blocked feature" and role == "ui" and "compact" not in feedback:
                return {"status": "decision", "decision": {
                    "question": "Which layout?", "options": ["compact", "expanded"]}}
            (path / f"{role}.txt").write_text(role)
            return {"status": "ready"}

        self.graph = build_graph(InMemorySaver(), worker=worker)
        independent = dict(self.config, configurable={"thread_id": "independent"})
        self.graph.invoke({"task": "Blocked feature", "work_items": [
            {"role": role, "scope": role, "profile": "docs"} for role in ("ui", "logic")
        ]}, self.config)
        paused = self.current()
        self.assertEqual(paused["status"], "awaiting_owner_decision")
        self.assertTrue(paused["verified"]["logic"]["passed"])
        self.assertEqual(list(paused["decisions"]), ["ui"])
        other = self.graph.invoke({"task": "Independent feature"}, independent)
        self.assertEqual(other["status"], "ready_for_release_handoff")
        done = self.resume("answer", role="ui", value="compact")
        self.assertEqual(done["status"], "ready_for_release_handoff")
        self.assertEqual(visited.count(("Blocked feature", "logic")), 1)
        self.assertEqual(visited.count(("Blocked feature", "ui")), 2)

    def test_transient_package_retry_keeps_candidate_and_does_not_run_workers_again(self):
        attempts = []

        def package(path):
            attempts.append(self.git(path, "rev-parse", "HEAD"))
            return {"name": "DMG", "passed": len(attempts) > 1, "detail": "Network",
                    "failure_kind": "transient"}

        self.graph = build_graph(InMemorySaver(), package_runner=package)
        start = self.start(roles=("logic",), package_macos=True)
        self.change(start, "logic")
        state = self.resume("ready")
        self.assertEqual(state["status"], "ready_for_release_handoff")
        self.assertEqual(state["attempt"], 1)
        self.assertEqual(attempts, [state["candidate"]] * 2)
        self.assertEqual(state["deployment"]["attempt"], 2)

    def test_three_same_verified_failures_without_changes_pause_with_diagnostics(self):
        os.environ["GITDOC_DEV_WORKERS"] = "codex"
        def worker(path, *args):
            (path / "bad.txt").write_text("unchanged failure \n")
            return {"status": "ready"}

        self.graph = build_graph(InMemorySaver(), worker=worker)
        stopped = self.start(roles=("logic",))
        self.assertEqual((stopped["status"], stopped["attempt"]), ("blocked", 3))
        self.assertEqual(stopped["failure"]["repeats"], 3)
        self.assertEqual(stopped["failure"]["changed_roles"], [])
        self.assertEqual(stopped["failure"]["checks"][0]["name"], "Git diff whitespace")

    def test_studio_root_exposes_only_four_workflow_stages(self):
        self.assertEqual(set(self.graph.get_graph().nodes) - {"__start__", "__end__"},
                         {"Design", "Implementation", "Verification", "Release Preparation"})

    def test_batch_merges_automatically_and_publication_requires_matching_phase_and_sha(self):
        calls = []
        head = "1" * 40
        commit = "2" * 40
        receipts = [
            {"phase": "tag", "sha": commit, "detail": "Tests passed"},
            {"phase": "publish", "sha": commit, "run": 12, "detail": "Signed artifacts ready"},
            {"phase": "released", "sha": commit, "url": "https://github.com/example/release", "detail": "Published"},
        ]

        def advance(root, batch, receipt, *, enabled):
            calls.append((receipt["phase"], receipt["sha"], enabled))
            return receipts.pop(0)

        with (patch("gitdoc_dev_graph.github_release.inspect",
                    return_value={"phase": "merge", "sha": head, "detail": "Verified"}),
              patch.dict(os.environ, {"GITDOC_DEV_GITHUB_WRITES": "1"})):
            self.graph = build_graph(InMemorySaver(), release_client=lambda: None, release_advance=advance)
            self.graph.invoke({"release_batch": {"pull_request": 9, "feature_prs": [3, 4],
                               "head_sha": head, "tag": "v2.0.0", "notes": "Batch notes."}}, self.config)
            self.assertEqual(self.current()["status"], "github_waiting")
            self.assertEqual([phase for phase, _, _ in calls], ["merge"])
            self.resume("approve", phase="tag", sha=head)
            self.assertEqual([phase for phase, _, _ in calls], ["merge"])
            self.resume("approve", phase="tag", sha=commit)
            self.assertEqual(self.current()["github_release"]["phase"], "publish")
            final = self.resume("approve", phase="publish", sha=commit)
            self.assertEqual((final["status"], final["github_release"]["sha"]), ("released", commit))
            self.assertEqual([phase for phase, _, _ in calls], ["merge", "tag", "publish"])

    def test_rea_rejects_paths_outside_operator_directory(self):
        folder = self.root / "artifacts"
        folder.mkdir()
        (self.root / "private.asar").touch()
        (folder / "link.asar").symlink_to(self.root / "private.asar")
        app = folder / "Redirect.app"
        app.mkdir()
        (app / "Info.plist").symlink_to(self.root / "private.asar")
        with patch.dict(os.environ, {"GITDOC_DEV_REA_ARTIFACTS": str(folder), "GITDOC_DEV_REA": "/usr/bin/false"}):
            for target in ("../private.asar", "link.asar", str(self.root / "private.asar")):
                result = collect({"kind": "rea", "artifact": target}, self.root)
                self.assertFalse(result["passed"])
                self.assertIn("configured directory", result["detail"])
            result = collect({"kind": "rea", "artifact": app.name}, self.root)
            self.assertFalse(result["passed"])
            self.assertIn("own Info.plist", result["detail"])
