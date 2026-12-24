import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from gitdoc.application.use_cases.branches import create_branch, split_branch
from gitdoc.application.use_cases.revisions import append, propose, register_initial, review
from qa.engine_contracts.memory_revisions import MemoryBranches
from qa.engine_contracts.sqlite_cases import upload


class BranchSplitTests(unittest.TestCase):
    def setUp(self):
        repo = self.repo = MemoryBranches()
        self.doc, self.start = register_initial(repo, "Original", upload(b"first"))
        self.main = append(repo, repo.branch(self.doc, "main"), upload(b"main"), "Main changes")
        create_branch(repo, self.doc, "sibling", self.start)
        create_branch(repo, self.doc, "proposal", self.start)
        branch = repo.branch(self.doc, "proposal")
        self.branch = branch["id"]
        self.first = append(repo, branch, upload(b"proposal"), "First branch change")
        self.rejected = self.propose(self.first, "Rejected change")
        self.reject(self.rejected, self.first)
        self.head = self.append_to_proposal(b"head", "Branch head")

    def append_to_proposal(self, content, reason, **fields):
        return append(self.repo, self.repo.branch(self.doc, "proposal"), upload(content), reason, **fields)

    def propose(self, base, reason):
        return propose(self.repo.transaction, self.doc, "proposal", base, upload(reason.encode()), reason)

    def reject(self, version, base):
        review(self.repo.transaction, lambda: "2026-01-01T00:00:00Z", self.doc, version, "reject", base,
               "Keep review note")

    def split(self, **kwargs):
        fields = dict(document_id=self.doc, name="proposal", branch_id=self.branch, expected_head=self.head,
                      title="Independent", confirmed=True)
        return split_branch(self.repo.transaction, **(fields | kwargs))

    def snapshot(self):
        return deepcopy((self.repo.documents, self.repo.branches, self.repo.versions, self.repo.splits,
                         self.repo.objects))

    def test_saved_history_remains_independent_and_preserves_source_ids(self):
        repo = self.repo
        original_versions = repo.split_versions(self.doc)
        result = self.split()
        new_doc, new_head = result["document_id"], result["head_id"]
        self.assertNotEqual(new_doc, self.doc)
        self.assertEqual(result["version_count"], 4)
        self.assertEqual(result["origin"]["source_head_id"], self.head)
        self.assertEqual(result["origin"]["source_branch"], "proposal")
        self.assertEqual(repo.documents[self.doc]["current_id"], self.main)
        self.assertEqual(repo.branch(self.doc, "sibling")["head_id"], self.start)
        self.assertIsNone(repo.branch(self.doc, "proposal"))
        self.assertEqual(repo.detached_branch(self.doc, "proposal"),
                         {"document_id": new_doc, "source_head_id": self.head})

        history = list(reversed(repo.history(repo.branch(new_doc, "main"))))
        self.assertEqual([row["version_label"] for row in history], ["v1.0.0", "v1.0.1", "v1.0.2", "v1.0.3"])
        self.assertEqual([row["status"] for row in history], ["approved", "approved", "rejected", "approved"])
        self.assertEqual([row["base_id"] for row in history],
                         [None, history[0]["id"], history[1]["id"], history[1]["id"]])
        self.assertEqual(history[2]["review_note"], "Keep review note")
        self.assertEqual(history[-1]["id"], new_head)
        for before, after in zip((self.start, self.first, self.rejected, self.head), history, strict=True):
            self.assertEqual(repo.upload(self.doc, before), repo.upload(new_doc, after["id"]))

        new_version = propose(repo.transaction, new_doc, "main", new_head, upload(b"independent"),
                              "Independent change", use_workspace_policy=True)
        self.assertEqual(repo.documents[new_doc]["current_id"], new_version)
        self.assertEqual(repo.split_versions(self.doc), original_versions)
        with self.assertRaisesRegex(ValueError, "이미 분리"):
            self.split()
        create_branch(repo, self.doc, "proposal", self.head)
        with self.assertRaisesRegex(ValueError, "브랜치가 변경"):
            self.split()
        self.assertEqual(len(repo.documents), 2)

    def test_branch_with_only_a_shared_snapshot_can_be_split(self):
        branch = self.repo.branch(self.doc, "sibling")
        result = self.split(name="sibling", branch_id=branch["id"], expected_head=self.start)
        self.assertEqual(result["version_count"], 1)
        new = self.repo.version(result["document_id"], result["head_id"])
        self.assertEqual((new["base_id"], new["version_label"]), (None, "v1.0.0"))
        self.assertEqual(self.repo.documents[self.doc]["current_id"], self.main)

    def assert_refused_without_writes(self, error, **kwargs):
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, error):
            self.split(**kwargs)
        self.assertEqual(before, self.snapshot())

    def test_confirm_main_stale_pending_dependency_and_cross_branch_restore(self):
        self.assert_refused_without_writes("동의", confirmed=False)
        self.assert_refused_without_writes("기본 브랜치", name="main")
        self.assert_refused_without_writes("변경되었습니다", expected_head=self.start)

        pending = self.propose(self.head, "Pending")
        self.assert_refused_without_writes("검토 대기")
        self.reject(pending, self.head)
        create_branch(self.repo, self.doc, "dependent", self.head)
        self.assert_refused_without_writes("다른 브랜치에서")
        del self.repo.branches[self.doc, "dependent"]
        self.head = self.append_to_proposal(b"main", "Cross-branch restore", restored_from=self.main)
        self.assert_refused_without_writes("병합 또는 복원")

    def test_failure_after_clone_rolls_back_and_concurrent_retry_creates_one_document(self):
        before = self.snapshot()
        archive_branch = self.repo.archive_branch

        def fail_after_archive(branch, destination_id):
            archive_branch(branch, destination_id)
            raise self.repo.constraint_error("split test")

        with patch.object(self.repo, "archive_branch", side_effect=fail_after_archive):
            with self.assertRaisesRegex(self.repo.constraint_error, "split test"):
                self.split()
        self.assertEqual(before, self.snapshot())
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.split) for _ in range(2)]
        outcomes = [future.exception() for future in futures]
        self.assertEqual(outcomes.count(None), 1)
        self.assertIn("이미 분리", str(next(error for error in outcomes if error)))
        self.assertEqual(len(self.repo.documents), 2)
