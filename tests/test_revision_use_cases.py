"""Isolated business rules exercised through their ports."""

import hashlib
import unittest
from contextlib import contextmanager
from unittest.mock import Mock

from revision_domain import MissingEntity
from revision_use_cases import commit_tracked, propose, register, review, save_edit


def upload(data, extension="docx"):
    return (f"test.{extension}", extension, len(data), hashlib.sha256(data).hexdigest(), "", data.decode(), data)


ORIGINAL = upload(b"old")
UPDATE = upload(b"new")
REVIEWED_AT = "2026-01-02 03:04:05"


class Revisions:
    def __init__(self):
        self.active = {"id": 1, "document_id": 1, "head_id": 1, "name": "main"}
        self.versions = {
            1: {
                "extension": "docx", "sha256": ORIGINAL[3], "filename": "test.docx", "content": b"old",
                "extracted": "old", "number": 1, "version_label": "v1.0.0", "status": "approved",
            },
        }
        self.policy = True
        self.events = []

    @contextmanager
    def transaction(self, *, write=False):
        self.events.append(("begin", write))
        try:
            yield self
        finally:
            self.events.append(("exit", write))

    def state(self):
        return self.active.copy(), {key: row.copy() for key, row in self.versions.items()}

    def create(self, title):
        self.events.append(("create", title))
        self.versions.clear()
        self.active["head_id"] = None
        return 1

    def branch(self, document_id, name):
        return self.active if (document_id, name) == (1, self.active["name"]) else None

    def version(self, document_id, version_id, *, content=False):
        self.events.append(("read", content))
        return self.versions.get(version_id) if document_id == 1 else None

    def review_enabled(self):
        self.events.append(("policy",))
        return self.policy

    def last_version(self, document_id):
        return self.versions[max(self.versions)] if self.versions else None

    def parent_summary(self, document_id, version_id):
        return self.versions.get(version_id)

    def insert_version(self, branch, upload, number, reason, status, *, restored_from, merge_parent_id, page_edit):
        filename, extension, _, digest, _, extracted, content = upload
        self.versions[number.number] = {
            "filename": filename, "extension": extension, "sha256": digest, "content": content,
            "extracted": extracted, "number": number.number, "version_label": number.label,
            "scale": number.scale, "reason": reason, "status": status, "base_id": branch["head_id"],
            "branch_name": branch["name"], "page_edit": page_edit,
        }
        return number.number

    def record_review(self, version_id, status, note, reviewed_at):
        self.versions[version_id].update(status=status, review_note=note, reviewed_at=reviewed_at)

    def move_head(self, branch, version_id):
        branch["head_id"] = version_id


class RevisionUseCaseTests(unittest.TestCase):
    def setUp(self):
        self.repo = Revisions()
        self.editor = Mock()
        self.editor.mode.return_value = "word"
        self.editor.edit.return_value = (b"new", None)
        self.clock = Mock(return_value=REVIEWED_AT)

    def propose(self, payload=UPDATE, *, base=1, reason="revision", use_workspace_policy=False):
        return propose(self.repo.transaction, 1, "main", base, payload, reason,
                       use_workspace_policy=use_workspace_policy)

    def save(self, *, base=1, mode="word", source=None):
        return save_edit(self.repo.transaction, self.editor, lambda _, data: upload(data), 1,
                         "main", base, {"operation": "replace"}, "", mode, source=source,
                         use_workspace_policy=True)

    def decide(self, action, *, base=1, note="", version=2):
        return review(self.repo.transaction, self.clock, 1, version, action, base, note)

    def assert_version(self, version, expected):
        self.assertEqual({key: self.repo.versions[version][key] for key in expected}, expected)

    def test_registration_validates_title_and_assigns_initial_label(self):
        before = self.repo.state()
        for title in ("", "x" * 121):
            with self.subTest(length=len(title)), self.assertRaisesRegex(ValueError, "문서 제목"):
                register(self.repo, title, ORIGINAL)
        self.assertEqual(self.repo.state(), before)
        self.assertEqual(self.repo.events, [])

        self.assertEqual(register(self.repo, "Synthetic", ORIGINAL), 1)
        self.assertEqual(self.repo.events, [("create", "Synthetic")])
        self.assertEqual(self.repo.active["head_id"], 1)
        self.assert_version(1, dict(number=1, version_label="v1.0.0", scale="initial",
                                    reason="최초 등록", status="approved"))

    def test_proposal_preserves_policy_and_numbering(self):
        for use_policy, enabled, expected, head in [
            (False, False, "pending", 1), (True, True, "pending", 1), (True, False, "approved", 2),
        ]:
            with self.subTest(use_policy=use_policy, enabled=enabled):
                self.repo = Revisions()
                self.repo.policy = enabled
                self.assertEqual(self.propose(reason=" change ", use_workspace_policy=use_policy), 2)
                self.assertEqual(self.repo.active["head_id"], head)
                self.assert_version(2, dict(number=2, version_label="v1.0.1", scale="patch",
                                            reason="change", status=expected, base_id=1))
                self.assertEqual(("policy",) in self.repo.events, use_policy)

    def test_save_identical_bytes_preserves_version_count_and_head(self):
        self.repo.policy = False
        self.editor.edit.return_value = (bytes(bytearray(b"old")), None)
        before = self.repo.state()
        with self.subTest("duplicate response"), self.assertRaisesRegex(ValueError, "같은 파일"):
            self.save()
        self.assertEqual(self.repo.state(), before)

        page_edit = (1, 1, None, None)
        self.editor.edit.return_value = (b"new", page_edit)
        self.assertEqual(self.save(), 2)
        self.assertEqual(self.repo.active["head_id"], 2)
        self.assert_version(2, dict(content=b"new", reason="문서 편집", page_edit=page_edit, status="approved"))

    def test_tracked_commit_rejects_unchanged_bytes(self):
        self.repo.active["name"] = "work"
        before = self.repo.state()
        original_copy = upload(bytes(bytearray(b"old")))
        with self.assertRaisesRegex(ValueError, "커밋할 변경이 없습니다"):
            commit_tracked(self.repo.transaction, 1, "work", 1, ORIGINAL[3], original_copy, "Duplicate")
        self.assertEqual(self.repo.state(), before)

    def test_stale_proposal_preserves_new_head(self):
        self.repo.policy = False
        self.propose(use_workspace_policy=True)
        before = self.repo.state()
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            self.propose(upload(b"third"))
        self.assertEqual(self.repo.state(), before)

    def test_proposal_rejects_invalid_input_before_writing(self):
        cases = [
            (MissingEntity, "브랜치", "missing", UPDATE, "revision"),
            (ValueError, "같은 확장자", "main", upload(b"new", "pdf"), "revision"),
            (ValueError, "파일 크기", "main", (*UPDATE[:-1], b"bad size"), "revision"),
            (ValueError, "사유", "main", UPDATE, " "),
        ]
        before = self.repo.state()
        for error, message, branch, payload, reason in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(error, message):
                    propose(self.repo.transaction, 1, branch, 1, payload, reason)
                self.assertEqual(self.repo.state(), before)

    def test_save_rejects_invalid_editor_input_before_editing(self):
        before = self.repo.state()
        with self.assertRaisesRegex(ValueError, "문서 형식"):
            self.save(mode="cell")
        with self.assertRaisesRegex(ValueError, "PDF 파일"):
            self.save(source=upload(b"source", "pdf"))
        self.editor.edit.assert_not_called()
        self.assertEqual(self.repo.state(), before)

    def test_review_approval_records_the_clock_and_moves_head(self):
        self.propose()
        self.decide("approve", note="  note  ")
        self.assertEqual(self.repo.active["head_id"], 2)
        self.assert_version(2, dict(status="approved", review_note="note", reviewed_at=REVIEWED_AT))
        self.clock.assert_called_once_with()

    def test_stale_draft_can_only_be_rejected_and_cannot_be_reviewed_twice(self):
        self.propose()
        self.repo.policy = False
        self.propose(upload(b"third"), use_workspace_policy=True)
        before = self.repo.state()
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            self.decide("approve")
        self.assertEqual(self.repo.state(), before)
        self.clock.assert_not_called()

        self.decide("reject", note="  Stale proposal  ")
        self.assertEqual(self.repo.active["head_id"], 3)
        self.assert_version(2, dict(status="rejected", review_note="Stale proposal", reviewed_at=REVIEWED_AT,
                                    base_id=1, content=b"new"))
        rejected = self.repo.state()
        with self.assertRaisesRegex(ValueError, "이미 검토"):
            self.decide("reject")
        self.assertEqual(self.repo.state(), rejected)
        self.clock.assert_called_once_with()

    def test_review_rejects_invalid_requests_without_mutation(self):
        self.propose()
        before = self.repo.state()
        for error, message, options in (
            (ValueError, "승인 또는 반려", {"action": "other"}),
            (ValueError, "500자", {"action": "approve", "note": "x" * 501}),
            (ValueError, "확정본이 변경", {"action": "approve", "base": 42}),
            (MissingEntity, "버전", {"action": "approve", "version": 99}),
        ):
            with self.subTest(options=options), self.assertRaisesRegex(error, message):
                self.decide(**options)
            self.assertEqual(self.repo.state(), before)
        self.clock.assert_not_called()

    def test_editor_and_clock_failures_leave_state_unchanged(self):
        before = self.repo.state()
        self.editor.edit.side_effect = RuntimeError("editor failure")
        with self.assertRaisesRegex(RuntimeError, "editor failure"):
            self.save()
        self.assertEqual(self.repo.state(), before)

        self.propose()
        pending = self.repo.state()
        self.clock.side_effect = OSError("clock failure")
        with self.assertRaisesRegex(OSError, "clock failure"):
            self.decide("approve")
        self.assertEqual(self.repo.state(), pending)

    def test_render_runs_outside_transaction_and_head_is_rechecked(self):
        def edit(*args, **kwargs):
            self.assertEqual(self.repo.events[-1], ("exit", False))
            self.propose(upload(b"third"), use_workspace_policy=True)
            winning_state.append(self.repo.state())
            return b"new", None

        winning_state = []
        self.repo.policy = False
        self.editor.edit.side_effect = edit
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            self.save()
        self.editor.edit.assert_called_once_with("docx", b"old", {"operation": "replace"}, None, worksheet_pilot=False)
        self.assertEqual(self.repo.state(), winning_state[0])
        self.assertEqual(self.repo.active["head_id"], 2)


if __name__ == "__main__":
    unittest.main()
