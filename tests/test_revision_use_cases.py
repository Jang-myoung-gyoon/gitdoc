"""Isolated business rules exercised through their ports."""

import unittest
from contextlib import contextmanager

from revision_domain import MissingEntity
from revision_use_cases import propose, register, review, save_edit


ORIGINAL = ("test.docx", "docx", 3, "old", "", "old", b"old")
UPDATE = ("test.docx", "docx", 3, "new", "", "new", b"new")


class Revisions:
    def __init__(self):
        self.active = {"id": 1, "document_id": 1, "head_id": 1}
        self.current = {"extension": "docx", "sha256": "old", "filename": "test.docx", "content": b"old",
                        "extracted": "old"}
        self.last = {"number": 1, "version_label": "v1.0.0"}
        self.draft = {"status": "pending", "base_id": 1, "branch_name": "main"}
        self.policy = True
        self.events = []

    @contextmanager
    def transaction(self, *, write=False):
        self.events.append(("begin", write))
        try:
            yield self
        finally:
            self.events.append(("exit", write))

    def create(self, title):
        self.events.append(("create", title))
        self.last = None
        self.active["head_id"] = None
        return 1

    def branch(self, document_id, name):
        return self.active if (document_id, name) == (1, "main") else None

    def version(self, document_id, version_id, *, content=False):
        self.events.append(("read", content))
        return {1: self.current, 2: self.draft}.get(version_id) if document_id == 1 else None

    def review_enabled(self):
        self.events.append(("policy",))
        return self.policy

    def last_version(self, document_id):
        return self.last

    def parent_summary(self, document_id, version_id):
        return self.current if version_id == 1 else None

    def insert_version(self, branch, upload, number, reason, status, *, restored_from, merge_parent_id, page_edit):
        self.events.append(("insert", number.number, number.label, number.scale, reason, status, page_edit))
        return number.number

    def record_review(self, version_id, status, note, reviewed_at):
        self.events.append(("review", version_id, status, note, reviewed_at))

    def move_head(self, branch, version_id):
        self.events.append(("head", version_id))
        self.active["head_id"] = version_id


class RevisionUseCaseTests(unittest.TestCase):
    def setUp(self):
        self.repo = Revisions()

    def test_registration_validates_title_and_assigns_initial_label(self):
        with self.assertRaisesRegex(ValueError, "문서 제목"):
            register(self.repo, "", ORIGINAL)
        self.assertEqual(self.repo.events, [])
        self.assertEqual(register(self.repo, "Synthetic", ORIGINAL), 1)
        self.assertEqual(self.repo.events, [
            ("create", "Synthetic"), ("insert", 1, "v1.0.0", "initial", "최초 등록", "approved", None), ("head", 1),
        ])

    def test_proposal_preserves_policy_and_numbering(self):
        for use_policy, enabled, expected, head in [
            (False, False, "pending", 1), (True, True, "pending", 1), (True, False, "approved", 2),
        ]:
            with self.subTest(use_policy=use_policy, enabled=enabled):
                repo = Revisions()
                repo.policy = enabled
                self.assertEqual(propose(repo.transaction, 1, "main", 1, UPDATE, " change ",
                                         use_workspace_policy=use_policy), 2)
                self.assertEqual(repo.active["head_id"], head)
                self.assertIn(("insert", 2, "v1.0.1", "patch", "change", expected, None), repo.events)
                self.assertEqual(("policy",) in repo.events, use_policy)

    def test_rejects_missing_stale_identical_and_inconsistent_uploads_before_writing(self):
        cases = [
            (MissingEntity, "브랜치", "missing", 1, UPDATE),
            (ValueError, "확정본이 변경", "main", 2, UPDATE),
            (ValueError, "같은 파일", "main", 1, ORIGINAL),
            (ValueError, "같은 확장자", "main", 1, ("test.pdf", "pdf", *UPDATE[2:])),
            (ValueError, "파일 크기", "main", 1, (*UPDATE[:-1], b"bad size")),
        ]
        for error, message, branch, base, upload in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(error, message):
                    propose(self.repo.transaction, 1, branch, base, upload, "revision")
        self.assertFalse(any(event[0] in {"insert", "head"} for event in self.repo.events))

    def test_review_uses_clock_and_allows_rejecting_a_stale_draft(self):
        clock = lambda: "2026-01-02 03:04:05"
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            review(self.repo.transaction, clock, 1, 2, "approve", 42)
        self.assertEqual(self.repo.events, [("begin", True), ("read", False), ("exit", True)])
        self.repo.events.clear()
        review(self.repo.transaction, clock, 1, 2, "reject", 42, "  note  ")
        self.assertEqual(self.repo.events, [
            ("begin", True), ("read", False), ("review", 2, "rejected", "note", clock()), ("exit", True),
        ])
        self.repo.events.clear()
        review(self.repo.transaction, clock, 1, 2, "approve", 1)
        self.assertEqual(self.repo.events, [
            ("begin", True), ("read", False), ("review", 2, "approved", "", clock()),
            ("head", 2), ("exit", True),
        ])

    def test_render_runs_outside_transaction_and_head_is_rechecked(self):
        repo = self.repo

        class Editor:
            def mode(self, extension):
                return "word"

            def edit(self, extension, content, fields, source, *, worksheet_pilot):
                self_test.assertEqual(repo.events[-1], ("exit", False))
                self_test.assertEqual((extension, content, fields, source, worksheet_pilot),
                                      ("docx", b"old", {"operation": "replace"}, None, False))
                repo.active["head_id"] = 2  # another writer won while editing
                return b"new", None

        self_test = self
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            save_edit(repo.transaction, Editor(), lambda name, data: UPDATE, 1, "main", 1,
                      {"operation": "replace"}, "", "word")
        self.assertEqual(repo.events, [("begin", False), ("read", True), ("exit", False),
                                       ("begin", True), ("exit", True)])


if __name__ == "__main__":
    unittest.main()
