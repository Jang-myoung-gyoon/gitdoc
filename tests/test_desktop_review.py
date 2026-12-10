"""The workspace policy and review behavior through the revision port."""

import unittest
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from gitdoc import bootstrap
from qa.engine_contracts.memory_revisions import MemoryRevisions
from qa.engine_contracts.sqlite_cases import upload


class DesktopReviewTests(unittest.TestCase):
    def test_workspace_policy_keeps_existing_drafts_reviewable(self):
        repository = MemoryRevisions()
        self.enterContext(patch.object(bootstrap, "revision_transaction", repository.transaction))

        def change(base, text, *, desktop=True):
            return bootstrap.save_proposal(doc, "main", base, upload(f"value\n{text}\n"), "edit",
                                           use_workspace_policy=desktop)

        doc, original = bootstrap.register_document("Test", upload("value\noriginal\n"))
        self.assertFalse(repository.review_enabled())
        automatic = change(original, "first edit")
        repository.policy = True
        pending = change(automatic, "second edit")
        repository.policy = False
        mcp = change(automatic, "MCP draft", desktop=False)
        self.assertEqual(repository.documents[doc]["current_id"], automatic)
        self.assertEqual([repository.version(doc, v)["status"] for v in (automatic, pending, mcp)],
                         ["approved", "pending", "pending"])
        bootstrap.review_revision(doc, pending, "approve", automatic)
        self.assertEqual(repository.documents[doc]["current_id"], pending)
