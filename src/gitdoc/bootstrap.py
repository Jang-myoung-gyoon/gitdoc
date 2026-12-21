"""Composition root: bind document workflows to SQLite storage and the document engines.

The CLI (docvers.py), local web (app.py), MCP server (mcp_server.py), desktop bridge
(desktop/bridge.py) and blank-document creation call these functions instead of
constructing adapters themselves.
"""

import atexit
import threading
from datetime import datetime, timezone

from gitdoc.adapters.storage.sqlite_repository import SQLiteRevisions, revision_transaction
from gitdoc.adapters.storage.version_reader import PreferredVersionReader
from gitdoc.application.use_cases import branches, history, revisions
from gitdoc.application.use_cases.history import compare_text
from gitdoc.application.use_cases.layout import SavedPageLayouts
from gitdoc.domain.layout import LayoutFallback, fallback, uses_hangul_layout

_LAYOUT_LOCK = threading.Lock()
_SAVED_LAYOUTS = {}


@atexit.register
def close_saved_hangul_layouts():
    if (layouts := _SAVED_LAYOUTS.get("layouts")) is not None:
        layouts.close()


def saved_hangul_layouts():
    """The process-wide saved-version layout cache bound to the current native worker, if any."""
    from gitdoc.adapters.documents.hangul_layout import content_sha256, native_layout_engine

    engine = native_layout_engine()
    worker = None if engine is None else str(engine.worker)
    current = _SAVED_LAYOUTS.get("layouts")
    if current is None or _SAVED_LAYOUTS.get("worker") != worker:
        if current is not None:
            current.close()
        current = SavedPageLayouts(engine, content_sha256)
        _SAVED_LAYOUTS.update(layouts=current, worker=worker)
    return current


def render_saved_hangul_page(record, number, dimensions=None):
    """Lay out one page of a saved HWP/HWPX version through the shared engine.

    With `dimensions`, the page is used only if it matches the already published page list.
    """
    if not uses_hangul_layout(record["extension"]):
        return fallback(LayoutFallback.NOT_HANGUL)

    def load():
        data = read_original(record["document_id"], record["id"])
        if data is None:
            raise ValueError("버전을 찾을 수 없습니다.")
        return data

    with _LAYOUT_LOCK:
        layouts = saved_hangul_layouts()
        if dimensions is None:
            return layouts.render_page(record["extension"], record["sha256"], load, number)
        return layouts.render_matching_page(record["extension"], record["sha256"], load, number, dimensions)


def saved_hangul_preview_pdf(extension, digest, load_content):
    from gitdoc.adapters.documents.preview import (
        PreviewError, native_hangul_pdf_path, publish_native_hangul_pdf,
    )
    from gitdoc.domain.layout import NATIVE_ENGINE, LayoutOutcome

    with _LAYOUT_LOCK:
        layouts = saved_hangul_layouts()
        if layouts.engine is None:
            return None, fallback(LayoutFallback.ENGINE_UNAVAILABLE)
        policy = layouts.engine.policy()
        path = native_hangul_pdf_path(extension, digest, policy)
        if path.is_file():
            return path, LayoutOutcome(NATIVE_ENGINE)
        layout = layouts.export_pdf(extension, digest, load_content, policy=policy)
        if layout.pdf is None:
            return None, layout
        try:
            publish_native_hangul_pdf(path, layout.pdf)
        except (OSError, PreviewError) as error:
            return None, fallback(LayoutFallback.ENGINE_FAILED, str(error))
        return path, LayoutOutcome(NATIVE_ENGINE)


def comparison_layout(records):
    """Aligned comparisons keep the exported page pairs; report that choice for Hangul versions."""
    if any(uses_hangul_layout(record["extension"]) for record in records):
        return fallback(LayoutFallback.COMPARISON)
    return None


def read_original(document_id, version_id):
    return history.read_content(PreferredVersionReader(), document_id, version_id)


def read_full_history(db, branch):
    return history.read_history(PreferredVersionReader(db), branch)


def read_first_parents(db, head):
    return history.read_first_parents(SQLiteRevisions(db), head)


def resolve_view_branch(db, document_id, name=None, version=None):
    return history.view_branch(SQLiteRevisions(db), document_id, name, version)


def utc_timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def document_editor():
    # The format engines import heavy optional libraries; load them only when an edit is saved.
    from gitdoc.adapters.documents.editor import EditingAdapter

    return EditingAdapter()


def prepare_upload(filename, data):
    from uploads import prepare_upload as prepare

    return prepare(filename, data)


def register_document(title, upload):
    with revision_transaction(write=True) as repo:
        return revisions.register_initial(repo, title, upload)


def commit_tracked(document_id, name, base, tracked_sha256, upload, reason):
    return revisions.commit_tracked(revision_transaction, document_id, name, base, tracked_sha256, upload, reason)


def save_proposal(document_id, name, base, upload, reason, *, page_edit=None, use_workspace_policy=False):
    return revisions.propose(revision_transaction, document_id, name, base, upload, reason,
                             page_edit=page_edit, use_workspace_policy=use_workspace_policy)


def save_document_edit(document_id, name, base, fields, reason, expected_mode=None, *,
                       source=None, use_workspace_policy=False, worksheet_pilot=False):
    return revisions.save_edit(revision_transaction, document_editor(), prepare_upload,
                               document_id, name, base, fields, reason, expected_mode,
                               source=source, use_workspace_policy=use_workspace_policy,
                               worksheet_pilot=worksheet_pilot)


def review_revision(document_id, version_id, action, base, note=""):
    return revisions.review(revision_transaction, utc_timestamp, document_id, version_id, action, base, note)


def merge_revision(document_id, target_name, source_name, target_head, source_head, reason, resolution=None):
    return branches.merge_revision(revision_transaction, document_id, target_name, source_name,
                                   target_head, source_head, reason, resolution)


def restore_revision(document_id, name, version_id, base, reason):
    return branches.restore_revision(revision_transaction, document_id, name, version_id, base, reason)


def reset_branch(document_id, name, version_id, expected_head):
    return branches.reset_branch(revision_transaction, document_id, name, version_id, expected_head)


def split_branch(document_id, name, branch_id, expected_head, title, *, confirmed=False):
    return branches.split_branch(revision_transaction, document_id, name, branch_id, expected_head, title,
                                 confirmed=confirmed)


def split_history(db, branch):
    return branches.branch_split_history(SQLiteRevisions(db), branch)


def create_branch(document_id, name, start_id):
    with revision_transaction(write=True) as repo:
        branches.create_branch(repo, document_id, name, start_id)
        return repo.branch(document_id, name)


def read_comparison_version(db, document_id, version_id, *, content=False):
    return history.read_comparison_version(SQLiteRevisions(db), document_id, version_id, content=content)


def read_version(db, document_id, version_id, *, content=False):
    return history.read_version(SQLiteRevisions(db), document_id, version_id, content=content)


def compare_versions(db, document_id, base, target, *, content=False):
    return history.compare_versions(SQLiteRevisions(db), document_id, base, target, content=content)


def document_reads(db):
    from gitdoc.adapters.documents.document_structure import extract_structure
    from gitdoc.adapters.documents.structure_source import MAX_IMAGE, MAX_SOURCE
    from gitdoc.application.use_cases.document_read import DocumentReads

    return DocumentReads(SQLiteRevisions(db), extract_structure, MAX_SOURCE, MAX_IMAGE)


def compare_branch_heads(db, target, source):
    return history.compare_branches(SQLiteRevisions(db), target, source)


def read_history_page(db, branch, limit, offset):
    return history.read_history(SQLiteRevisions(db), branch, limit, offset)


def comparison_history(db, active, original, updated):
    return history.comparison_history(SQLiteRevisions(db), active, original, updated)
