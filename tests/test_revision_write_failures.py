"""Inject editor and storage failures into the composed write path with a revision transaction double."""

import unittest
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from delimited import TABLE_NAME
from gitdoc import bootstrap
from qa.engine_contracts.memory_revisions import MemoryRevisions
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
        self.repository = MemoryRevisions()
        self.enterContext(patch.object(bootstrap, "revision_transaction", self.repository.transaction))
        self.document, self.base = bootstrap.register_document("Synthetic", prepare_upload("synthetic.csv", ORIGINAL))

    def state(self):
        fields = ("id", "number", "version_label", "status", "base_id", "sha256")
        versions = [tuple(row[key] for key in fields) for row in self.repository.versions.values()]
        heads = [(row["name"], row["head_id"]) for row in self.repository.branches.values()]
        return versions, len(self.repository.objects), heads, self.repository.documents[self.document]["current_id"]

    def test_write_failure_atomicity(self):
        before = self.state()
        self.assertEqual((len(before[0]), before[1], before[2], before[3]), (1, 1, [("main", self.base)], self.base))

        with patch.object(bootstrap, "document_editor", return_value=FailingEditor()):
            with self.assertRaisesRegex(RuntimeError, "injected editor failure"):
                bootstrap.save_document_edit(self.document, "main", self.base, PASTE, "edit", "cell",
                                             use_workspace_policy=True)
        self.assertEqual(self.state(), before)

        with patch.object(self.repository, "insert_version", side_effect=OSError("injected storage failure")):
            with self.assertRaisesRegex(OSError, "injected storage failure"):
                bootstrap.save_document_edit(self.document, "main", self.base, PASTE, "edit", "cell",
                                             use_workspace_policy=True)
        self.assertEqual(self.state(), before)

        with patch.object(self.repository, "move_head", side_effect=OSError("injected head failure")):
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
        self.assertEqual(self.repository.version(self.document, self.base, content=True)["content"], ORIGINAL)
        self.assertEqual(self.repository.version(self.document, draft, content=True)["content"], EDITED)



if __name__ == "__main__":
    unittest.main()
