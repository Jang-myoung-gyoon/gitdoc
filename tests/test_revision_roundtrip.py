"""Run revision writes through the original CLI and desktop bridge."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BEFORE = b"name,score\r\nalpha,1\r\n"
SECOND = b"name,score\r\nalpha,2\r\n"
THIRD = b"name,score\r\nalpha,3\r\n"


class RevisionRoundtripTests(unittest.TestCase):
    def test_write_path_legacy_roundtrip(self):
        baseline = Path(os.environ.get("GITDOC_REVISION_BASELINE") or ROOT).resolve()
        engine = Path(os.environ.get("GITDOC_CONTRACT_ENGINE") or ROOT).resolve()
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            inputs = work / "inputs"
            inputs.mkdir()

            def run(source, database, *args, stdin=None, success=True):
                env = dict(os.environ, DOCVERS_DB=str(database), GITDOC_VERSION_READER="python",
                           GITDOC_SNAPSHOT_CODEC="python")
                result = subprocess.run([sys.executable, "-E", "-s", "-B", "-X", "utf8", *args], cwd=source, env=env,
                                        input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertEqual(result.returncode, 0 if success else 1, result)
                return result

            def cli(source, database, *args, success=True):
                return run(source, database, str(source / "docvers.py"), "-C", str(work), *args, success=success)

            def tool(source, database, name, **fields):
                return json.loads(cli(source, database, "tool", name, "--json", json.dumps(fields)).stdout)

            def bridge(source, database, operation, **params):
                request = json.dumps({"op": operation, "params": params})
                output = run(source, database, "-m", "desktop.bridge", stdin=request + "\n").stdout
                return json.loads(output)

            def seed(source, database):
                first, second = inputs / "first.csv", inputs / "second.csv"
                first.write_bytes(BEFORE)
                second.write_bytes(SECOND)
                cli(source, database, "add", str(first))
                draft = tool(source, database, "submit_revision", document_id=1, base_version_id=1,
                             file_path=str(second), reason="First proposal")
                self.assertEqual((draft["version"]["id"], draft["version"]["status"]), (2, "pending"))
                tool(source, database, "review_draft", document_id=1, version_id=2, action="approve",
                     base_version_id=1)

            def exercise(source, database):
                fields = {"operation": "paste_cells", "sheet": "데이터", "cell": "B2", "clipboard": "3"}
                parameters = dict(doc=1, branch="main", base=2, reason="Edit from desktop")
                rejected = bridge(source, database, "edit", **parameters, fields={**fields, "cell": "invalid"})
                self.assertIn("error", rejected)
                bridge(source, database, "desktop_review", enabled=True)
                pending = bridge(source, database, "edit", **parameters, fields=fields)
                self.assertEqual(pending["result"], {"id": 3, "status": "pending"})
                self.assertEqual(bridge(source, database, "review", doc=1, version=3, action="approve",
                                        base=2, note="Approved")["result"], 3)
                cli(source, database, "checkout", "1")
                cli(source, database, "branch", "work")
                cli(source, database, "checkout", "1", "-b", "work")
                (work / "second.csv").write_bytes(b"name,score\r\nalpha,4\r\n")
                committed = cli(source, database, "commit", "-m", "CLI revision")
                self.assertEqual(committed.stdout, "work v1.0.3 · CLI revision\n")
                duplicate = cli(source, database, "commit", "-m", "Duplicate", success=False)
                self.assertIn("커밋할 변경이 없습니다.", duplicate.stderr)

                contents = []
                for version in (1, 2, 3, 4):
                    destination = work / f"v{version}.csv"
                    self.assertIn("result", bridge(source, database, "save", doc=1, version=version,
                                                   path=str(destination), format="csv"))
                    contents.append(destination.read_bytes())
                    destination.unlink()
                self.assertEqual(contents, [BEFORE, SECOND, THIRD, b"name,score\r\nalpha,4\r\n"])
                with closing(sqlite3.connect(database)) as db:
                    versions = db.execute("""
                        SELECT id, document_id, branch_id, base_id, number, version_label, status,
                               reason, review_note, sha256, content_object
                        FROM versions ORDER BY id
                    """).fetchall()
                    heads = db.execute("SELECT name, head_id FROM branches ORDER BY name").fetchall()
                    current = db.execute("SELECT current_id FROM documents WHERE id = 1").fetchone()
                self.assertEqual([version[3] for version in versions], [None, 1, 2, 3])
                self.assertEqual(heads, [("main", 3), ("work", 4)])
                self.assertEqual(current, (3,))
                (work / ".docvers.json").unlink()
                (work / "second.csv").unlink()
                return versions, heads, current, contents

            baseline_db = work / "reference.sqlite"
            migrated = work / "migrated.sqlite"
            fresh = work / "fresh.sqlite"
            seed(baseline, baseline_db)
            shutil.copyfile(baseline_db, migrated)
            expected = exercise(baseline, baseline_db)
            self.assertEqual(exercise(engine, migrated), expected)
            seed(engine, fresh)
            self.assertEqual(exercise(engine, fresh), expected)
