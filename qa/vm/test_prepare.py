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
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import prepare as hook
from prepare import BROWSER, CASE, HWP_PAGE_COUNT, NATIVE, PENDING_CONTROLS, ROOT, requested_cases


class PrintPreparationTest(unittest.TestCase):
    def test_print_checks_share_one_recipe_beside_docx_cases(self):
        compare = f"{CASE}.compare-version"
        self.assertEqual(requested_cases({"cases": [f"{HWP_PAGE_COUNT}: Print both pages.", compare]}),
                         {HWP_PAGE_COUNT: CASE, compare: CASE})
        self.assertEqual(requested_cases({"cases": [NATIVE, CASE]}), {NATIVE: NATIVE, CASE: CASE})
        self.assertEqual(set(requested_cases({}).values()), {NATIVE, BROWSER, CASE})
        with self.assertRaises(ValueError):
            requested_cases({"cases": ["web.viewer.printing", "other-case"]})

    def test_print_receipt_keeps_prepared_docx_cases(self):
        request = {"candidate": "a" * 40, "cases": [NATIVE, f"{CASE}.errors"]}
        page_count = {"pages": 2}
        evidence = {"hwp-output": {"pages": 8}, "controls-and-cancel": {"start_page": 4},
                    "errors": {"request": "/preview/6.png?print=1",
                               "safari_console_action": "inputs/print-page-six-failure.js"}}
        with TemporaryDirectory(prefix="gitdoc-print-vm-test-") as temporary:
            job = Path(temporary).resolve()
            for folder in ("artifacts", "evidence", "inputs"):
                (job / folder).mkdir()
            db = job / "artifacts" / "workspace.sqlite"
            db.touch()
            manifest = job / "evidence" / "prepared-fixtures.json"
            previous = {"candidate": "a" * 40, "status": "prepared", "database": "artifacts/workspace.sqlite",
                        "launch_environment": {"DOCVERS_DB": str(db)}, "cases": {NATIVE: {"fixtures": []}}}
            manifest.write_text(json.dumps(previous), encoding="utf-8")
            with patch.dict(os.environ, {"DOCVERS_DB": str(db)}), patch.object(sys, "path", list(sys.path)), \
                    patch.object(hook, "prepare_hwp_page_count", return_value=page_count) as pagination, \
                    patch.object(hook, "prepare_print", return_value=evidence) as printing:
                hook.prepare(job, request)
                hook.prepare(job, request)
                pagination.assert_called_once_with(job)
                printing.assert_called_once_with(job)
            receipt = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(receipt["launch_environment"], previous["launch_environment"])
            self.assertEqual(receipt["cases"][NATIVE], previous["cases"][NATIVE])
            self.assertEqual(receipt["cases"][HWP_PAGE_COUNT], page_count)
            self.assertEqual(receipt["cases"][CASE], evidence)
            self.assertEqual(receipt["cases"][PENDING_CONTROLS]["controls-and-cancel"]["scroll_owners"], 1)
            script = (job / "inputs" / "print-page-six-failure.js").read_text(encoding="utf-8")
            self.assertIn('"/preview/6.png?print=1"', script)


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
