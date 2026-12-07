"""Save/review integration on disposable SQLite databases and the optional Rust codec."""

import hashlib
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import store
import version_objects
import version_reader
from workflow import review_revision, save_proposal


def upload(data):
    return ("synthetic.csv", "csv", len(data), hashlib.sha256(data).hexdigest(), "", "", data)


class RevisionTransactionTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        database = Path(directory) / "test.sqlite"
        self.enterContext(patch.object(store, "DATABASE", database))
        self.enterContext(patch.dict(os.environ, {"DOCVERS_DB": str(database), "GITDOC_SNAPSHOT_CODEC": "python"}))
        store.initialize()
        with store.database(write=True) as db:
            self.document = store.create_document(db, "Synthetic", upload(b"header\noriginal\n"))
            self.base = store.find_document(db, self.document)["current_id"]

    def change(self, data, **options):
        return save_proposal(self.document, "main", self.base, upload(data), "change", **options)

    def assert_head(self, db, expected):
        self.assertEqual(store.find_document(db, self.document)["current_id"], expected)
        self.assertEqual(store.find_branch(db, self.document, "main")["head_id"], expected)

    def test_save_rollback_includes_object_and_version_and_can_retry(self):
        data = b"header\nupdated\n"
        with store.database(write=True) as db:
            db.execute("""CREATE TRIGGER fail_head BEFORE UPDATE OF current_id ON documents
                          BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
            self.change(data, use_workspace_policy=True)
        with store.database(write=True) as db:
            self.assert_head(db, self.base)
            self.assertEqual(db.execute("SELECT count(*) FROM versions").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM version_objects").fetchone()[0], 1)
            db.execute("DROP TRIGGER fail_head")
        saved = self.change(data, use_workspace_policy=True)
        with store.database() as db:
            self.assert_head(db, saved)
            self.assertEqual(store.read_version_content(db, saved), data)
            self.assertEqual(store.find_version(db, self.document, saved)["number"], 2)

    def test_review_failure_rolls_back_the_decision_and_both_heads(self):
        draft = self.change(b"header\npending\n")
        with store.database(write=True) as db:
            db.execute("""CREATE TRIGGER fail_head BEFORE UPDATE OF current_id ON documents
                          BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
            review_revision(self.document, draft, "approve", self.base, "note")
        with store.database(write=True) as db:
            self.assert_head(db, self.base)
            row = store.find_version(db, self.document, draft)
            self.assertEqual((row["status"], row["review_note"], row["reviewed_at"]), ("pending", None, None))
            db.execute("DROP TRIGGER fail_head")
        review_revision(self.document, draft, "approve", self.base, "note")
        with store.database() as db:
            self.assert_head(db, draft)
            row = store.find_version(db, self.document, draft)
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
        with store.database() as db:
            self.assert_head(db, approved)
            row = store.find_version(db, self.document, rejected)
            self.assertEqual((row["status"], row["review_note"], row["base_id"]),
                             ("rejected", "Stale proposal", self.base))
            self.assertEqual(store.read_version_content(db, rejected), rejected_data)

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
        with store.database() as db:
            self.assert_head(db, saved)
            self.assertEqual(store.read_version_content(db, saved), payloads[results.index(saved)])
            self.assertEqual(db.execute("SELECT count(*) FROM versions").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM version_objects").fetchone()[0], 2)

    def test_hwpx_proposal_reopens_in_its_original_format(self):
        from desktop.bridge import save_file
        from mcp_server import register_document, review_draft, submit_revision
        from test_hangul_text_edit_preservation import hwpx_sample

        folder = store.DATABASE.parent
        original, edited, reopened = (folder / f"{name}.hwpx" for name in ("original", "edited", "reopened"))
        initial_bytes, edited_bytes = hwpx_sample("\n"), hwpx_sample("\t")
        original.write_bytes(initial_bytes)
        edited.write_bytes(edited_bytes)
        base = register_document(str(original), "Synthetic Hangul")["version"]
        document_id, base_id = base["document_id"], base["id"]
        draft = submit_revision(document_id, base_id, str(edited), "Change separator")["version"]
        self.assertEqual(draft["status"], "pending")
        approved = review_draft(document_id, draft["id"], "approve", base_id)["version"]
        self.assertEqual((approved["extension"], approved["status"]), ("hwpx", "approved"))
        save_file(document_id, approved["id"], str(reopened), "hwpx")
        self.assertEqual(reopened.read_bytes(), edited_bytes)
        self.assertEqual(version_reader.content(document_id, base_id), initial_bytes)

    def test_invalid_external_codec_result_falls_back_before_storage(self):
        data = b"header\n" + b"test,example\n" * 512
        for invalid in (b"broken", zlib.compress(b"other")):
            with self.subTest(invalid=invalid):
                self.assertEqual(version_objects.inflated(version_objects.pack_snapshot(data, lambda _: invalid),
                                                          len(data)), data)

    def test_experimental_rust_snapshots_reopen_in_both_readers(self):
        tool = store.version_tool_binary()
        if not tool.is_file():
            self.skipTest("requires a built gitdoc-version-reader")
        data = b"header\n" + b"test,example\n" * 512
        expected = subprocess.check_output([str(tool), "pack-snapshot"], input=data, timeout=30)
        with patch.dict(os.environ, {"GITDOC_SNAPSHOT_CODEC": "rust"}):
            with patch.object(store, "rust_snapshot", wraps=store.rust_snapshot) as codec:
                draft = self.change(data)
                codec.assert_called_once_with(data)
        review_revision(self.document, draft, "approve", self.base)
        with patch.object(store, "rust_snapshot") as codec, patch.dict(os.environ, {"GITDOC_SNAPSHOT_CODEC": "rust"}):
            with self.assertRaisesRegex(ValueError, "같은 파일"):
                save_proposal(self.document, "main", draft, upload(data), "duplicate")
            codec.assert_not_called()
        with store.database() as db:
            self.assert_head(db, draft)
            self.assertEqual(store.read_version_content(db, draft), data)
            row = db.execute("SELECT codec, payload FROM version_objects WHERE sha256 = ?",
                             (upload(data)[3],)).fetchone()
            self.assertEqual(tuple(row), ("zlib", expected))
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust"}):
            self.assertEqual(version_reader.content(self.document, draft), data)
            self.assertEqual(version_reader.last_adapter, "rust")

    def test_failed_rust_process_falls_back_and_commits_a_readable_version(self):
        data = b"header\n" + b"fallback,example\n" * 512
        # The executable lookup succeeds, but the encoder exits before producing a snapshot.
        tool = Path(__file__).resolve()
        failure = subprocess.CompletedProcess([str(tool), "pack-snapshot"], 2, stdout=b"", stderr=b"failed")
        with (
            patch.dict(os.environ, {"GITDOC_SNAPSHOT_CODEC": "rust"}),
            patch.object(store, "version_tool_binary", return_value=tool),
            patch.object(store.subprocess, "run", return_value=failure) as run,
        ):
            saved = self.change(data, use_workspace_policy=True)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [str(tool), "pack-snapshot"])
        self.assertEqual(run.call_args.kwargs["input"], data)
        with store.database() as db:
            self.assert_head(db, saved)
            row = db.execute("SELECT codec, payload FROM version_objects WHERE sha256 = ?",
                             (upload(data)[3],)).fetchone()
            self.assertEqual(tuple(row), ("zlib", zlib.compress(data, level=3)))
            self.assertEqual(store.read_version_content(db, saved), data)


if __name__ == "__main__":
    unittest.main()
