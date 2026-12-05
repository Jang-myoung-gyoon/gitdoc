"""Read-only version boundary shared by the desktop bridge and the web app.

Contract, identical for both adapters:

* ``content(document_id, version_id) -> bytes | None``: the stored file bytes, or ``None`` when the
  version does not belong to the document. Integrity failures raise
  ``version_objects.CorruptVersion`` with the same message as ``store.read_version_content``.
* ``history(db, branch) -> list[dict]``: ``store.branch_history(db, branch)`` rows as dicts, same
  columns and order.

The Rust adapter (``desktop/version_reader``, rusqlite) is opt-in with ``GITDOC_VERSION_READER=rust``.
It only opens the SQLite file read-only; schema, blob, compression and deduplication rules stay in
``store.py``/``version_objects.py``. Any other outcome (no binary, process or SQLite error, lock
timeout, stale branch head, unexpected column type, malformed output) re-runs the same request
through the Python reader, so the Python path stays the reference and the bypass.

Writes and reads that must share a write transaction (restore, merge, review, append) stay in
``store.py``/``workflow.py`` until concurrent save, transaction and rollback compatibility is verified.
"""

import json
import os
import subprocess
from pathlib import Path

import store
from version_objects import CorruptVersion

BINARY = "gitdoc-version-reader"
MISSING, CORRUPT = 3, 4
TIMEOUT = 60
# Adapter that served the most recent request; used by tests and measurements as evidence.
last_adapter = "python"


def selected():
    return os.environ.get("GITDOC_VERSION_READER", "python").strip().lower()


def binary():
    configured = os.environ.get("GITDOC_VERSION_READER_BIN")
    if configured:
        return Path(configured)
    packaged = store.packaged_tool(BINARY)
    if packaged:
        return packaged
    return store.ROOT / "desktop/version_reader/target/release" / (BINARY + (".exe" if os.name == "nt" else ""))


def rust(*args):
    """Run the Rust reader; ``None`` means the request must use the Python reader."""
    if selected() != "rust":
        return None
    if any(type(value) is not int for value in args[1:] if value != "null"):
        return None
    path = binary()
    if not path.is_file():
        return None
    try:
        done = subprocess.run([str(path), args[0], str(store.DATABASE), *map(str, args[1:])],
                              capture_output=True, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done if done.returncode in (0, MISSING, CORRUPT) else None


def content(document_id, version_id):
    global last_adapter
    if (done := rust("content", document_id, version_id)) is not None:
        last_adapter = "rust"
        if done.returncode == MISSING:
            return None
        if done.returncode == CORRUPT:
            raise CorruptVersion(done.stderr.decode("utf-8", "replace"))
        return done.stdout
    last_adapter = "python"
    with store.database(readonly=True) as db:
        row = store.find_version(db, document_id, version_id, "content")
    return None if row is None else row["content"]


def history(db, branch):
    global last_adapter
    done = rust("history", branch["id"], "null" if branch["head_id"] is None else branch["head_id"])
    if done is not None and done.returncode == 0:
        try:
            table = json.loads(done.stdout)
            columns, rows = table["columns"], table["rows"]
            if all(len(row) == len(columns) for row in rows):
                last_adapter = "rust"
                return [dict(zip(columns, row)) for row in rows]
        except (ValueError, KeyError, TypeError):
            pass
    last_adapter = "python"
    return [dict(row) for row in store.branch_history(db, branch)]
