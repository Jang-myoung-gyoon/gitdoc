"""Tests for the product QA hook and its job-local handoff."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit

from doc_compare_cases import CASES as DOC_CASES
from office_readers import CASE_IDS as READER_CASES, REOPEN, ROUTES
from prepare import BROWSER, NATIVE, ROOT, requested_cases


class OfficeReaderPreparationTest(unittest.TestCase):
    def test_verification_request_prepares_only_reader_inputs_without_docx_helper(self):
        with TemporaryDirectory(prefix="gitdoc-reader-fixture-test-") as temporary:
            job = Path(temporary).resolve()
            request = job / "product-qa-request.json"
            candidate = "b" * 40

            def prepare(cases):
                request.write_text(json.dumps({"candidate": candidate, "cases": cases}), encoding="utf-8")
                subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("prepare.py")), job, request],
                               cwd=job, env=dict(os.environ, DOCVERS_DB=str(job / "workspace.sqlite"),
                                                 DOCVERS_DOCX_LAYOUT=str(job / "missing-gitdoc-pdf")),
                               check=True, timeout=30)
                return json.loads((job / "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))

            reader_request = [f"{case} · 문서함 → 문서 등록" for case in READER_CASES]
            receipt = prepare(reader_request)
            self.assertEqual((receipt["candidate"], receipt["status"]), (candidate, "prepared"))
            self.assertEqual(set(receipt["cases"]), set(READER_CASES))
            self.assertEqual(receipt["launch_env"], {})
            self.assertNotIn("DOCVERS_DOCX_LAYOUT", receipt["launch_environment"])
            cases = receipt["cases"]
            self.assertEqual([Path(fixture["path"]).name for fixture in cases[ROUTES]["fixtures"]],
                             ["synthetic.doc", "synthetic.odt"])
            self.assertTrue(cases[REOPEN]["original_check_argv"])
            self.assertIn("--combined", cases[ROUTES]["original_check_argv"])
            for case in cases.values():
                for fixture in case["fixtures"]:
                    self.assertEqual(sha256((job / fixture["path"]).read_bytes()).hexdigest(), fixture["sha256"])
            with sqlite3.connect((job / receipt["database"]).as_uri() + "?mode=ro", uri=True) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM versions").fetchone(), (0,))

            mixed = prepare([*reader_request, "compare.doc-body.native — Prepare the comparison pairs."])
            self.assertEqual(set(mixed["cases"]), set(READER_CASES) | DOC_CASES.keys())
            self.assertEqual({case: mixed["cases"][case] for case in READER_CASES}, cases)
            self.assertNotIn("DOCVERS_DOCX_LAYOUT", mixed["launch_environment"])
            with sqlite3.connect((job / mixed["database"]).as_uri() + "?mode=ro", uri=True) as connection:
                for case in DOC_CASES:
                    for fixture in mixed["cases"][case]["versions"]:
                        stored, = connection.execute("SELECT content FROM versions WHERE id = ?",
                                                     (fixture["version_id"],)).fetchone()
                        self.assertEqual((job / fixture["path"]).read_bytes(), stored)
                self.assertEqual(connection.execute("SELECT count(*) FROM versions").fetchone(), (4,))


class DocxPreparationTest(unittest.TestCase):
    def test_case_ids_and_recipe_aliases(self):
        self.assertEqual(requested_cases({"case_ids": [NATIVE, BROWSER]}),
                         {NATIVE: NATIVE, BROWSER: BROWSER})
        alias = "docx.compare.insert-reflow.browser-gui"
        self.assertEqual(requested_cases({"cases": [{"case_id": alias}, {"id": "other-case"}]}),
                         {alias: BROWSER})

    def test_described_cases_use_case_ids(self):
        self.assertEqual(requested_cases({"required": True, "cases": [
            f"{NATIVE}: Seed the DOCX pairs.",
            f"{BROWSER}: Verify the browser comparison.",
            f"other-case: See also {NATIVE}.",
        ]}), {NATIVE: NATIVE, BROWSER: BROWSER})

    def test_mixed_request_expands_doc_group_alongside_docx_alias(self):
        repeated = "compare.doc-body.native.repeated-paragraph"
        damaged = "compare.doc-body.native.damaged-target"
        alias = "docx.compare.insert-reflow.browser-gui"
        group_request = "compare.doc-body.macos.native-display — Show the binary DOC comparison."
        self.assertEqual(requested_cases({"cases": [alias, group_request]}),
                         {alias: BROWSER, repeated: repeated, damaged: damaged})
        self.assertEqual(requested_cases({"cases": [alias, group_request, {"id": damaged}]}),
                         {alias: BROWSER, damaged: damaged})

    @unittest.skipUnless(os.environ.get("DOCVERS_DOCX_LAYOUT"), "Set DOCVERS_DOCX_LAYOUT to the candidate helper")
    def test_seed_and_resume_in_scratch_workspace(self):
        with TemporaryDirectory(prefix="gitdoc-docx-vm-test-") as temporary:
            job = Path(temporary).resolve()
            db = job / "artifacts" / "workspace.sqlite"
            manifest = job / "evidence" / "prepared-fixtures.json"
            request = job / "product-qa-request.json"
            candidate = "a" * 40
            env = dict(os.environ, DOCVERS_DB=str(db))
            subprocess.run(
                [sys.executable, "-B", "-c", "import store; store.initialize(); store.set_desktop_review(True)"],
                cwd=ROOT, env=env, check=True, timeout=30,
            )
            manifest.parent.mkdir()
            previous_case = {"status": "passed", "evidence": ["previous-case.json"]}
            evidence = manifest.parent / "previous-case.json"
            evidence.write_text('{"passed":true}\n', encoding="utf-8")
            manifest.write_text(json.dumps({
                "candidate": candidate, "status": "prepared", "database": db.relative_to(job).as_posix(),
                "cases": {"previous-case": previous_case},
            }), encoding="utf-8")

            def prepare(*cases):
                request.write_text(json.dumps({"candidate": candidate, "required": True, "cases": cases}),
                                   encoding="utf-8")
                subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("prepare.py")), job, request],
                               cwd=job, env=env, check=True, timeout=120)
                return json.loads(manifest.read_text(encoding="utf-8"))

            native_request = f"{NATIVE}: Seed DOCX paragraph insertion and long-line reflow."
            browser_request = f"{BROWSER}: Open the same seeded pair in the VM browser."
            first = prepare(native_request)
            native = first["cases"][NATIVE]
            self.assertNotIn(BROWSER, first["cases"])
            receipt = prepare(native_request, browser_request)
            self.assertEqual(receipt["cases"]["previous-case"], previous_case)
            self.assertEqual(evidence.read_text(encoding="utf-8"), '{"passed":true}\n')
            self.assertEqual(receipt["cases"][NATIVE], native)
            self.assertEqual(receipt["launch_env"], {})
            browser = receipt["cases"][BROWSER]
            page = native["comparisons"]["page_reflow"]
            line = native["comparisons"]["line_reflow"]
            self.assertEqual(page["fixtures"], browser["fixtures"])
            self.assertEqual(page["document_id"], browser["document_id"])
            self.assertEqual(parse_qs(urlsplit(browser["compare_path"]).query), {
                "base": [str(page["base_version_id"])], "target": [str(page["target_version_id"])],
            })
            self.assertEqual(browser["expected"]["clipboard"]["selected_text"], "PARAADD")
            self.assertEqual(browser["expected"]["clipboard"]["end"]["offset_utf16"], 7)

            with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM versions").fetchone(), (4,))
                self.assertEqual(connection.execute(
                    "SELECT value FROM workspace_settings WHERE key = 'desktop_review'"
                ).fetchone(), (1,))
                for pair in (page, line):
                    rows = connection.execute(
                        "SELECT id, base_id, status, extension, sha256 FROM versions "
                        "WHERE document_id = ? ORDER BY number", (pair["document_id"],)
                    ).fetchall()
                    base, target = pair["fixtures"]
                    self.assertEqual(rows, [
                        (base["version_id"], None, "approved", "docx", base["sha256"]),
                        (target["version_id"], base["version_id"], "approved", "docx", target["sha256"]),
                    ])
                    for fixture in (base, target):
                        self.assertEqual(sha256((job / fixture["path"]).read_bytes()).hexdigest(), fixture["sha256"])

            published = manifest.stat().st_mtime_ns
            self.assertEqual(prepare(native_request, browser_request), receipt)
            self.assertEqual(manifest.stat().st_mtime_ns, published)


if __name__ == "__main__":
    unittest.main()
