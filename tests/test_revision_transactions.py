"""Product revision transactions with a stateful repository port double."""

import hashlib
import subprocess
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import store
import version_objects
from gitdoc import bootstrap
from qa.engine_contracts.memory_revisions import MemoryRevisions
from qa.engine_contracts.sqlite_cases import upload
from workflow import review_revision, save_proposal


class RevisionTransactionTests(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryRevisions()
        self.enterContext(patch.object(bootstrap, "revision_transaction", self.repo.transaction))
        self.document, self.base = bootstrap.register_document("Synthetic", upload(b"header\noriginal\n"))

    def change(self, data, **options):
        return save_proposal(self.document, "main", self.base, upload(data), "change", **options)

    def assert_head(self, expected):
        self.assertEqual(self.repo.documents[self.document]["current_id"], expected)
        self.assertEqual(self.repo.branch(self.document, "main")["head_id"], expected)

    def test_save_rollback_includes_object_and_version_and_can_retry(self):
        data = b"header\nupdated\n"
        with patch.object(self.repo, "move_head", side_effect=OSError("injected failure")):
            with self.assertRaisesRegex(OSError, "injected failure"):
                self.change(data, use_workspace_policy=True)
        self.assert_head(self.base)
        self.assertEqual((len(self.repo.versions), len(self.repo.objects)), (1, 1))
        saved = self.change(data, use_workspace_policy=True)
        self.assert_head(saved)
        row = self.repo.version(self.document, saved, content=True)
        self.assertEqual((row["content"], row["number"]), (data, 2))

    def test_review_failure_rolls_back_the_decision_and_both_heads(self):
        draft = self.change(b"header\npending\n")
        with patch.object(self.repo, "move_head", side_effect=OSError("injected failure")):
            with self.assertRaisesRegex(OSError, "injected failure"):
                review_revision(self.document, draft, "approve", self.base, "note")
        self.assert_head(self.base)
        row = self.repo.version(self.document, draft)
        self.assertEqual((row["status"], row["review_note"], row["reviewed_at"]), ("pending", None, None))
        review_revision(self.document, draft, "approve", self.base, "note")
        self.assert_head(draft)
        row = self.repo.version(self.document, draft)
        self.assertEqual((row["status"], row["review_note"]), ("approved", "note"))
        self.assertRegex(row["reviewed_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def test_stale_draft_can_be_rejected_without_moving_the_approved_head(self):
        rejected_data = b"header\nfirst proposal\n"
        rejected = self.change(rejected_data)
        approved = self.change(b"header\nsecond proposal\n")
        review_revision(self.document, approved, "approve", self.base)
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            review_revision(self.document, rejected, "approve", self.base)
        review_revision(self.document, rejected, "reject", self.base, " Stale proposal ")
        with self.assertRaisesRegex(ValueError, "이미 검토"):
            review_revision(self.document, rejected, "reject", self.base)
        self.assert_head(approved)
        row = self.repo.version(self.document, rejected, content=True)
        self.assertEqual((row["status"], row["review_note"], row["base_id"], row["content"]),
                         ("rejected", "Stale proposal", self.base, rejected_data))

    def test_concurrent_auto_approvals_allow_one_save_from_the_same_head(self):
        start = threading.Barrier(2)

        def save(data):
            start.wait(timeout=5)
            try:
                return self.change(data, use_workspace_policy=True)
            except ValueError as error:
                return str(error)

        payloads = [b"header\na\n", b"header\nb\n"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, payloads))
        saved, = (result for result in results if type(result) is int)
        stale, = (result for result in results if isinstance(result, str))
        self.assertIn("확정본이 변경", stale)
        self.assert_head(saved)
        self.assertEqual(self.repo.version(self.document, saved, content=True)["content"],
                         payloads[results.index(saved)])
        self.assertEqual((len(self.repo.versions), len(self.repo.objects)), (2, 2))

    def test_hwpx_proposal_reopens_in_its_original_format(self):
        from qa.engine_contracts.hwpx_ranges import hwpx_sample

        def hwpx(data):
            return "synthetic.hwpx", "hwpx", len(data), hashlib.sha256(data).hexdigest(), "", "", data

        initial, edited = hwpx_sample("\n"), hwpx_sample("\t")
        document_id, original = bootstrap.register_document("Synthetic Hangul", hwpx(initial))
        draft = save_proposal(document_id, "main", original, hwpx(edited), "Change separator")
        self.assertEqual(self.repo.version(document_id, draft)["status"], "pending")
        review_revision(document_id, draft, "approve", original)
        approved = self.repo.version(document_id, draft, content=True)
        self.assertEqual((approved["extension"], approved["status"]), ("hwpx", "approved"))
        self.assertEqual(approved["content"], edited)
        self.assertEqual(self.repo.version(document_id, original, content=True)["content"], initial)

    def test_invalid_external_codec_result_falls_back_before_storage(self):
        data = b"header\n" + b"test,example\n" * 512
        for invalid in (b"broken", zlib.compress(b"other")):
            with self.subTest(invalid=invalid):
                self.assertEqual(version_objects.inflated(version_objects.pack_snapshot(data, lambda _: invalid),
                                                          len(data)), data)

    def test_failed_rust_process_falls_back_and_commits_a_readable_version(self):
        data = b"header\n" + b"fallback,example\n" * 512
        tool = Path(__file__).resolve()
        failure = subprocess.CompletedProcess([str(tool), "pack-snapshot"], 2, stdout=b"", stderr=b"failed")
        with patch.object(store, "version_tool_binary", return_value=tool), \
                patch.object(store.subprocess, "run", return_value=failure) as run:
            packed = version_objects.pack_snapshot(data, store.rust_snapshot)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [str(tool), "pack-snapshot"])
        self.assertEqual(run.call_args.kwargs["input"], data)
        self.assertEqual(packed, zlib.compress(data, level=3))
        saved = self.change(version_objects.inflated(packed, len(data)), use_workspace_policy=True)
        self.assert_head(saved)
        self.assertEqual(self.repo.version(self.document, saved, content=True)["content"], data)
