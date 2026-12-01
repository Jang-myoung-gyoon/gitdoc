import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import store
from desktop.bridge import review, submit
from uploads import prepare_upload
from workflow import save_proposal


class DesktopReviewTests(unittest.TestCase):
    def test_workspace_policy_keeps_existing_drafts_reviewable(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "DATABASE", Path(folder) / "test.db"):
            store.initialize()
            def upload(text):
                return prepare_upload("example.csv", f"value\n{text}\n".encode())

            def submit_edit(base, text):
                path = Path(folder) / "example.csv"
                path.write_bytes(f"value\n{text}\n".encode())
                return submit(doc, "main", base, str(path), "edit")["id"]

            with store.database(write=True) as db:
                doc = store.create_document(db, "Test", upload("original"))
                original = store.find_document(db, doc)["current_id"]
                self.assertFalse(store.desktop_review_enabled(db))
            automatic = submit_edit(original, "first edit")
            store.set_desktop_review(True)
            pending = submit_edit(automatic, "second edit")
            store.set_desktop_review(False)
            mcp = save_proposal(doc, "main", automatic, upload("MCP draft"), "edit")
            with store.database(readonly=True) as db:
                self.assertEqual(store.find_document(db, doc)["current_id"], automatic)
                self.assertEqual([store.find_version(db, doc, v)["status"] for v in (automatic, pending, mcp)],
                                 ["approved", "pending", "pending"])
            review(doc, pending, "approve", automatic)
            with store.database(readonly=True) as db:
                self.assertEqual(store.find_document(db, doc)["current_id"], pending)
