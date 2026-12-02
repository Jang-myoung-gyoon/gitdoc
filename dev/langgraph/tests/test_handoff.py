import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from gitdoc_dev_graph import github_release as gh
from gitdoc_dev_graph import handoff
from gitdoc_dev_graph.stages import build_graph
from gitdoc_dev_graph.worktree import git, rev


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        git(self.root, "init", "-b", "main")
        (self.root / "file.txt").write_text("original\n")
        (self.root / "other.txt").write_text("unrelated\n")
        self.base = self.commit("baseline")
        git(self.root, "switch", "-c", "local")
        (self.root / "file.txt").write_text("candidate\n")
        self.sha = self.commit("candidate")
        git(self.root, "switch", "main")
        self.local = {
            "status": handoff.READY, "candidate": self.sha, "base": self.base,
            "task": "Change the line", "started_at": 1700000000, "python": "unused",
            "work_items": [{"profile": "docs"}],
            "merge": {"passed": True, "sha": self.sha},
            "deployment": {"passed": True, "sha": self.sha},
            "checks": {"1:docs": {"profile": "docs", "sha": self.sha, "checks": [{"passed": True}]}},
        }

    def commit(self, title):
        git(self.root, "add", ".")
        git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", title)
        return rev(self.root)

    def conflict(self):
        (self.root / "file.txt").write_text("main change\n")
        return self.commit("Main instruction")

    def integrate(self, main, resolver):
        return handoff.merge_candidate(self.root, self.local, main, main, {"docs"}, resolver, None)

    def test_conflict_is_told_the_original_instruction_and_fails_without_evidence(self):
        main = self.conflict()
        resolver = Mock(return_value=False)
        with self.assertRaisesRegex(ValueError, "Conflict needs a decision"):
            self.integrate(main, resolver)
        self.assertEqual(resolver.call_args.args[1:6], (self.local, main, self.base, {"file.txt"}, main))
        self.assertEqual(rev(self.root), main)
        self.assertEqual((self.root / "file.txt").read_text(), "main change\n")

    def test_only_conflict_files_may_be_reconciled_and_result_is_rechecked(self):
        main = self.conflict()

        def good(path, *_):
            (path / "file.txt").write_text("main and candidate intentions\n")
            return True

        head = self.integrate(main, good)
        self.assertTrue(handoff.ancestor(self.root, main, head))
        self.assertTrue(handoff.ancestor(self.root, self.sha, head))
        self.assertEqual(git(self.root, "show", head + ":file.txt").stdout, "main and candidate intentions\n")

        def bad(path, *_):
            good(path)
            (path / "other.txt").write_text("unexpected\n")
            git(path, "add", "other.txt")
            return True

        with self.assertRaisesRegex(ValueError, "outside the conflicting"):
            self.integrate(main, bad)
        with patch.object(handoff, "validate", return_value=[{"passed": False}]):
            with self.assertRaisesRegex(ValueError, "failed local verification"):
                self.integrate(main, good)
        self.assertEqual(rev(self.root), main)

    def test_changed_or_incomplete_receipts_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "verification receipts"):
            handoff.candidate(self.local | {"merge": {"passed": True, "sha": self.base}})
        with self.assertRaisesRegex(ValueError, "verification profile"):
            handoff.candidate(self.local | {"checks": {}})

    def test_repeated_scan_reuses_one_delivery_thread(self):
        client = Mock()
        client.runs.list.side_effect = [[], [{"status": "pending"}]]
        thread = str(uuid4())
        first = handoff.enqueue(client, "http://127.0.0.1:2030", thread, self.sha)
        second = handoff.enqueue(client, "http://127.0.0.1:2030", thread, self.sha)
        self.assertEqual(first, second)
        client.runs.create.assert_called_once_with(first, "gitdoc_workflow", input={"candidate_handoff": {
            "source": "http://127.0.0.1:2030", "thread": thread, "sha": self.sha}}, multitask_strategy="reject")

    def test_exact_existing_pr_is_reused_and_no_push_is_attempted(self):
        pull = {"number": 32, "state": "open", "head": {"sha": self.sha, "repo": {"full_name": gh.REPO}},
                "base": {"ref": "main", "repo": {"full_name": gh.REPO}}}
        client = Mock()
        client.call.side_effect = [[], {"sha": self.sha}, [pull]]
        self.assertEqual(handoff.publish(self.root, self.local, self.base, client), pull)
        self.assertEqual(client.call.call_count, 3)

    def test_handoff_graph_passes_the_exact_pr_to_delivery(self):
        receipt = {"candidate": self.sha, "pull_request": 32, "head_sha": self.sha}
        with (patch("gitdoc_dev_graph.handoff.deliver", return_value={
                  "status": "handoff_pr_ready", "handoff_receipt": receipt}),
              patch.object(gh, "inspect_queue", return_value={"phase": "features_merged"}) as queue,
              patch.dict("os.environ", {"GITDOC_DEV_GITHUB_WRITES": "0"})):
            result = build_graph(release_client=Mock).invoke({"candidate_handoff": {"sha": self.sha}})
        queue.assert_called_once()
        self.assertEqual(queue.call_args.args[1], [{"pull_request": 32, "head_sha": self.sha}])
        self.assertEqual(result["status"], "features_merged")

    def test_published_branch_can_be_reused_after_a_lost_pull_request_response(self):
        bare = self.root / "remote.git"
        git(self.root, "init", "--bare", str(bare))
        branch = f"codex/gitdoc-handoff-{self.sha}"
        reference = "refs/heads/" + branch
        marker = f"GitDoc-Candidate: {self.sha}"
        pulls = []
        with patch.object(gh, "WEB", str(bare).removesuffix(".git")):
            def api(path, method="GET", payload=None, **kwargs):
                if path.startswith("/pulls?"):
                    return pulls[:]
                if path.startswith("/git/commits/"):
                    return None
                if path.startswith("/git/ref/"):
                    current = git(bare, "rev-parse", "--verify", reference, check=False)
                    return None if current.returncode else {"object": {"sha": current.stdout.strip()}}
                if path == "/branches/main":
                    return {"commit": {"sha": self.base}}
                self.assertEqual((method, path, payload["head"]), ("POST", "/pulls", branch))
                self.assertIn(marker, payload["body"])
                pull = {"number": 72, "state": "open", "body": payload["body"],
                        "head": {"ref": branch, "sha": rev(bare, reference), "repo": {"full_name": gh.REPO}},
                        "base": {"ref": "main", "repo": {"full_name": gh.REPO}}}
                if not pulls and not api.failed:
                    api.failed = True
                    raise gh.ReleaseError("response lost")
                pulls.append(pull)
                return pull

            api.failed = False
            client = Mock()
            client.call.side_effect = api
            with self.assertRaisesRegex(gh.ReleaseError, "response lost"):
                handoff.publish(self.root, self.local, self.base, client)
            pushed = rev(bare, reference)
            self.assertEqual(handoff.publish(self.root, self.local, self.base, client)["number"], 72)
            self.assertEqual(handoff.publish(self.root, self.local, self.base, client)["head"]["sha"], pushed)
        self.assertEqual(len(pulls), 1)
        self.assertTrue(handoff.ancestor(self.root, self.sha, pushed))
        self.assertEqual(rev(self.root), self.base)
