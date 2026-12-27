import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import gitdoc_src  # noqa: F401
from gitdoc.application.use_cases.branches import create_branch, reset_branch, restore_revision
from gitdoc.application.use_cases.revisions import append, propose, register_initial
from qa.engine_contracts.memory_revisions import MemoryBranches
from qa.engine_contracts.sqlite_cases import upload


class BranchResetTests(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryBranches()
        self.original = upload(b"first")
        self.doc, self.first = register_initial(self.repo, "Synthetic", self.original)
        main = self.repo.branch(self.doc, "main")
        self.second = append(self.repo, main, upload(b"second"), "Second")

    def history_ids(self, name):
        return [row["id"] for row in self.repo.history(self.repo.branch(self.doc, name))]

    def test_concurrent_restores_from_the_same_head_insert_one_revision(self):
        start = Barrier(2)

        def restore():
            start.wait(timeout=5)
            try:
                return restore_revision(self.repo.transaction, self.doc, "main", self.first, self.second, "Restore")
            except ValueError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = [future.result() for future in (pool.submit(restore), pool.submit(restore))]
        restored, = [result for result in outcomes if isinstance(result, int)]
        conflict, = [result for result in outcomes if isinstance(result, str)]
        self.assertIn("지금은 이 버전을 복원할 수 없습니다", conflict)
        self.assertEqual(self.repo.branch(self.doc, "main")["head_id"], restored)
        self.assertEqual(self.repo.documents[self.doc]["current_id"], restored)
        self.assertEqual(self.history_ids("main"), [restored, self.second, self.first])
        self.assertEqual(self.repo.version(self.doc, restored)["restored_from"], self.first)
        self.assertEqual(self.repo.content(self.doc, restored), self.original[-1])
        self.assertEqual(len(self.repo.versions), 3)

    def test_rewind_updates_main_and_keeps_removed_commits_and_drafts_in_recovery(self):
        create_branch(self.repo, self.doc, "other", self.second)
        draft = propose(self.repo.transaction, self.doc, "main", self.second, upload(b"third"), "Pending")
        with self.assertRaisesRegex(ValueError, "변경되었습니다"):
            reset_branch(self.repo.transaction, self.doc, "main", self.first, self.first)
        result = reset_branch(self.repo.transaction, self.doc, "main", self.first, self.second)
        self.assertEqual(result["removed_commits"], 1)
        self.assertEqual(self.repo.documents[self.doc]["current_id"], self.first)
        self.assertEqual(self.history_ids("main"), [self.first])
        self.assertEqual(self.history_ids("other"), [self.second, self.first])
        self.assertEqual(self.history_ids(result["recovery_branch"]), [draft, self.second, self.first])
        with self.assertRaisesRegex(ValueError, "이전 확정"):
            reset_branch(self.repo.transaction, self.doc, "main", self.second, self.first)
