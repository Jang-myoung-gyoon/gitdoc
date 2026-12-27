"""Physical SQLite counterparts of the product save and review regressions."""

import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import store
import version_objects
from delimited import TABLE_NAME
from desktop import bridge
from gitdoc import bootstrap
from qa.engine_contracts.sqlite_cases import upload
from test_legacy_ppt import ENABLED, deck
from uploads import prepare_upload

ORIGINAL = b"name,score\r\nalpha,1\r\n"
PASTE = {"operation": "paste_cells", "sheet": TABLE_NAME, "cell": "B2", "clipboard": "2"}


class RevisionPersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        database = Path(directory) / "revisions.sqlite3"
        self.enterContext(patch.object(store, "DATABASE", database))
        self.enterContext(patch.dict(os.environ, {"DOCVERS_DB": str(database), "GITDOC_SNAPSHOT_CODEC": "python"}))
        store.initialize()
        self.document, self.base = bootstrap.register_document("Synthetic", prepare_upload("synthetic.csv", ORIGINAL))

    def change(self, data, **options):
        return bootstrap.save_proposal(self.document, "main", self.base, upload(data), "change", **options)

    def assert_head(self, db, expected):
        self.assertEqual(store.find_document(db, self.document)["current_id"], expected)
        self.assertEqual(store.find_branch(db, self.document, "main")["head_id"], expected)

    def counts(self, db):
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("versions", "version_objects"))

    def fail_head_update(self):
        with store.database(write=True) as db:
            db.execute("""CREATE TRIGGER fail_head BEFORE UPDATE OF current_id ON documents
                          BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")

    def test_object_storage_failure_leaves_no_partial_version_and_can_retry(self):
        def edit():
            return bootstrap.save_document_edit(self.document, "main", self.base, PASTE, "edit", "cell",
                                                use_workspace_policy=True)

        with patch.object(version_objects, "put", side_effect=OSError("injected storage failure")):
            with self.assertRaisesRegex(OSError, "injected storage failure"):
                edit()
        with store.database() as db:
            self.assert_head(db, self.base)
            self.assertEqual(self.counts(db), (1, 1))
        saved = edit()
        with store.database() as db:
            self.assert_head(db, saved)
            self.assertEqual(self.counts(db), (2, 2))
            self.assertEqual(store.read_version_content(db, self.base), ORIGINAL)
            self.assertEqual(store.read_version_content(db, saved), b"name,score\r\nalpha,2\r\n")

    def test_save_rollback_includes_object_and_version_and_can_retry(self):
        data = b"header\nupdated\n"
        self.fail_head_update()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
            self.change(data, use_workspace_policy=True)
        with store.database(write=True) as db:
            self.assert_head(db, self.base)
            self.assertEqual(self.counts(db), (1, 1))
            db.execute("DROP TRIGGER fail_head")
        saved = self.change(data, use_workspace_policy=True)
        with store.database() as db:
            self.assert_head(db, saved)
            self.assertEqual(store.read_version_content(db, saved), data)
            self.assertEqual(store.find_version(db, self.document, saved)["number"], 2)

    def test_review_failure_rolls_back_the_decision_and_both_heads(self):
        draft = self.change(b"header\npending\n")
        self.fail_head_update()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
            bootstrap.review_revision(self.document, draft, "approve", self.base, "note")
        with store.database(write=True) as db:
            self.assert_head(db, self.base)
            row = store.find_version(db, self.document, draft)
            self.assertEqual((row["status"], row["review_note"], row["reviewed_at"]), ("pending", None, None))
            db.execute("DROP TRIGGER fail_head")
        bootstrap.review_revision(self.document, draft, "approve", self.base, "note")
        with store.database() as db:
            self.assert_head(db, draft)
            row = store.find_version(db, self.document, draft)
            self.assertEqual((row["status"], row["review_note"]), ("approved", "note"))
            self.assertRegex(row["reviewed_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def test_rejected_draft_persists_without_moving_either_head(self):
        rejected_data = b"header\nfirst proposal\n"
        rejected = self.change(rejected_data)
        approved = self.change(b"header\nsecond proposal\n", use_workspace_policy=True)
        bootstrap.review_revision(self.document, rejected, "reject", self.base, " Stale proposal ")
        with store.database() as db:
            self.assert_head(db, approved)
            row = store.find_version(db, self.document, rejected)
            self.assertEqual((row["status"], row["review_note"], row["base_id"]),
                             ("rejected", "Stale proposal", self.base))
            self.assertEqual(store.read_version_content(db, rejected), rejected_data)


class LegacyPptPersistenceTests(unittest.TestCase):
    def test_failed_version_insert_rolls_back_the_native_edit(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        database = folder / "revisions.sqlite3"
        self.enterContext(patch.object(store, "DATABASE", database))
        self.enterContext(patch.dict(os.environ, {
            **ENABLED, "DOCVERS_DB": str(database), "GITDOC_SNAPSHOT_CODEC": "python",
        }))
        store.initialize()
        source = deck()
        original = folder / "synthetic.ppt"
        original.write_bytes(source)
        document = bridge.register(str(original), "Synthetic PPT")
        with store.database(write=True) as db:
            base = store.find_branch(db, document, "main")["head_id"]
            db.execute("""CREATE TRIGGER reject_ppt_version AFTER INSERT ON versions
                          BEGIN SELECT RAISE(ABORT, 'synthetic version insert failure'); END""")
        block = next(block for block in bridge.edit_contents(document, base) if block["text"] == "Body line A")
        fields = {"operation": "edit_blocks", "changes": [{"id": block["id"], "text": "Body line Z"}]}
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic version insert failure"):
            bridge.edit(document, "main", base, fields, "PPT 직접 저장")
        with store.database(readonly=True) as db:
            self.assertEqual(store.find_branch(db, document, "main")["head_id"], base)
            self.assertEqual(store.find_document(db, document)["current_id"], base)
            rows = db.execute("SELECT id, sha256 FROM versions WHERE document_id = ?", (document,))
            self.assertEqual([tuple(row) for row in rows], [(base, hashlib.sha256(source).hexdigest())])
            self.assertEqual(store.read_version_content(db, base), source)
        self.assertEqual(store.storage_stats()["objects"], 1)
        self.assertEqual(original.read_bytes(), source)


if __name__ == "__main__":
    unittest.main()
