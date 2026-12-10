"""Optional Rust reader with a Python SQLite fallback.

The Rust adapter (``engines/version-reader``, rusqlite) is opt-in with ``GITDOC_VERSION_READER=rust``.

Only original bytes and unpaged history may use a separate, read-only Rust connection.
Reads participating in a write or paginated history use the caller's SQLite transaction.
"""

import json
import os
import subprocess
from contextlib import nullcontext

from . import sqlite_repository as store
from .version_objects import CorruptVersion

MISSING, CORRUPT = 3, 4
TIMEOUT = 60
# Adapter that served the most recent request; used by tests and measurements as evidence.
last_adapter = "python"


def selected():
    return os.environ.get("GITDOC_VERSION_READER", "python").strip().lower()


def binary():
    return store.version_tool_binary()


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


class PreferredVersionReader:
    """Use Rust when enabled and keep the Python session as the reference for history."""

    def __init__(self, db=None):
        self.db = db

    def sqlite_connection(self):
        return store.database(readonly=True) if self.db is None else nullcontext(self.db)

    def content(self, document_id, version_id):
        global last_adapter
        if (done := rust("content", document_id, version_id)) is not None:
            last_adapter = "rust"
            if done.returncode == MISSING:
                return None
            if done.returncode == CORRUPT:
                raise CorruptVersion(done.stderr.decode("utf-8", "replace"))
            return done.stdout
        last_adapter = "python"
        with self.sqlite_connection() as db:
            return store.SQLiteRevisions(db).content(document_id, version_id)

    def history(self, branch, limit=-1, offset=0):
        global last_adapter
        if limit == -1 and offset == 0:
            head = branch["head_id"]
            done = rust("history", branch["id"], "null" if head is None else head)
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
        with self.sqlite_connection() as db:
            return [dict(row) for row in store.SQLiteRevisions(db).history(branch, limit, offset)]


def content(document_id, version_id):
    return PreferredVersionReader().content(document_id, version_id)


def history(db, branch):
    return PreferredVersionReader(db).history(branch)
