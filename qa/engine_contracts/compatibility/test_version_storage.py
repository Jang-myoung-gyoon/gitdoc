import asyncio
import hashlib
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

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import store
import version_objects as objects
from app import app
from qa.engine_contracts.benchmark_version_storage import docx_bytes, make_legacy
from delimited import TABLE_NAME, table_rows
from uploads import prepare_upload
from workflow import restore_revision, split_branch


class VersionStorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gitdoc-storage-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db_path = self.folder / "synthetic.sqlite"
        self.enterContext(patch.object(store, "DATABASE", self.db_path))
        self.env = dict(os.environ, DOCVERS_DB=str(self.db_path))
        store.initialize()

    def history(self, data, extension="tsv"):
        originals = {}
        with store.database(write=True) as db:
            for index, payload in enumerate(data):
                upload = prepare_upload(f"synthetic.{extension}", payload)
                if not index:
                    doc = store.create_document(db, "Synthetic", upload)
                    identifier = store.find_document(db, doc)["current_id"]
                else:
                    identifier = store.append_version(db, store.find_branch(db, doc, "main"), upload, "Test revision")
                originals[identifier] = payload
        return doc, originals

    def assert_history(self, doc, originals):
        with store.database(readonly=True) as db:
            for identifier, original in originals.items():
                row = store.find_version(db, doc, identifier, "content, sha256")
                self.assertEqual(tuple(row), (original, hashlib.sha256(original).hexdigest()))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(list(db.execute("PRAGMA foreign_key_check")), [])

    def cli(self, *args, check=True):
        return subprocess.run([sys.executable, "docvers.py", "optimize-storage", *args],
                              env=self.env, check=check, capture_output=True, text=True, timeout=20)

    def test_depth_fallback_dedup_restore_and_branch_split(self):
        pixels = random.Random(5).randbytes(256 * 256 * 3)
        doc, originals = self.history([docx_bytes(index, pixels) for index in range(10)], "docx")
        first_delta, last = min(originals) + 1, max(originals)
        with store.database(write=True) as db:
            codecs = list(map(tuple, db.execute("""SELECT codec, depth FROM versions v
                   JOIN version_objects o ON v.content_object = o.sha256 ORDER BY v.id""")))
            self.assertIn(codecs[0], [("raw", 0), ("zlib", 0)])
            self.assertIn(codecs[7], [("raw", 0), ("zlib", 0)])
            self.assertEqual(codecs[1:7], [("delta", i) for i in range(1, 7)])
            self.assertEqual(codecs[8:], [("delta", 1), ("delta", 2)])
            store.new_branch(db, doc, "proposal", last)
            branch = store.find_branch(db, doc, "proposal")
            change = docx_bytes(10, pixels)
            head = store.append_version(db, store.find_branch(db, doc, "proposal"),
                                        prepare_upload("synthetic.docx", change), "Branch revision")
        restored = restore_revision(doc, "main", first_delta, last, "Restore a delta")
        result = split_branch(doc, "proposal", branch["id"], head, "Independent", confirmed=True)
        self.assertEqual(store.storage_stats()["objects"], 11)
        self.assert_history(doc, originals | {restored: originals[first_delta], head: change})
        self.assert_history(result["document_id"], {result["head_id"] - 1: originals[last], result["head_id"]: change})

    def test_legacy_status_read_then_interrupted_migration_and_retry(self):
        doc, originals = self.history([f"id\ttext\n{i}\trow\n".encode() for i in range(12)])
        make_legacy(originals)
        status = json.loads(self.cli("--status").stdout)
        self.assertEqual(status["legacy_bytes"], sum(map(len, originals.values())))
        self.assertEqual(status["objects"], 0)
        self.assert_history(doc, originals)
        with store.database(readonly=True) as db:
            self.assertIn("content", {row["name"] for row in db.execute("PRAGMA table_info(versions)")})
        store.initialize()
        with store.database(write=True) as db:
            db.execute("""CREATE TRIGGER interrupt_pack BEFORE UPDATE OF content_object ON versions
                          WHEN OLD.id = 10 BEGIN SELECT RAISE(ABORT, 'synthetic interruption'); END""")
        failed = self.cli(check=False)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("synthetic interruption", failed.stderr)
        with store.database(write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM versions WHERE content_object IS NOT NULL").fetchone()[0], 8)
            self.assertEqual(db.execute("SELECT count(*) FROM version_objects").fetchone()[0], 8)
            db.execute("DROP TRIGGER interrupt_pack")
        self.assert_history(doc, originals)
        self.assertEqual(json.loads(self.cli("--vacuum").stdout)["migrated"], 4)
        self.assertEqual(json.loads(self.cli().stdout)["migrated"], 0)
        self.assert_history(doc, originals)

    def test_split_packs_legacy_sources_and_keeps_original_bytes(self):
        doc, originals = self.history([b"inline\tlegacy\r\n"])
        old = min(originals)
        with store.database(write=True) as db:
            store.new_branch(db, doc, "legacy", old)
            branch = store.find_branch(db, doc, "legacy")
        make_legacy(originals)
        store.initialize()
        result = split_branch(doc, "legacy", branch["id"], old, "Split legacy", confirmed=True)
        self.assertEqual(store.storage_stats()["objects"], 1)
        self.assertEqual(store.storage_stats()["legacy_bytes"], 0)
        self.assert_history(doc, originals)
        self.assert_history(result["document_id"], {result["head_id"]: originals[old]})

    def test_failed_insert_rolls_back_object_and_corruption_fails_closed(self):
        doc, originals = self.history([b"a\tb\n", b"a\tc\n"])
        old, head = min(originals), max(originals)
        new = prepare_upload("synthetic.tsv", b"other\tcontent\n")
        with self.assertRaises(sqlite3.IntegrityError):
            with store.database(write=True) as db:
                store.append_version(db, store.find_branch(db, doc, "main"), new, "Invalid status", status="unknown")
        self.assertEqual(store.storage_stats()["objects"], 2)
        with store.database(write=True) as db:
            db.execute("UPDATE versions SET content_object = (SELECT sha256 FROM versions WHERE id = ?) WHERE id = ?",
                       (head, old))
        with store.database(readonly=True) as db:
            with self.assertRaises(objects.CorruptVersion):
                store.find_version(db, doc, old, "content")
        with app.test_client() as client:
            result = client.get(f"/documents/{doc}/versions/{old}/file")
            self.assertEqual(result.status_code, 500)
        with store.database(write=True) as db:
            db.execute("UPDATE versions SET content_object = sha256 WHERE id = ?", (old,))
            db.execute("UPDATE version_objects SET payload = X'00000000' WHERE sha256 = (SELECT sha256 FROM versions WHERE id = ?)",
                       (old,))
        with self.assertRaises(objects.CorruptVersion):
            restore_revision(doc, "main", old, head, "Damaged source")
        with store.database(readonly=True) as db:
            self.assertEqual(store.find_document(db, doc)["current_id"], head)
        invalid = zlib.compress(objects.OP.pack(0, 4) + objects.OP.pack(0, 0))
        with self.assertRaises(objects.CorruptVersion):
            objects.apply_delta(b"abcd", invalid, 4)

    def test_desktop_stdio_mcp_stdio_and_web_download(self):
        first, second = b"label\tvalue\r\nalpha\t0001\r\n", b"label\tvalue\nalpha\t0002\n"
        doc, originals = self.history([first, second])
        old, head = min(originals), max(originals)
        desktop_path = self.folder / "desktop.tsv"
        edited_path = self.folder / "edited.tsv"
        commands = [
            dict(op="edit", params=dict(doc=doc, branch="main", base=head, reason="Desktop edit",
                                       fields=dict(operation="paste_cells", sheet=TABLE_NAME, cell="B2",
                                                   clipboard="0003"))),
            dict(op="save", params=dict(doc=doc, version=head + 1, path=str(edited_path), format="tsv")),
            dict(op="restore", params=dict(doc=doc, branch="main", version=old, base=head + 1, reason="Desktop restore")),
            dict(op="save", params=dict(doc=doc, version=head + 2, path=str(desktop_path), format="tsv")),
        ]
        output = subprocess.run([sys.executable, "-m", "desktop.bridge"], env=self.env, check=True,
                                input="".join(json.dumps(command) + "\n" for command in commands),
                                capture_output=True, text=True, timeout=20)
        responses = [json.loads(line) for line in output.stdout.splitlines()]
        self.assertEqual(len(responses), len(commands))
        self.assertTrue(all("result" in response for response in responses), output.stdout)
        edited = edited_path.read_bytes()
        self.assertEqual(table_rows("tsv", edited), [["label", "value"], ["alpha", "0003"]])
        self.assertEqual(desktop_path.read_bytes(), first)

        async def mcp_roundtrip():
            settings = StdioServerParameters(command=sys.executable, args=["-B", "mcp_server.py"], env=self.env)
            async with stdio_client(settings) as streams, ClientSession(*streams) as session:
                await session.initialize()
                result = await session.call_tool("restore_document_version", {
                    "document_id": doc, "version_id": head, "base_version_id": head + 2, "reason": "MCP restore"})
                self.assertFalse(result.isError, result.content)
                export = self.folder / "mcp.tsv"
                result = await session.call_tool("export_document", {
                    "document_id": doc, "version_id": head + 3, "output_path": str(export)})
                self.assertFalse(result.isError, result.content)
                self.assertEqual(export.read_bytes(), second)

        asyncio.run(mcp_roundtrip())
        with app.test_client() as client:
            for identifier, data in (originals | {head + 1: edited, head + 2: first, head + 3: second}).items():
                response = client.get(f"/documents/{doc}/versions/{identifier}/file")
                self.assertEqual((response.status_code, response.data), (200, data))
                response.close()
        self.assertEqual(store.storage_stats()["objects"], 3)
