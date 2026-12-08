"""Create, split, merge and rewind branches, and restore approved revisions."""

from gitdoc.application.ports.history import BranchRepository, BranchTransaction
from gitdoc.application.use_cases.history import compare_branches
from gitdoc.application.use_cases.revisions import append
from gitdoc.domain.branches import split_history, validate_name
from gitdoc.domain.revisions import VersionNumber, reason_for, require, validate_title
from gitdoc.domain.versioning import next_label


def create_branch(repo: BranchRepository, document_id, name, start_id):
    validate_name(name)
    if repo.branch(document_id, name):
        raise ValueError("이미 사용 중인 브랜치 이름입니다.")
    start = repo.version(document_id, start_id)
    if start is None or start["status"] != "approved":
        raise ValueError("확정된 시작 버전을 선택하세요.")
    repo.insert_branch(document_id, name, start_id)


def merge_revision(transaction: BranchTransaction, document_id, target_name, source_name,
                   target_head, source_head, reason, resolution=None):
    reason = reason_for(reason, "병합")
    with transaction(write=True) as repo:
        target = require(repo.branch(document_id, target_name), "대상 브랜치")
        source = require(repo.branch(document_id, source_name), "가져올 브랜치")
        if target["head_id"] != target_head or source["head_id"] != source_head:
            raise ValueError("브랜치가 변경되었습니다. 최신 버전을 다시 대조하세요.")
        _, state = compare_branches(repo, target, source)
        if state == "merged":
            raise ValueError("이 버전은 이미 대상 브랜치 이력에 포함되어 있습니다.")
        if state == "conflict":
            if not resolution:
                raise ValueError("양쪽 변경을 반영한 병합 파일을 올려주세요.")
            if resolution[1] != repo.version(document_id, target_head)["extension"]:
                raise ValueError("대상 브랜치와 같은 파일 형식을 사용하세요.")
            upload = resolution
        else:
            upload = repo.upload(document_id, source_head if state == "source" else target_head)
        return append(repo, target, upload, reason, merge_parent_id=source_head)


def restore_revision(transaction: BranchTransaction, document_id, name, version_id, base, reason):
    reason = reason_for(reason, "복원")
    with transaction(write=True) as repo:
        active = require(repo.branch(document_id, name), "브랜치")
        source = require(repo.version(document_id, version_id), "복원할 버전")
        if source["status"] != "approved" or version_id == active["head_id"] or active["head_id"] != base:
            raise ValueError("지금은 이 버전을 복원할 수 없습니다. 현재 확정본을 확인하세요.")
        return append(repo, active, repo.upload(document_id, version_id), reason, restored_from=version_id)


def reset_branch(transaction: BranchTransaction, document_id, name, version_id, expected_head):
    """Move the active branch back and retain its previous history in a recovery branch."""
    with transaction(write=True) as repo:
        active = require(repo.branch(document_id, name), "브랜치")
        if active["head_id"] != expected_head:
            raise ValueError("브랜치 확정본이 변경되었습니다. 새로 고침한 뒤 다시 시도하세요.")
        chain = repo.first_parents(expected_head)
        if version_id not in chain[1:]:
            raise ValueError("현재 브랜치의 이전 확정 버전을 선택하세요.")
        prefix = f"recovery-{expected_head}"
        backup = prefix
        number = 2
        while repo.branch(document_id, backup):
            backup = f"{prefix}-{number}"
            number += 1
        create_branch(repo, document_id, backup, expected_head)
        recovery = repo.branch(document_id, backup)
        repo.reassign_unapproved(active, recovery, version_id)
        repo.move_head(active, version_id)
        return {"head_id": version_id, "recovery_branch": backup,
                "removed_commits": chain.index(version_id)}


def split_branch(transaction: BranchTransaction, document_id, name, branch_id, expected_head, title, *,
                 confirmed=False):
    """Copy the branch history and archive the original branch reference atomically."""
    if confirmed is not True:
        raise ValueError("원본 문서에서 브랜치가 제거되는 데 동의해야 합니다.")
    title = title.strip()
    validate_title(title)
    if name.lower() == "main":
        raise ValueError("기본 브랜치 main은 분리할 수 없습니다.")

    with transaction(write=True) as repo:
        branch = repo.branch(document_id, name)
        if branch is None and (split := repo.detached_branch(document_id, name)):
            raise ValueError(f"이미 분리된 브랜치입니다. 새 문서 ID: {split['document_id']}")
        branch = require(branch, "브랜치")
        if branch_id != branch["id"] or expected_head != branch["head_id"]:
            raise ValueError("브랜치가 변경되었습니다. 새로 고침한 뒤 다시 시도하세요.")
        if not repo.branch(document_id, "main"):
            raise ValueError("원본의 기본 브랜치를 확인할 수 없어 분리할 수 없습니다.")
        history, snapshot_id = branch_split_history(repo, branch)
        new_document = repo.create(title)
        main = repo.branch(new_document, "main")
        copies = {}
        label = None
        for number, row in enumerate(history, 1):
            initial = row["id"] == snapshot_id
            scale = "initial" if initial else row["change_scale"]
            basis = "initial" if initial else row["change_basis"]
            label = next_label(label, scale)
            copies[row["id"]] = repo.copy_version(
                row["id"], main, VersionNumber(number, label, scale, basis),
                "브랜치 분리 시작 버전" if initial else row["reason"],
                base_id=None if initial else copies[row["base_id"]],
                merge_parent_id=None if initial else copies.get(row["merge_parent_id"]),
                restored_from=None if initial else copies.get(row["restored_from"]),
            )
        head = copies[expected_head]
        repo.move_head(main, head)
        repo.archive_branch(branch, new_document)
        return {"document_id": new_document, "head_id": head, "version_count": len(copies),
                "origin": dict(repo.split_origin(new_document))}


def branch_split_history(repo: BranchRepository, branch):
    return split_history(branch, repo.split_versions(branch["document_id"]),
                         has_dependent_branch=repo.has_dependent_branch(branch))
