"""Python/Rust read contract on isolated synthetic SQLite repositories.

The Rust cases run when the reader is built (``cargo build --release --manifest-path
engines/version-reader/Cargo.toml``) or ``GITDOC_VERSION_READER_BIN`` points to it; otherwise they
are reported as skipped, never as passed.
"""

import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import store
import version_objects as objects
import version_reader
from app import app
from qa.engine_contracts.benchmark_version_storage import docx_bytes, make_legacy
from uploads import prepare_upload
from workflow import restore_revision, review_revision, save_proposal
from qa.engine_contracts.sqlite_cases import upload as contract_upload

BUILT = version_reader.binary()


def table(seed, rows=2000):
    return b"id\tvalue\n" + b"".join(f"{index}\tseed {seed} row {index % 7}\n".encode() for index in range(rows))


class ReaderCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gitdoc-reader-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db_path = self.folder / "synthetic.sqlite"
        self.enterContext(patch.object(store, "DATABASE", self.db_path))
        self.enterContext(patch.dict(os.environ, {"GITDOC_VERSION_READER": "python", "DOCVERS_DB": str(self.db_path)}))
        store.initialize()

    def document(self, payloads, extension="tsv", title="Synthetic"):
        ids = []
        with store.database(write=True) as db:
            for index, payload in enumerate(payloads):
                upload = prepare_upload(f"synthetic.{extension}", payload)
                if not index:
                    doc = store.create_document(db, title, upload)
                    ids.append(store.find_document(db, doc)["current_id"])
                else:
                    ids.append(store.append_version(db, store.find_branch(db, doc, "main"), upload, "Revision"))
        return doc, ids

    def raw(self, sql, params=()):
        # Bypass constraints so the readers see damaged rows the store itself would never write.
        db = sqlite3.connect(self.db_path, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys = OFF")
            db.execute("PRAGMA ignore_check_constraints = ON")
            db.execute(sql, params)
        finally:
            db.close()

    def python(self, doc, version):
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": "python"}):
            try:
                return "ok", version_reader.content(doc, version)
            except objects.CorruptVersion as error:
                return "corrupt", str(error)
            finally:
                self.assertEqual(version_reader.last_adapter, "python")

    def rust(self, doc, version):
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust", "GITDOC_VERSION_READER_BIN": str(BUILT)}):
            try:
                return "ok", version_reader.content(doc, version)
            except objects.CorruptVersion as error:
                return "corrupt", str(error)
            finally:
                self.assertEqual(version_reader.last_adapter, "rust")

    def object_of(self, version):
        with store.database(readonly=True) as db:
            return db.execute("SELECT content_object FROM versions WHERE id = ?", (version,)).fetchone()[0]


class PythonContractTests(ReaderCase):
    def test_python_reader_matches_store_and_reports_missing(self):
        doc, ids = self.document([table(1), table(2)])
        other, _ = self.document([table(3)], title="Other")
        with store.database(readonly=True) as db:
            expected = [store.find_version(db, doc, version, "content")["content"] for version in ids]
        self.assertEqual([self.python(doc, version) for version in ids], [("ok", data) for data in expected])
        self.assertEqual(self.python(other, ids[0]), ("ok", None))
        self.assertEqual(self.python(doc, 999_999), ("ok", None))

    def test_unusable_rust_reader_falls_back_to_python(self):
        doc, ids = self.document([table(4)])
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust",
                                     "GITDOC_VERSION_READER_BIN": str(self.folder / "absent")}):
            self.assertEqual(version_reader.content(doc, ids[0]), table(4))
            self.assertEqual(version_reader.last_adapter, "python")
            with store.database(readonly=True) as db:
                rows = version_reader.history(db, store.find_branch(db, doc, "main"))
            self.assertEqual([row["id"] for row in rows], ids)
            self.assertEqual(version_reader.last_adapter, "python")
        if os.name != "nt":
            failing = self.folder / "failing-reader"
            failing.write_text("#!/bin/sh\necho 'database is locked' >&2\nexit 2\n")
            failing.chmod(0o700)
            with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust", "GITDOC_VERSION_READER_BIN": str(failing)}):
                self.assertEqual(version_reader.content(doc, ids[0]), table(4))
                self.assertEqual(version_reader.last_adapter, "python")

    def test_web_download_and_detail_keep_python_results(self):
        doc, ids = self.document([table(5), table(6)])
        with app.test_client() as client:
            response = client.get(f"/documents/{doc}/versions/{ids[0]}/file")
            self.assertEqual((response.status_code, response.data), (200, table(5)))
            response.close()
            self.assertEqual(client.get(f"/documents/{doc}/versions/999999/file").status_code, 404)
            self.assertEqual(client.get(f"/documents/{doc}").status_code, 200)


@unittest.skipUnless(BUILT.is_file() or os.environ.get("GITDOC_VERSION_READER_BIN"),
                     f"Rust reader not built at {BUILT}; parity unverified")
class RustParityTests(ReaderCase):
    def test_experimental_rust_snapshots_reopen_in_both_readers(self):
        tool = BUILT
        document, (base,) = self.document([b"header\noriginal\n"], "csv")
        data = b"header\n" + b"test,example\n" * 512
        expected = subprocess.check_output([str(tool), "pack-snapshot"], input=data, timeout=30)
        with patch.dict(os.environ, {"GITDOC_SNAPSHOT_CODEC": "rust"}):
            with patch.object(store, "rust_snapshot", wraps=store.rust_snapshot) as codec:
                draft = save_proposal(document, "main", base, contract_upload(data), "change")
                codec.assert_called_once_with(data)
        review_revision(document, draft, "approve", base)
        with patch.object(store, "rust_snapshot") as codec, patch.dict(os.environ, {"GITDOC_SNAPSHOT_CODEC": "rust"}):
            with self.assertRaisesRegex(ValueError, "같은 파일"):
                save_proposal(document, "main", draft, contract_upload(data), "duplicate")
            codec.assert_not_called()
        with store.database() as db:
            self.assertEqual(store.find_document(db, document)["current_id"], draft)
            self.assertEqual(store.find_branch(db, document, "main")["head_id"], draft)
            self.assertEqual(store.read_version_content(db, draft), data)
            row = db.execute("SELECT codec, payload FROM version_objects WHERE sha256 = ?",
                             (contract_upload(data)[3],)).fetchone()
            self.assertEqual(tuple(row), ("zlib", expected))
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust"}):
            self.assertEqual(version_reader.content(document, draft), data)
            self.assertEqual(version_reader.last_adapter, "rust")

    def build(self):
        pixels = random.Random(7).randbytes(256 * 256 * 3)
        doc, ids = self.document([docx_bytes(index, pixels) for index in range(5)], "docx")
        with store.database(write=True) as db:
            store.new_branch(db, doc, "proposal", ids[1])
            proposal = store.find_branch(db, doc, "proposal")
            pending = store.append_version(db, proposal, prepare_upload("synthetic.docx", docx_bytes(9, pixels)),
                                           "Pending", status="pending")
            rejected = store.append_version(db, proposal, prepare_upload("synthetic.docx", docx_bytes(10, pixels)),
                                            "Rejected", status="pending")
        review_revision(doc, rejected, "reject", ids[1], "Synthetic rejection")
        restored = restore_revision(doc, "main", ids[0], ids[-1], "Restore shared blob")
        return doc, ids, pending, rejected, restored

    def test_bytes_history_and_missing_items_match(self):
        doc, ids, pending, rejected, restored = self.build()
        large, large_ids = self.document([table(7, 120_000), table(8, 120_000)], title="Large")
        self.assertEqual(self.object_of(restored), self.object_of(ids[0]))
        with store.database(readonly=True) as db:
            codecs = {row[0] for row in db.execute("SELECT codec FROM version_objects")}
        self.assertIn("delta", codecs)
        self.assertIn("zlib", codecs)
        cases = [(doc, version) for version in (*ids, pending, rejected, restored)]
        cases += [(large, version) for version in large_ids]
        cases += [(large, ids[0]), (doc, 999_999)]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(self.rust(*case), self.python(*case))
        with store.database(readonly=True) as db:
            for name in ("main", "proposal"):
                branch = store.find_branch(db, doc, name)
                expected = [dict(row) for row in store.branch_history(db, branch)]
                with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust", "GITDOC_VERSION_READER_BIN": str(BUILT)}):
                    actual = version_reader.history(db, branch)
                    self.assertEqual(version_reader.last_adapter, "rust")
                self.assertEqual(actual, expected)
                self.assertEqual([list(row) for row in actual], [list(row) for row in expected])

    def test_corruption_messages_match(self):
        pixels = random.Random(11).randbytes(256 * 256 * 3)
        cases = {}
        for name in ("truncated", "garbage", "missing", "reference", "legacy", "unsupported", "payload", "length"):
            doc, ids = self.document([table(name)], title=name)
            cases[name] = (doc, ids[0], self.object_of(ids[0]))
        delta_doc, delta_ids = self.document([docx_bytes(0, pixels), docx_bytes(1, pixels)], "docx", "Delta")
        delta = self.object_of(delta_ids[1])
        self.raw("UPDATE version_objects SET payload = substr(payload, 1, length(payload) - 4) WHERE sha256 = ?",
                 (cases["truncated"][2],))
        self.raw("UPDATE version_objects SET codec = 'zlib', payload = X'0102030405' WHERE sha256 = ?",
                 (cases["garbage"][2],))
        self.raw("UPDATE versions SET content_object = ?, sha256 = ? WHERE id = ?", ("0" * 64, "0" * 64, cases["missing"][1]))
        self.raw("UPDATE versions SET content_object = ? WHERE id = ?", (cases["legacy"][2], cases["reference"][1]))
        self.raw("UPDATE versions SET content_object = NULL, legacy_content = X'00' WHERE id = ?", (cases["legacy"][1],))
        self.raw("UPDATE version_objects SET depth = 1 WHERE sha256 = ?", (cases["unsupported"][2],))
        self.raw("UPDATE version_objects SET payload = 'text' WHERE sha256 = ?", (cases["payload"][2],))
        self.raw("UPDATE version_objects SET payload = ? WHERE sha256 = ?",
                 (zlib.compress(objects.OP.pack(0, 4) + objects.OP.pack(0, 0)), delta))
        cases["length"] = (delta_doc, delta_ids[1], delta)
        for name, (doc, version, _) in cases.items():
            with self.subTest(case=name):
                python = self.python(doc, version)
                self.assertEqual(python[0], "corrupt")
                self.assertEqual(self.rust(doc, version), python)

    def test_legacy_inline_schema_reads_without_migration(self):
        doc, ids = self.document([table(12), table(13)])
        make_legacy({ids[0]: table(12), ids[1]: table(13)})
        for version in ids:
            self.assertEqual(self.rust(doc, version), self.python(doc, version))
        with store.database(readonly=True) as db:
            self.assertNotIn("content_object", {row["name"] for row in db.execute("PRAGMA table_info(versions)")})

    def test_rust_reads_committed_snapshot_while_python_writer_holds_lock(self):
        doc, ids = self.document([table(14)])
        with store.database(write=True) as db:
            branch = store.find_branch(db, doc, "main")
            added = store.append_version(db, branch, prepare_upload("synthetic.tsv", table(15)), "Uncommitted")
            self.assertEqual(self.rust(doc, ids[0]), ("ok", table(14)))
            self.assertEqual(self.rust(doc, added), ("ok", None))
            with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust", "GITDOC_VERSION_READER_BIN": str(BUILT)}):
                done = version_reader.rust("history", branch["id"], ids[0])
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual([row[0] for row in json.loads(done.stdout)["rows"]], ids)
        self.assertEqual(self.rust(doc, added), ("ok", table(15)))
        with patch.dict(os.environ, {"GITDOC_VERSION_READER": "rust", "GITDOC_VERSION_READER_BIN": str(BUILT)}):
            # The committed head moved, so the stale request is handed back to the Python reader.
            self.assertIsNone(version_reader.rust("history", branch["id"], ids[0]))

    @unittest.skipIf(os.name == "nt", "POSIX shell shim records reader invocations")
    def test_desktop_bridge_uses_rust_for_list_and_save(self):
        doc, ids = self.document([table(16), table(17)])
        log = self.folder / "reader.log"
        shim = self.folder / "reader-shim"
        shim.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\nexec "{BUILT}" "$@"\n')
        shim.chmod(0o700)
        target = self.folder / "saved.tsv"
        commands = [dict(op="detail", params=dict(doc=doc, branch="main")),
                    dict(op="save", params=dict(doc=doc, version=ids[0], path=str(target), format="tsv"))]
        env = dict(os.environ, GITDOC_VERSION_READER="rust", GITDOC_VERSION_READER_BIN=str(shim))
        output = subprocess.run([sys.executable, "-m", "desktop.bridge"], env=env, check=True, timeout=60,
                                input="".join(json.dumps(command) + "\n" for command in commands),
                                capture_output=True, text=True)
        responses = [json.loads(line) for line in output.stdout.splitlines()]
        self.assertTrue(all("result" in response for response in responses), output.stdout)
        self.assertEqual([row["id"] for row in responses[0]["result"]["versions"]], ids[::-1])
        self.assertEqual(target.read_bytes(), table(16))
        self.assertEqual(log.read_text().split(), ["history", "content"])


if __name__ == "__main__":
    unittest.main()
