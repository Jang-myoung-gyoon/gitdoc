"""Replay revision and history workflows through the existing client entry points."""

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

            def tool(source, database, name, /, **fields):
                return json.loads(cli(source, database, "tool", name, "--json", json.dumps(fields)).stdout)

            def bridge(source, database, operation, /, **params):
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
                self.assertIn("+데이터!B2  '4'", cli(source, database, "diff").stdout)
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
                comparison = tool(source, database, "compare_versions", document_id=1, base_version_id=1,
                                  target_version_id=2)
                self.assertIn("+데이터!B2  '2'", comparison["lines"])
                self.assertIn("+데이터!B2  '2'", bridge(source, database, "view", doc=1, ids=[1, 2])["result"]["diff"])
                ancestor = bridge(source, database, "branch_compare", doc=1, target="main", source="work")
                self.assertEqual(ancestor["result"]["state"], "source")
                detach = tool(source, database, "create_document_branch", document_id=1, name="detach",
                              start_version_id=1)["branch"]
                split = bridge(source, database, "split_branch", document_id=1, name="detach",
                               branch_id=detach["id"], expected_head=1, title="Independent", confirmed=True)["result"]
                self.assertEqual((split["document_id"], split["head_id"], split["version_count"]), (2, 5, 1))
                self.assertEqual(bridge(source, database, "merge", doc=1, target="main", source="work",
                                        base=3, head=4, reason="Merge")["result"], 6)
                stale = bridge(source, database, "merge", doc=1, target="main", source="work",
                               base=3, head=4, reason="Stale")
                self.assertIn("브랜치가 변경되었습니다", stale["error"])
                rewind = tool(source, database, "reset_document_branch", document_id=1, version_id=3,
                              expected_head_id=6)
                self.assertEqual(rewind, {"head_id": 3, "recovery_branch": "recovery-6", "removed_commits": 1})
                restored = tool(source, database, "restore_document_version", document_id=1, version_id=1,
                                base_version_id=3, reason="Restore")
                self.assertEqual(restored["version"]["id"], 7)
                history = tool(source, database, "list_versions", document_id=1, branch="recovery-6", limit=2)
                self.assertEqual([item["id"] for item in history["versions"]], [6, 4])
                self.assertEqual(history["next_offset"], 2)
                web = json.loads(run(source, database, "-c", """
import json
from html import unescape
from app import app
client = app.test_client()
locations = [
    "/documents/1", "/documents/1/compare?base=1&target=2",
    "/documents/1/compare?base=1&target=99", "/documents/1?branch=detach&version=1",
    "/documents/1/versions/1/file", "/documents/1/versions/6/file",
    "/documents/1/versions/7/file", "/documents/2/versions/5/file",
]
responses = [client.get(location) for location in locations]
added = '<span class="add">' + "+데이터!B2  '2'</span>"
print(json.dumps([[response.status_code for response in responses],
                  [response.data.decode() for response in responses[4:]],
                  added in unescape(responses[1].get_data(as_text=True))]))
""").stdout)
                self.assertEqual(web, [[200, 200, 404, 200, 200, 200, 200, 200],
                                       [BEFORE.decode(), contents[-1].decode(), BEFORE.decode(), BEFORE.decode()],
                                       True])
                with closing(sqlite3.connect(database)) as db:
                    versions = db.execute("""
                        SELECT id, document_id, branch_id, base_id, merge_parent_id, restored_from, number,
                            version_label, status,
                               reason, review_note, sha256, content_object
                        FROM versions ORDER BY id
                    """).fetchall()
                    heads = db.execute("SELECT document_id, name, head_id FROM branches ORDER BY 1, 2").fetchall()
                    current = db.execute("SELECT current_id FROM documents WHERE id = 1").fetchone()
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual([version[3:6] for version in versions],
                                 [(None, None, None), (1, None, None), (2, None, None), (3, None, None),
                                  (None, None, None), (3, 4, None), (3, None, 1)])
                self.assertEqual(heads, [(1, "main", 7), (1, "recovery-6", 6), (1, "work", 4),
                                         (1, f"~split-{detach['id']}", 1), (2, "main", 5)])
                self.assertEqual(current, (7,))
                (work / ".docvers.json").unlink()
                (work / "second.csv").unlink()
                return versions, heads, current, contents, comparison["lines"], stale, rewind, web

            baseline_db = work / "reference.sqlite"
            migrated = work / "migrated.sqlite"
            fresh = work / "fresh.sqlite"
            seed(baseline, baseline_db)
            shutil.copyfile(baseline_db, migrated)
            expected = exercise(baseline, baseline_db)
            self.assertEqual(exercise(engine, migrated), expected)
            seed(engine, fresh)
            self.assertEqual(exercise(engine, fresh), expected)
