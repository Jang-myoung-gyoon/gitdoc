"""Read stored histories, originals and records for version comparisons."""

from gitdoc.application.ports.history import HistoryRepository, VersionReader
from gitdoc.domain.branches import merge_bases, merge_status
from gitdoc.domain.comparison import text_diff
from gitdoc.domain.revisions import require


def read_content(reader: VersionReader, document_id, version_id):
    return reader.content(document_id, version_id)


def read_history(reader: VersionReader, branch, limit=-1, offset=0):
    return reader.history(branch, limit, offset)


def read_first_parents(repo: HistoryRepository, head):
    return repo.first_parents(head)


def read_version(repo: HistoryRepository, document_id, version_id, *, content=False):
    return repo.version(document_id, version_id, content=content)


def read_comparison_version(repo: HistoryRepository, document_id, version_id, *, content=False):
    return repo.comparison_version(document_id, version_id, content=content)


def compare_versions(repo: HistoryRepository, document_id, base, target, *, content=False):
    before = require(read_comparison_version(repo, document_id, base, content=content), "기준 버전")
    after = require(read_comparison_version(repo, document_id, target, content=content), "비교 버전")
    return before, after


def comparison_history(repo: HistoryRepository, active, original, updated):
    rows = {item["id"]: item for item in read_history(repo, active)}
    for item in (original, updated):
        rows[item["id"]] = item
    return sorted(rows.values(), key=lambda row: -row["number"])


def compare_branches(repo: HistoryRepository, target, source):
    document_id = target["document_id"]
    left = repo.version(document_id, target["head_id"])
    right = repo.version(document_id, source["head_id"])
    left_ids = repo.ancestors(left["id"])
    right_ids = repo.ancestors(right["id"])
    bases = merge_bases(left_ids, right_ids, repo.version_links(document_id))
    common = repo.version(document_id, max(bases))
    state = merge_status(left, right, common, left_ids, right_ids, unique_base=len(bases) == 1)
    return common, state


def compare_text(original, updated, limit=600, max_chars=120000):
    return text_diff(original, updated, limit, max_chars)


def view_branch(repo: HistoryRepository, document_id, name=None, version=None):
    # A version-ID link addresses immutable history even after its branch is split.
    if version and version["split_document_id"] is not None and (
            name is None or name.lower() == version["branch_name"].lower()):
        name = "main"
    active = repo.branch(document_id, name or (version["branch_name"] if version else "main"))
    if active is None and name and version and (split := repo.detached_branch(document_id, name)):
        if version["id"] == split["source_head_id"]:
            return repo.branch(document_id, "main")
    return active
