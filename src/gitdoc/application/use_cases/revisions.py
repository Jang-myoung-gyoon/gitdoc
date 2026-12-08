"""Register, save, version and review documents through repository and editing ports."""

from gitdoc.application.ports.revisions import (
    Clock, DocumentEditor, PrepareUpload, RevisionRepository, Transaction,
)
from gitdoc.domain.revisions import (
    STALE_PROPOSAL, reason_for, require, review_note, review_status, validate_proposal,
    validate_size, validate_title, validate_tracked_commit, version_number,
)


def register(repo: RevisionRepository, title, upload):
    document_id, _ = register_initial(repo, title, upload)
    return document_id


def register_initial(repo: RevisionRepository, title, upload):
    validate_title(title)
    document_id = repo.create(title)
    version_id = append(repo, repo.branch(document_id, "main"), upload, "최초 등록")
    return document_id, version_id


def commit_tracked(transaction: Transaction, document_id, name, base, tracked_sha256, upload, reason):
    reason = reason_for(reason)
    with transaction(write=True) as repo:
        branch = repo.branch(document_id, name)
        validate_tracked_commit(branch, base, tracked_sha256, upload)
        version_id = append(repo, branch, upload, reason)
        return version_id, branch["name"], repo.version(document_id, version_id)["version_label"]


def append(repo: RevisionRepository, branch, upload, reason, status="approved",
           restored_from=None, merge_parent_id=None, *, page_edit=None):
    document_id = branch["document_id"]
    last = repo.last_version(document_id)
    parent = repo.parent_summary(document_id, branch["head_id"])
    number = version_number(last, parent, upload)
    validate_size(upload)
    version_id = repo.insert_version(branch, upload, number, reason, status,
                                     restored_from=restored_from, merge_parent_id=merge_parent_id,
                                     page_edit=page_edit)
    if status == "approved":
        repo.move_head(branch, version_id)
    return version_id


def propose(transaction: Transaction, document_id, name, base, upload, reason, *,
            page_edit=None, use_workspace_policy=False):
    reason = reason_for(reason)
    with transaction(write=True) as repo:
        active = require(repo.branch(document_id, name), "브랜치")
        if active["head_id"] != base:
            raise ValueError(STALE_PROPOSAL)
        current = require(repo.version(document_id, base), "버전")
        validate_proposal(current, upload)
        status = "approved" if use_workspace_policy and not repo.review_enabled() else "pending"
        return append(repo, active, upload, reason, status, page_edit=page_edit)


def save_edit(transaction: Transaction, editor: DocumentEditor, prepare_upload: PrepareUpload,
              document_id, name, base, fields, reason, expected_mode=None, *, source=None,
              use_workspace_policy=False, worksheet_pilot=False):
    reason = reason_for(reason.strip() or "문서 편집")
    # Read the base in a short transaction; rendering runs without holding a database lock.
    with transaction() as repo:
        active = require(repo.branch(document_id, name), "브랜치")
        if active["head_id"] != base:
            raise ValueError("확정본이 변경되었습니다. 새 확정본에서 다시 편집하세요.")
        item = require(repo.version(document_id, base, content=True), "버전")
    extension = item["extension"]
    if expected_mode is not None and editor.mode(extension) != expected_mode:
        raise ValueError("편집 작업이 이 문서 형식과 맞지 않습니다.")
    if source is not None and (extension != "pdf" or fields.get("operation") != "insert" or source[1] != "pdf"):
        raise ValueError("페이지 삽입 작업에서 PDF 파일을 선택하세요.")
    updated, page_edit = editor.edit(extension, item["content"], fields, source[-1] if source else None,
                                     worksheet_pilot=worksheet_pilot)
    return propose(transaction, document_id, name, base, prepare_upload(item["filename"], updated), reason,
                   page_edit=page_edit, use_workspace_policy=use_workspace_policy)


def review(transaction: Transaction, clock: Clock, document_id, version_id, action, base, note=""):
    note = review_note(action, note)
    with transaction(write=True) as repo:
        draft = require(repo.version(document_id, version_id), "버전")
        active = require(repo.branch(document_id, draft["branch_name"]), "브랜치")
        status = review_status(draft, active["head_id"], action, base)
        repo.record_review(version_id, status, note, clock())
        if status == "approved":
            repo.move_head(active, version_id)
