"""Inject editor and storage failures into the composed write path on a disposable database."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from delimited import TABLE_NAME
from gitdoc import bootstrap
from gitdoc.adapters.storage import sqlite_repository, version_objects
from uploads import prepare_upload

ORIGINAL = b"name,score\r\nalpha,1\r\n"
EDITED = b"name,score\r\nalpha,2\r\n"
PASTE = {"operation": "paste_cells", "sheet": TABLE_NAME, "cell": "B2", "clipboard": "2"}


class FailingEditor:
    def mode(self, extension):
        return "cell"

    def edit(self, extension, content, fields, source, *, worksheet_pilot):
        raise RuntimeError("injected editor failure")


class WriteFailureAtomicityTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        database = Path(directory) / "atomicity.sqlite3"
        self.enterContext(patch.object(sqlite_repository, "DATABASE", database))
        self.enterContext(patch.dict(os.environ, {"DOCVERS_DB": str(database), "GITDOC_SNAPSHOT_CODEC": "python"}))
        sqlite_repository.initialize()
        self.document, self.base = bootstrap.register_document("Synthetic", prepare_upload("synthetic.csv", ORIGINAL))

    def state(self):
        with sqlite_repository.database() as db:
            versions = [tuple(row) for row in db.execute(
                "SELECT id, number, version_label, status, base_id, sha256 FROM versions ORDER BY id")]
            objects = db.execute("SELECT count(*) FROM version_objects").fetchone()[0]
            heads = [tuple(row) for row in db.execute("SELECT name, head_id FROM branches ORDER BY id")]
            current = db.execute("SELECT current_id FROM documents WHERE id = ?", (self.document,)).fetchone()[0]
        return versions, objects, heads, current

    def test_write_failure_atomicity(self):
        before = self.state()
        self.assertEqual((len(before[0]), before[1], before[2], before[3]), (1, 1, [("main", self.base)], self.base))

        with patch.object(bootstrap, "document_editor", return_value=FailingEditor()):
            with self.assertRaisesRegex(RuntimeError, "injected editor failure"):
                bootstrap.save_document_edit(self.document, "main", self.base, PASTE, "edit", "cell",
                                             use_workspace_policy=True)
        self.assertEqual(self.state(), before)

        with patch.object(version_objects, "put", side_effect=OSError("injected storage failure")):
            with self.assertRaisesRegex(OSError, "injected storage failure"):
                bootstrap.save_document_edit(self.document, "main", self.base, PASTE, "edit", "cell",
                                             use_workspace_policy=True)
        self.assertEqual(self.state(), before)

        with patch.object(sqlite_repository.SQLiteRevisions, "move_head", side_effect=OSError("injected head failure")):
            with self.assertRaisesRegex(OSError, "injected head failure"):
                bootstrap.save_proposal(self.document, "main", self.base, prepare_upload("synthetic.csv", EDITED),
                                        "edit", use_workspace_policy=True)
        self.assertEqual(self.state(), before)

        draft = bootstrap.save_proposal(self.document, "main", self.base, prepare_upload("synthetic.csv", EDITED),
                                        "proposal")
        with patch.object(bootstrap, "utc_timestamp", side_effect=OSError("injected clock failure")):
            with self.assertRaisesRegex(OSError, "injected clock failure"):
                bootstrap.review_revision(self.document, draft, "approve", self.base)
        pending = self.state()
        self.assertEqual(pending[0][-1][3], "pending")
        self.assertEqual((pending[2], pending[3]), (before[2], before[3]))

        bootstrap.review_revision(self.document, draft, "approve", self.base)
        versions, objects, heads, current = self.state()
        self.assertEqual([row[:5] for row in versions], [
            (self.base, 1, "v1.0.0", "approved", None), (draft, 2, "v1.0.1", "approved", self.base),
        ])
        self.assertEqual((objects, heads, current), (2, [("main", draft)], draft))
        with sqlite_repository.database() as db:
            self.assertEqual(sqlite_repository.read_version_content(db, self.base), ORIGINAL)
            self.assertEqual(sqlite_repository.read_version_content(db, draft), EDITED)


if __name__ == "__main__":
    unittest.main()
