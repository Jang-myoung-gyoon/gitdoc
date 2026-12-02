import base64
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from gitdoc_dev_graph import github_release as gh
from gitdoc_dev_graph import package_cache as cache
from gitdoc_dev_graph.stages import build_graph
from gitdoc_dev_graph.worktree import cleanup_merged_worktrees, git, rev, run_check


HEAD = "1" * 40
MERGE = "2" * 40
TAG = "v0.1.9"
BATCH = {"pull_request": 8, "feature_prs": [4, 5], "head_sha": HEAD, "tag": TAG, "notes": "Test batch."}


class ReleaseFixture:
    def __init__(self):
        self.merged = False
        self.tag = False
        self.public = False
        self.latest_public = True
        self.main_ci = "success"
        self.review_ci = "success"
        self.pr_state = "clean"
        self.feature_included = True
        self.scoped_gate = None
        self.release_gate = "success"
        self.updater_ci = "inherit"
        self.check_runs = []

    def call(self, path, **kwargs):
        repo = {"full_name": gh.REPO}
        base = {"ref": "main", "repo": repo}
        if path == "/pulls/8":
            return {"head":{"sha":HEAD,"repo":repo}, "base":base, "draft":False, "merged":self.merged,
                    "mergeable_state":self.pr_state,"state":"open","merge_commit_sha":MERGE}
        if path in {"/pulls/4","/pulls/5"}:
            return {"merged":True,"merge_commit_sha":"4"*40,"base":base}
        if path.startswith("/commits/"):
            return {"check_runs": self.check_runs}
        if path.startswith("/compare/"):
            basehead = path.removeprefix("/compare/")
            return {"status": "diverged" if basehead.endswith("...v0.1.8") or not self.feature_included else "ahead"}
        if path.startswith("/contents/"):
            return {"content":base64.b64encode(b'[package]\nversion="0.1.9"').decode()}
        if path == "/releases/latest":
            return {"tag_name":TAG if self.public and self.latest_public else "v0.1.8"}
        if path == f"/git/ref/tags/{TAG}":
            return {"object":{"type":"commit","sha":MERGE}} if self.tag else None
        if path == "/branches/main":
            return {"commit":{"sha":MERGE}}
        if path.startswith("/actions/runs?"):
            if "event=pull_request" in path:
                sha, event, status, names = HEAD, "pull_request", self.review_ci, (*gh.REQUIRED, gh.PACKAGING)
            elif f"branch={TAG}" in path:
                sha, event, status, names = MERGE, "push", "success", (gh.PACKAGING,)
            else:
                sha, event, status, names = MERGE, "push", self.main_ci, gh.REQUIRED
            return {"workflow_runs": [
                {"id": 101 if name == gh.PACKAGING else 100, "run_attempt": 2,
                 "path": ".github/workflows/release.yml" if name == gh.PACKAGING else ".github/workflows/document-objects.yml",
                 "head_sha": sha, "event": event, "status": "completed",
                 "conclusion": self.updater_ci if name == gh.LEGACY_UPDATER and self.updater_ci != "inherit" else status,
                 "name": name, "html_url": "https://github.com/actions/100",
                 "pull_requests": [{"number": 8, "base": {"ref": "main"}}]}
                for name in names if name != gh.LEGACY_UPDATER or self.updater_ci is not None]}
        if path in {"/actions/runs/100/attempts/2/jobs?per_page=100",
                    "/actions/runs/101/attempts/2/jobs?per_page=100"}:
            tag_run = path.startswith("/actions/runs/101/")
            name = "release-assets-ready" if tag_run else "required-regression"
            conclusion = self.release_gate if tag_run else self.scoped_gate
            return {"jobs": [{"name": name, "status": "completed", "conclusion": conclusion}] if conclusion else []}
        if path == f"/releases/tags/{TAG}":
            if not self.public:
                return None
            return {"draft":False,"prerelease":False,"html_url":f"{gh.WEB}/releases/tag/{TAG}","assets":[
                {"name":name,"state":"uploaded","browser_download_url":f"{gh.WEB}/releases/download/{TAG}/{name}"}
                for group in gh.names(TAG).values() for name in group]}
        raise AssertionError(path)

    def download(self, path):
        if path != f"/releases/download/{TAG}/gitdoc-macos-arm64-appcast.xml":
            raise AssertionError(path)
        dmg = gh.names(TAG)["gitdoc-macos-arm64"][0]
        return (f'<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>'
                f'<item><sparkle:shortVersionString>0.1.9</sparkle:shortVersionString>'
                f'<enclosure url="{gh.WEB}/releases/download/{TAG}/{dmg}" sparkle:edSignature="test"/>'
                '</item></channel></rss>').encode()


class MergeFixture(ReleaseFixture):
    def __init__(self):
        super().__init__()
        self.feature_heads = {4: "4" * 40, 5: "5" * 40}
        self.feature_bases = {4: "main", 5: "codex/first"}
        self.checked_bases = dict(self.feature_bases)
        self.feature_merges = set()
        self.feature_main_ci = {}
        self.writes = []

    def call(self, path, method="GET", payload=None, **kwargs):
        if method != "GET":
            self.writes.append((path, method, payload))
            number = int(path.split("/")[2])
            if method == "PATCH":
                self.feature_bases[number] = payload["base"]
                return {}
            self.feature_merges.add(number)
            return {"merged": True}
        if path in {"/pulls/4", "/pulls/5"}:
            number = int(path.rsplit("/", 1)[-1])
            repo = {"full_name": gh.REPO}
            return {"head": {"sha": self.feature_heads[number], "ref": "codex/first" if number == 4 else "codex/second",
                             "repo": repo},
                    "base": {"ref": self.feature_bases[number], "sha": MERGE, "repo": repo},
                    "draft": False, "merged": number in self.feature_merges,
                    "mergeable_state": self.pr_state, "state": "open", "merge_commit_sha": self.feature_heads[number]}
        if path.startswith("/actions/runs?"):
            for number, head in self.feature_heads.items():
                if f"head_sha={head}" in path:
                    main = "event=push" in path
                    event = "push" if main else "pull_request"
                    conclusion = self.feature_main_ci.get(number, "success") if main else self.review_ci
                    return {"workflow_runs": [
                        {"head_sha": head, "event": event, "name": name,
                         "status": "completed", "conclusion": conclusion, "html_url": f"https://github.com/actions/{number}",
                         "pull_requests": [{"number": number, "base": {"ref": self.checked_bases[number]}}]}
                        for name in gh.REQUIRED]}
        return super().call(path, **kwargs)


QUEUE = [{"pull_request": 4, "head_sha": "4" * 40},
         {"pull_request": 5, "head_sha": "5" * 40, "parent_pr": 4}]


class MergeQueueTests(unittest.TestCase):
    def test_queue_rejects_a_forward_dependency(self):
        with self.assertRaisesRegex(ValueError, "parent must precede"):
            gh.validated_queue(list(reversed(QUEUE)))

    def test_queue_waits_for_ci_and_head_changes_invalidate_merge(self):
        client = MergeFixture()
        client.review_ci = "failure"
        self.assertEqual(gh.inspect_queue(client, QUEUE)["phase"], "wait")
        client.review_ci = "success"
        approval = gh.inspect_queue(client, QUEUE)
        client.feature_heads[4] = "6" * 40
        with patch.object(gh, "owner_client", return_value=client):
            self.assertEqual(gh.advance_queue(Path("."), QUEUE, approval, enabled=True)["phase"], "wait")
        self.assertEqual(client.writes, [])

    def test_passing_recovery_commit_allows_queue_to_continue_after_failed_main(self):
        client = MergeFixture()
        client.feature_merges.add(4)
        client.feature_main_ci[4] = "failure"
        self.assertEqual(gh.inspect_queue(client, QUEUE)["phase"], "wait_main")
        queue = [QUEUE[0] | {"main_recovery_sha": MERGE}, QUEUE[1]]
        blocked = gh.inspect_queue(client, queue)
        client.main_ci = "failure"
        self.assertEqual(gh.inspect_queue(client, queue)["phase"], "wait_main")
        self.assertEqual(blocked["phase"], "retarget_feature")
        self.assertEqual(blocked["merged_prs"], [4])

    def test_discovered_stacked_pr_requires_its_current_base_on_main(self):
        client = MergeFixture()
        item = QUEUE[1] | {"parent_pr": None}
        self.assertEqual(gh.inspect_feature(client, item, {})["phase"], "retarget_feature")
        with patch.object(gh, "compare", return_value=False):
            self.assertEqual(gh.inspect_feature(client, item, {})["phase"], "wait")

    def test_retargeted_pr_ignores_old_runs_even_if_metadata_now_says_main(self):
        client = MergeFixture()
        client.feature_bases[5] = client.checked_bases[5] = "main"
        original = client.call
        def api(path, *args, **kwargs):
            if path.startswith("/issues/5/timeline"):
                return [{"event": "base_ref_changed", "created_at": "2026-12-01T14:00:00Z"}]
            result = original(path, *args, **kwargs)
            if path == "/pulls/5":
                result["updated_at"] = "2026-12-01T14:00:00Z"
            if path.startswith("/actions/runs?"):
                for run in result["workflow_runs"]:
                    run["created_at"] = "2026-12-01T13:00:00Z"
            return result
        with patch.object(client, "call", side_effect=api):
            result = gh.inspect_feature(client, QUEUE[1] | {"parent_pr": None}, {})
        self.assertEqual(result["phase"], "wait")
        self.assertIn("CI: waiting", result["detail"])

    def test_an_independent_pr_advances_while_another_waits(self):
        client = MergeFixture()
        client.feature_bases[5] = client.checked_bases[5] = "main"
        client.feature_heads[4] = "6" * 40
        queue = [QUEUE[0], {key: value for key, value in QUEUE[1].items() if key != "parent_pr"}]
        result = gh.inspect_queue(client, queue)
        self.assertEqual((result["phase"], result["pull_request"]), ("merge_feature", 5))
        self.assertEqual([row["pull_request"] for row in result["blockers"]], [4])

    def test_previous_merge_requires_its_exact_main_checks_before_next_action(self):
        client = MergeFixture()
        client.feature_merges.add(4)
        client.feature_main_ci[4] = "cancelled"
        blocked = gh.inspect_queue(client, QUEUE)
        self.assertEqual((blocked["phase"], blocked["pull_request"], blocked["merge_sha"]),
                         ("wait_main", 4, QUEUE[0]["head_sha"]))
        self.assertEqual(blocked["merged_prs"], [])
        client.feature_main_ci[4] = "success"
        ready = gh.inspect_queue(client, QUEUE)
        self.assertEqual((ready["phase"], ready["pull_request"], ready["merged_prs"]),
                         ("retarget_feature", 5, [4]))

    def test_only_owner_scope_choices_open_a_report(self):
        client = MergeFixture()
        client.pr_state = "unstable"
        job = {"name": "macos-extra", "status": "in_progress", "conclusion": None,
               "details_url": f"{gh.WEB}/actions/runs/8/job/9"}
        client.check_runs = [job]
        with patch.dict(os.environ, {"GITDOC_DEV_GITHUB_WRITES": "0"}):
            graph = build_graph(InMemorySaver(), release_client=lambda: client)
            config = {"configurable": {"thread_id": "decision-fixture"}}
            graph.invoke({"merge_queue": [QUEUE[0]]}, config)

            def current():
                return graph.get_state(config, subgraphs=True).tasks[0].state.values

            self.assertEqual(current()["open_reports"], [])
            job.update(status="completed", conclusion="cancelled")
            graph.invoke(Command(resume={"action": "refresh"}), config)
            self.assertEqual(current()["open_reports"], [])
            self.assertIn("macos-extra: cancelled", current()["github_merge"]["detail"])
            self.assertIn(job["details_url"], current()["github_merge"]["urls"])
            client.feature_heads[4] = "9" * 40
            graph.invoke(Command(resume={"action": "refresh"}), config)
            active = current()["open_reports"]
            self.assertEqual(len(active), 1)
            report = current()["deployment_reports"][active[0]]
            self.assertEqual(report["code"], "head_mismatch")
            self.assertIn("GitHub HEAD: " + "9" * 40, report["facts"])
            self.assertIn(f"{gh.WEB}/pull/4", report["links"])
            client.feature_heads[4] = QUEUE[0]["head_sha"]
            client.pr_state = "clean"
            graph.invoke(Command(resume={"action": "refresh"}), config)
            self.assertEqual(current()["open_reports"], [])
            self.assertIn(active[0], current()["deployment_reports"])

    def test_stacked_prs_merge_then_continue_to_verified_public_release(self):
        client = MergeFixture()

        def release_advance(root, batch, receipt, *, enabled):
            self.assertTrue(enabled)
            setattr(client, {"merge": "merged", "tag": "tag", "publish": "public"}[receipt["phase"]], True)
            return gh.inspect(client, batch)

        env = {"GITDOC_DEV_GITHUB_WRITES": "1"}
        with patch.object(gh, "owner_client", return_value=client), patch.dict(os.environ, env):
            app = build_graph(InMemorySaver(), release_client=lambda: client, release_advance=release_advance)
            config = {"configurable": {"thread_id": "merge-fixture"}}
            app.invoke({"merge_queue": QUEUE, "release_batch": BATCH}, config)

            def current():
                snapshot = app.get_state(config, subgraphs=True)
                return snapshot.tasks[0].state.values if snapshot.tasks else snapshot.values

            result = current()

            def expect_resume(key, phase, **extra):
                nonlocal result
                receipt = result[key]
                self.assertEqual(receipt["phase"], phase)
                app.invoke(Command(resume={"action": "approve", "phase": phase,
                                          "sha": receipt["sha"], **extra}), config)
                result = current()

            self.assertEqual(result["github_merge"]["phase"], "wait")
            self.assertEqual(client.feature_merges, {4})
            self.assertEqual(client.feature_bases[5], "main")
            app.invoke(Command(resume={"action": "refresh"}), config)
            result = current()
            self.assertEqual(result["github_merge"]["phase"], "wait")
            client.checked_bases[5] = "main"
            app.invoke(Command(resume={"action": "refresh"}), config)
            result = current()
            self.assertEqual(client.feature_merges, {4, 5})
            self.assertTrue(client.merged)
            expect_resume("github_release", "tag")
            expect_resume("github_release", "publish")
        self.assertEqual(result["status"], "released")
        self.assertEqual(result["open_reports"], [])
        self.assertEqual(result["github_merge"]["merged_prs"], [4, 5])
        self.assertEqual([(p, method) for p, method, _ in client.writes],
                         [("/pulls/4/merge", "PUT"), ("/pulls/5", "PATCH"), ("/pulls/5/merge", "PUT")])


class CleanupTests(unittest.TestCase):
    def test_clean_merged_worktree_only_and_local_ref_remains(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            root = folder / "root"
            root.mkdir()
            git(root, "init", "-b", "main")
            git(root, "config", "user.name", "Test")
            git(root, "config", "user.email", "test@example.invalid")
            git(root, "commit", "--allow-empty", "-m", "Root")
            for name in ("clean", "dirty", "ignored", "active", "locked", "unmerged", "release-v1.2.3", "tagged"):
                path = folder / name
                git(root, "worktree", "add", "-b", f"codex/{name}", str(path))
                git(path, "commit", "--allow-empty", "-m", name)
                if name != "unmerged":
                    git(root, "merge", "--no-ff", "-m", f"Merge {name}", f"codex/{name}")
            (folder / "dirty" / "user-note").write_text("keep")
            (root / ".git" / "info" / "exclude").write_text("private.sqlite3\n")
            (folder / "ignored" / "private.sqlite3").write_text("keep")
            git(root, "worktree", "lock", str(folder / "locked"))
            result = cleanup_merged_worktrees(root, rev(root), active_paths={folder / "active"},
                                              release_heads={rev(root, "codex/tagged")})
            self.assertEqual(result["removed"], [str((folder / "clean").resolve())])
            self.assertFalse((folder / "clean").exists())
            for name in ("dirty", "ignored", "active", "locked", "unmerged", "release-v1.2.3", "tagged"):
                self.assertTrue((folder / name).exists())
            git(root, "show-ref", "--verify", "refs/heads/codex/clean")

    def test_release_inventory_only_protects_tags_and_explicit_targets(self):
        def api(path, **_):
            if path.startswith("/releases?"):
                return [{"tag_name": "v0.1.9", "target_commitish": "codex/version", "draft": False},
                        {"tag_name": "v0.1.8", "target_commitish": HEAD, "draft": False}]
            if path == "/git/ref/tags/v0.1.9":
                return {"object": {"type": "tag", "sha": "3" * 40}}
            if path == "/git/tags/" + "3" * 40:
                return {"object": {"type": "commit", "sha": MERGE}}
            if path == "/git/ref/tags/v0.1.8":
                return {"object": {"type": "commit", "sha": HEAD}}
            raise AssertionError(path)

        self.assertEqual(gh.release_retention(SimpleNamespace(call=api)),
                         ({HEAD, MERGE}, {"codex/version"}))

    def test_remote_cleanup_pins_deletions_and_honors_keep_and_open_prs(self):
        repo = {"full_name": gh.REPO}
        names = ["remove", "label", "local-config", "open-base", "moved", "protected", "checked-out", "custom-release"]

        def head(name):
            return {"repo": repo, "ref": "codex/" + name, "sha": HEAD}

        def api(path, **_):
            if path.startswith("/pulls?state=open&per_page"):
                return [{"head": head("elsewhere"), "base": head("open-base")}]
            if path.startswith("/pulls?state=closed"):
                return [{"head": head(name), "merge_commit_sha": MERGE, "merged_at": "same-day",
                         "labels": [{"name": "keep-branch"}] if name == "label" else []} for name in names]
            if path.startswith("/branches/"):
                name = path.rsplit("%2F", 1)[1]
                return {"protected": name == "protected", "commit": {"sha": MERGE if name == "moved" else HEAD}}
            if path.startswith("/pulls?state=open&"):
                return []
            raise AssertionError(path)

        def local_git(root, *args, **_):
            return SimpleNamespace(returncode=0, stdout=("branch refs/heads/codex/checked-out\n"
                                                         if args[0] == "worktree" else ""))

        with (patch.object(gh, "git", side_effect=local_git),
              patch.object(gh.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as push,
              patch.dict(os.environ, {"GITDOC_DEV_KEEP_BRANCHES": "codex/local-config"})):
            result = gh.cleanup_remote_branches(Path("."), SimpleNamespace(call=api), MERGE,
                                                release_branches={"codex/custom-release"})
        self.assertEqual(result["removed"], ["codex/remove"])
        self.assertEqual(set(result["retained"]), {"codex/" + name for name in names[1:]})
        push.assert_called_once()
        self.assertEqual(push.call_args.args[0],
                         ["git", "push", f"--force-with-lease=refs/heads/codex/remove:{HEAD}",
                          "origin", ":refs/heads/codex/remove"])


class ReleaseTests(unittest.TestCase):
    def test_packing_one_feature_is_not_a_batch(self):
        with self.assertRaises(ValueError):
            gh.validated_batch(BATCH | {"feature_prs":[4]})

    def test_review_main_checks_and_signed_package_gate_each_step(self):
        client = ReleaseFixture()
        client.pr_state = "blocked"
        self.assertEqual(gh.inspect(client,BATCH)["phase"],"wait")
        client.pr_state = "clean"
        self.assertEqual(gh.inspect(client,BATCH)["phase"],"merge")
        client.merged = True
        client.main_ci = "failure"
        failed = gh.inspect(client, BATCH)
        self.assertEqual(failed["phase"], "wait")
        self.assertEqual((failed["recovery"]["stage"], failed["recovery"]["sha"]), ("main_ci", MERGE))
        self.assertEqual({item["name"] for item in failed["recovery"]["checks"]}, set(gh.REQUIRED))
        client.main_ci = "success"
        self.assertEqual(gh.inspect(client,BATCH)["phase"],"tag")
        client.tag = True
        self.assertEqual(gh.inspect(client,BATCH)["phase"],"publish")
        client.public = True
        result = gh.inspect(client,BATCH)
        self.assertEqual((result["phase"],result["sha"]),("released",MERGE))

    def test_publication_waits_for_latest_stable_feed(self):
        client = ReleaseFixture()
        client.merged = client.tag = client.public = True
        client.latest_public = False
        self.assertEqual(gh.inspect(client,BATCH)["phase"],"wait")

    def test_feature_commit_must_exist_in_batch(self):
        client = ReleaseFixture()
        client.feature_included = False
        with self.assertRaisesRegex(gh.ReleaseError,"Feature PR #4"):
            gh.inspect(client,BATCH)

    def test_writes_disabled_never_access_owner_credentials(self):
        with patch.object(gh,"owner_client") as owner:
            result = gh.advance(Path("."),BATCH,{"phase":"merge"},enabled=False)
            self.assertEqual(result["phase"],"wait")
            owner.assert_not_called()

    def test_stale_approval_does_not_allow_any_write(self):
        client = ReleaseFixture()
        with (patch.object(gh,"owner_client",return_value=client),
              patch.dict(os.environ, {"GITDOC_DEV_APPROVED_BATCH_SHA256": gh.batch_fingerprint(BATCH)})):
            result = gh.advance(Path("."),BATCH,{"phase":"merge","sha":MERGE},enabled=True)
        self.assertEqual(result["sha"],HEAD)

    def test_local_approval_fingerprint_binds_release_notes_and_blocks_unapproved_input(self):
        approved = gh.batch_fingerprint(BATCH)
        with (patch.object(gh,"owner_client") as owner,
              patch.dict(os.environ, {"GITDOC_DEV_APPROVED_BATCH_SHA256":approved})):
            changed = BATCH | {"notes":"Different notes"}
            result = gh.advance(Path("."),changed,{"phase":"merge","sha":HEAD},enabled=True)
            self.assertEqual(result["phase"],"wait")
            owner.assert_not_called()

    def test_changed_feed_tag_is_rejected(self):
        client = ReleaseFixture()
        with self.assertRaisesRegex(gh.ReleaseError,"appcast"):
            gh.verify_appcast(client.download(f"/releases/download/{TAG}/gitdoc-macos-arm64-appcast.xml")
                              .replace(b"0.1.9</",b"0.1.7</"),TAG)


class PackageCacheTests(unittest.TestCase):
    def test_same_commit_skips_build_new_commit_reuses_directory_but_builds_app(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "worktree"
            target = Path(folder) / "cache"
            native = target / cache.TARGET / "release"
            path.mkdir()
            calls = []
            def fake_check(p, name, args, **kwargs):
                calls.append(args[1])
                if args[1] == "build":
                    native.mkdir(parents=True,exist_ok=True)
                    for name in cache.BINARIES:
                        (native/name).write_text("new")
                return {"passed":True}
            with patch.object(cache,"run_check",side_effect=fake_check):
                self.assertFalse(cache.build_and_copy(path,target,HEAD,"Cargo")["cache_hit"])
                self.assertTrue(cache.build_and_copy(path,target,HEAD,"Cargo")["cache_hit"])
                self.assertFalse(cache.build_and_copy(path,target,MERGE,"Cargo")["cache_hit"])
            self.assertEqual(calls,["clean","build","clean","build"])
            self.assertEqual((target/".verified-sha").read_text(),MERGE)

    def test_package_classification_requires_known_transient_output(self):
        unknown = run_check(Path("."),"Package",["sh","-c","echo bad-signature; exit 1"],package_network=True)
        network = run_check(Path("."),"Package",["sh","-c","echo 'curl: (28) timeout'; exit 1"],package_network=True)
        self.assertNotIn("failure_kind",unknown)
        self.assertEqual(network["failure_kind"],"transient")


class ScopedCITests(unittest.TestCase):
    def test_scoped_gate_replaces_legacy_updater_only_on_its_exact_attempt(self):
        client = ReleaseFixture()
        client.updater_ci = None
        for gate, status in ((None, "waiting"), ("success", "passed"), ("failure", "failed")):
            with self.subTest(gate=gate):
                client.scoped_gate = gate
                self.assertEqual(gh.required_runs(client, MERGE, "push", gh.REQUIRED, branch="main")[0], status)
        client.scoped_gate = None
        client.updater_ci = "failure"
        self.assertEqual(gh.required_runs(client, MERGE, "push", gh.REQUIRED, branch="main")[0], "failed")

    def test_tag_packaging_cannot_publish_without_a_passing_updater_gate(self):
        client = ReleaseFixture()
        client.merged = client.tag = True
        for gate in (None, "skipped", "failure"):
            with self.subTest(gate=gate):
                client.release_gate = gate
                receipt = gh.inspect(client, BATCH)
                self.assertEqual(receipt["phase"], "wait")
                self.assertIn("updater regression", receipt["detail"])
        client.release_gate = "success"
        self.assertEqual(gh.inspect(client, BATCH)["phase"], "publish")
