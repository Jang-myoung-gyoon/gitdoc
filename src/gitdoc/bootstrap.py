"""Composition root: bind revision use cases to SQLite storage and the document engines.

The CLI (docvers.py), local web (app.py), MCP server (mcp_server.py), desktop bridge
(desktop/bridge.py) and blank-document creation call these functions instead of
constructing adapters themselves.
"""

from datetime import datetime, timezone

from gitdoc.adapters.storage.sqlite_repository import revision_transaction
from gitdoc.application.use_cases import revisions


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
