"""In-process repository fixture for document editing and read-back regressions."""

import sys
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import store
from gitdoc import bootstrap
from gitdoc.application.use_cases import history, revisions
from qa.engine_contracts.memory_revisions import MemoryBranches


class DocumentRevisions(MemoryBranches):
    def execute(self, statement, bindings):
        # The legacy page comparison still asks storage about ancestry directly.
        if statement != store.ANCESTORS + "SELECT 1 FROM ancestors WHERE id = ?":
            raise AssertionError(f"Unexpected document fixture query: {statement}")
        head, ancestor = bindings
        return SimpleNamespace(fetchone=lambda: (1,) if ancestor in self.ancestors(head) else None)


@contextmanager
def document_repository(*, desktop_only=False):
    import desktop_link
    import page_alignment
    from desktop import bridge

    modules = [store, desktop_link, bridge, page_alignment, bootstrap]
    if not desktop_only:
        import app
        import mcp_server
        from gitdoc.entrypoints.cli import commands

        modules.extend((app, commands, mcp_server))

    repo = DocumentRevisions()

    def database(write=False, readonly=False):
        return repo.transaction(write=write)

    def set_desktop_review(enabled):
        if type(enabled) is not bool:
            raise ValueError("검토 설정 값을 확인하세요.")
        repo.policy = enabled
        return enabled

    def find_version(db, document, version, fields=store.VERSION_FIELDS):
        return db.version(document, version, content="content" in {field.strip() for field in fields.split(",")})

    def find_branch(db, document, name):
        branch = db.branch(document, name)
        if branch and branch["head_id"] is not None:
            branch["version_label"] = db.versions[branch["head_id"]]["version_label"]
        return branch

    def search_documents(db, query, limit=-1, offset=0):
        rows = []
        for version in reversed(db.versions.values()):
            document = db.documents[version["document_id"]]
            if document["current_id"] != version["id"]:
                continue
            if query.lower() in document["title"].lower() or query.lower() in version["filename"].lower():
                rows.append(dict(document, **{field: version[field] for field in
                                             ("filename", "number", "version_label", "extension", "created_at")},
                                 pending=sum(row["document_id"] == document["id"] and row["status"] == "pending"
                                             for row in db.versions.values())))
        return rows[offset:] if limit < 0 else rows[offset:offset + limit]

    def branch_list(db, document):
        rows = []
        for (identifier, name) in sorted(db.branches, key=lambda key: (key[1] != "main", key[1])):
            if identifier != document:
                continue
            branch = find_branch(db, identifier, name)
            if branch["head_id"] is not None:
                rows.append(dict(branch, number=db.versions[branch["head_id"]]["number"],
                                 pending=sum(row["branch_id"] == branch["id"] and row["status"] == "pending"
                                             for row in db.versions.values())))
        return rows

    adapters = {
        "database": database,
        "initialize": lambda: None,
        "view_branch": history.view_branch,
        "find_document": lambda db, doc: db.documents.get(doc),
        "find_version": find_version,
        "find_branch": find_branch,
        "branch_list": branch_list,
        "search_documents": search_documents,
        "find_documents": search_documents,
        "desktop_review_enabled": lambda db: db.review_enabled(),
        "set_desktop_review": set_desktop_review,
        "split_origin": lambda db, doc: db.splits.get(doc),
        "detached_branch_document": lambda db, doc, name: db.detached_branch(doc, name),
        "create_document": revisions.register,
        "revision_transaction": repo.transaction,
        "SQLiteRevisions": lambda db: db,
        "read_version_content": lambda db, version: db.objects[db.versions[version]["sha256"]],
        "read_original": repo.content,
        "read_full_history": lambda db, branch: db.history(branch),
    }
    with ExitStack() as stack:
        for module in modules:
            for name, replacement in adapters.items():
                if hasattr(module, name):
                    stack.enter_context(patch.object(module, name, replacement))
        # The bridge's dispatch table holds its own reference to the imported function.
        stack.enter_context(patch.dict(bridge.OPERATIONS, desktop_review=set_desktop_review))
        yield repo


def desktop_bridge_command(*, direct_render=False):
    """Start the normal desktop JSON loop with a new in-process repository."""
    setup = ""
    if direct_render:
        setup = (
            "from gitdoc.adapters.documents import external_tools\n"
            "external_tools.converter_args = lambda args, macos_socket=None: args\n"
        )
    script = (
        "from desktop import bridge\n"
        "from qa.engine_contracts.document_repository import document_repository\n"
        + setup + "with document_repository(): bridge.main()"
    )
    return [sys.executable, "-B", "-c", script]
