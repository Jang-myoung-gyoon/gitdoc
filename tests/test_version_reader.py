"""Rust version reader adapter parity with the Python reader at the process boundary.

The Rust reader process and the SQLite session are test doubles. The adapter must map each
reader response to the same result the Python reader returns, and fall back to Python for
any response it cannot trust. Real rusqlite reads, corrupt rows and lock behaviour are
checked in ``qa/engine_contracts/compatibility/test_version_reader.py``.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import version_reader

BRANCH = {"id": 7, "head_id": 11}
CONTENT = {(1, 10): b"header\noriginal\n", (1, 11): b"header\nupdated\n"}
CORRUPT = {(1, 12): "version 12 object payload is truncated"}
COLUMNS = ["id", "number", "status", "message"]
HISTORY = {(7, 11): [[11, 2, "approved", "Revision"], [10, 1, "approved", "Original"]]}


class PythonRevisions:
    """Reference reader standing in for the caller's SQLite session."""

    calls = []

    def __init__(self, db):
        self.db = db

    def content(self, document_id, version_id):
        self.calls.append(("content", document_id, version_id))
        if (document_id, version_id) in CORRUPT:
            raise version_reader.CorruptVersion(CORRUPT[document_id, version_id])
        return CONTENT.get((document_id, version_id))

    def history(self, branch, limit, offset):
        self.calls.append(("history", branch["id"], limit, offset))
        rows = [dict(zip(COLUMNS, row)) for row in HISTORY.get((branch["id"], branch["head_id"]), [])]
        return rows[offset:] if limit == -1 else rows[offset:offset + limit]


class RustReaderDouble:
    """Answer with the exit codes and payloads of the reader contract."""

    def __init__(self, override=None):
        self.override = override
        self.argv = []

    def __call__(self, argv, *, capture_output, timeout, check):
        assert capture_output and not check and timeout == version_reader.TIMEOUT
        self.argv.append(argv)
        if self.override is not None:
            if isinstance(self.override, BaseException):
                raise self.override
            return subprocess.CompletedProcess(argv, *self.override)
        _, op, _, *ids = argv
        key = tuple(None if value == "null" else int(value) for value in ids)
        if op == "content":
            if key in CORRUPT:
                return subprocess.CompletedProcess(argv, version_reader.CORRUPT, b"", CORRUPT[key].encode())
            if key not in CONTENT:
                return subprocess.CompletedProcess(argv, version_reader.MISSING, b"", b"")
            return subprocess.CompletedProcess(argv, 0, CONTENT[key], b"")
        assert op == "history"
        table = {"columns": COLUMNS, "rows": HISTORY.get(key, [])}
        return subprocess.CompletedProcess(argv, 0, json.dumps(table).encode(), b"")


class RustParityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gitdoc-reader-double-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        # The reader is never executed; the adapter only requires an existing file.
        self.binary = self.folder / "gitdoc-version-reader"
        self.binary.write_bytes(b"")
        self.database = self.folder / "synthetic.sqlite3"
        PythonRevisions.calls = []
        self.enterContext(patch.object(version_reader.store, "SQLiteRevisions", PythonRevisions))
        self.enterContext(patch.object(version_reader.store, "DATABASE", self.database))
        self.enterContext(patch.object(version_reader, "binary", return_value=self.binary))
        self.enterContext(patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust"}))
        self.session = object()

    def read(self, adapter, call):
        reader = version_reader.PreferredVersionReader(self.session)
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": adapter}):
            try:
                result = "ok", call(reader)
            except version_reader.CorruptVersion as error:
                result = "corrupt", str(error)
        return result, version_reader.last_adapter

    def test_content_results_match_the_python_reader(self):
        cases = [(1, 10), (1, 11), (1, 12), (1, 999), (2, 10)]
        double = RustReaderDouble()
        with patch.object(version_reader.subprocess, "run", double):
            for document, version in cases:
                with self.subTest(document=document, version=version):
                    rust = self.read("rust", lambda reader: reader.content(document, version))
                    python = self.read("python", lambda reader: reader.content(document, version))
                    self.assertEqual(rust[1], "rust")
                    self.assertEqual(python[1], "python")
                    self.assertEqual(rust[0], python[0])
        self.assertEqual(double.argv, [[str(self.binary), "content", str(self.database), str(document), str(version)]
                                       for document, version in cases])
        self.assertEqual([call[0] for call in PythonRevisions.calls], ["content"] * len(cases))

    def test_history_rows_match_and_paged_requests_stay_in_python(self):
        double = RustReaderDouble()
        with patch.object(version_reader.subprocess, "run", double):
            for branch in (BRANCH, {"id": 7, "head_id": None}):
                with self.subTest(head=branch["head_id"]):
                    rust = self.read("rust", lambda reader: reader.history(branch))
                    python = self.read("python", lambda reader: reader.history(branch))
                    self.assertEqual((rust[1], python[1]), ("rust", "python"))
                    self.assertEqual(rust[0], python[0])
            self.assertEqual(double.argv[0], [str(self.binary), "history", str(self.database), "7", "11"])
            self.assertEqual(double.argv[1][-1], "null")
            paged = self.read("rust", lambda reader: reader.history(BRANCH, 1, 1))
        self.assertEqual(paged, (("ok", [dict(zip(COLUMNS, HISTORY[7, 11][1]))]), "python"))
        self.assertEqual(len(double.argv), 2)

    def test_untrusted_reader_responses_fall_back_to_python(self):
        expected = ("ok", CONTENT[1, 10]), "python"
        for label, override in (
            ("locked database", (2, b"", b"database is locked")),
            ("signal", (-9, b"partial", b"")),
            ("timeout", subprocess.TimeoutExpired(["reader"], version_reader.TIMEOUT)),
            ("launch failure", OSError("exec format error")),
        ):
            with self.subTest(case=label), patch.object(version_reader.subprocess, "run",
                                                        RustReaderDouble(override)) as double:
                self.assertEqual(self.read("rust", lambda reader: reader.content(1, 10)), expected)
                self.assertEqual(len(double.argv), 1)

        history = [dict(zip(COLUMNS, row)) for row in HISTORY[7, 11]]
        for label, stdout in (
            ("malformed json", b"{"),
            ("missing rows", json.dumps({"columns": COLUMNS}).encode()),
            ("row width", json.dumps({"columns": COLUMNS, "rows": [[11, 2]]}).encode()),
        ):
            with self.subTest(case=label), patch.object(version_reader.subprocess, "run",
                                                        RustReaderDouble((0, stdout, b""))):
                self.assertEqual(self.read("rust", lambda reader: reader.history(BRANCH)),
                                 (("ok", history), "python"))

    def test_reader_is_not_started_when_the_request_must_use_python(self):
        double = RustReaderDouble()
        with patch.object(version_reader.subprocess, "run", double):
            self.assertEqual(self.read("python", lambda reader: reader.content(1, 10))[1], "python")
            self.assertEqual(self.read("rust", lambda reader: reader.content(1, "10"))[1], "python")
            self.assertEqual(self.read("rust", lambda reader: reader.content(True, 10))[1], "python")
            self.binary.unlink()
            self.assertEqual(self.read("rust", lambda reader: reader.content(1, 10))[1], "python")
        self.assertEqual(double.argv, [])


if __name__ == "__main__":
    unittest.main()
