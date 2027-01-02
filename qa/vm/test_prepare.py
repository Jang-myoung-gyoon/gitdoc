"""Regression checks for VM inputs and job-local handoff."""

from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from doc_compare_cases import CASES as DOC_CASES
from doc_body_save_cases import ENV as DOC_SAVE_ENV, EXCLUDED as DOC_SAVE_EXCLUDED, GROUP as DOC_SAVE_GROUP
from doc_body_save_cases import EXCLUDED_RUNNER, ROUNDTRIP as DOC_SAVE_ROUNDTRIP, SHARED_SECTOR
from docx_reflow import BROWSER as DOCX_BROWSER, NATIVE as DOCX_NATIVE
from hangul_paragraph_break import CASE_IDS as HANGUL_BREAK_CASES, CONVERTER, FRAMES, INPUT, SOFT_BREAK
from hangul_paragraph_cases import CASES as HANGUL_CASES, HWP_CLI_EXTRACTION
from hangul_paragraph_cases import ORIGINAL as HANGUL_ORIGINAL, mixed_hwpx
from odt_body_cases import CASES as ODT_CASES
from odt_cases import BEFORE as ODT_BEFORE
from odt_cases import (
    AFTER, AUDIT_CASE, AUDIT_ORIGINAL_SHA256, AUDIT_SAVED_SHA256, BOOKMARK_NAVIGATION, CASE, COLOR,
    CONVERTER_AUDIT, DOCX_CONTROL, SCENARIOS, SERVICE_CONTROL,
)
from office_readers import CASE_IDS as READER_CASES, ORDER as READER_ORDER, REOPEN, ROUTES, UNSUPPORTED
from prepare import (
    ALL_PRINT_CASES, DOCM_TABLE, DOCM_WEB, FALLBACK, HWP_PAGE_COUNT, PENDING_CONTROLS, PPT_CASES, PRINT_CASE,
    ROOT, reader_cases, requested_cases, select_cases,
)

sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from ppt_cases import AMBIGUOUS, BEFORE, LONGER, NATIVE, ROUNDTRIP, fallback_seed, normalize_impress_fixture, prepare_ppt
from desktop import bridge
from editing import editable_office_blocks, open_package, parse_part, rewrite_package
from extract import odt_body_paragraphs
from gitdoc.adapters.documents import legacy_ppt
from odt_edit import NATIVE_TEXT_EDIT, NATIVE_TEXT_QA_FIXTURE, NS, STYLES, q
from test_hangul_paragraph_break import package as hangul_package
from test_legacy_ppt import ppt_bytes
from tests import test_odt_native_text as odt_regression
from uploads import prepare_upload
import preview
import store


HOOK = Path(__file__).with_name("prepare.py")
CANDIDATE = "993d5df403cfc3ac1aaca40a52312dbcab63d991"


def impress_ppt(count, *, project_id=0, has_macros=0):
    data = ppt_bytes([{"outline": [], "boxes": [(BEFORE, True)] * count}], vba=True)
    stream = legacy_ppt.container_streams(data)[0][legacy_ppt.DOCUMENT_STREAM]
    document = legacy_ppt.record_at(stream, 0, legacy_ppt.RT_DOCUMENT)
    marker = next(item for item in legacy_ppt.walk(stream, document) if item.kind == legacy_ppt.RT_VBA_INFO)
    atom = bytes.fromhex("1f00ff0314000000020000040c000000")
    atom += project_id.to_bytes(4, "little") + has_macros.to_bytes(4, "little") + b"\x01\x00\x00\x00"
    return legacy_ppt.patch_stream(data, [(marker.start, atom)])[0]


class PrepareTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.job = Path(folder.name).resolve()
        self.request = self.job / "product-qa-request.json"
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": PPT_CASES}), encoding="utf-8")
        self.database = self.job / "artifacts/workspace.sqlite"
        for module, key, value in ((store, "DATABASE", self.database), (preview, "CACHE", self.job / "cache")):
            patcher = patch.object(module, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {legacy_ppt.ENV: "1"})
        env.start()
        self.addCleanup(env.stop)

    def run_hook(self, database=None, *, docx_layout=None, rhwp=None):
        env = {**os.environ, "DOCVERS_SOFFICE": str(self.job / "missing-soffice")}
        for key in ("DOCVERS_DB", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR", "DOCVERS_RHWP"):
            env.pop(key, None)
        if database is not None:
            env["DOCVERS_DB"] = str(database)
        if docx_layout is not None:
            env["DOCVERS_DOCX_LAYOUT"] = str(docx_layout)
        if rhwp is not None:
            env["DOCVERS_RHWP"] = str(rhwp)
        return subprocess.run(
            [sys.executable, "-B", str(HOOK), str(self.job), str(self.request)],
            env=env, check=False, capture_output=True, text=True,
        )

    def read_receipt(self):
        return json.loads((self.job / "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))

    def assert_original(self, source):
        doc, base = source["document_id"], source["initial_version_id"]
        with store.database(readonly=True) as db:
            original = store.find_version(db, doc, base, "content, sha256")
            self.assertEqual(original["sha256"], source["sha256"])
        data = (self.job / source["path"]).read_bytes()
        self.assertEqual(original["content"], data)
        self.assertEqual(source["sha256"], sha256(data).hexdigest())

    def assert_head(self, source, version_count, head):
        doc = source["document_id"]
        with store.database(readonly=True) as db:
            self.assertEqual(store.find_branch(db, doc, "main")["head_id"], head)
            count = db.execute("SELECT COUNT(*) FROM versions WHERE document_id = ?", (doc,)).fetchone()[0]
        self.assertEqual(count, version_count)

    def test_mixed_ppt_and_word_preview_resume_preserves_passed_fixture(self):
        negative = FALLBACK + "negative"
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [NATIVE, negative, DOCM_WEB]}),
                                encoding="utf-8")
        result = self.run_hook(self.database)
        self.assertEqual(result.returncode, 0, result.stderr)
        first = self.read_receipt()
        self.assertEqual(set(first["cases"]), {NATIVE, negative, DOCM_WEB})
        self.assertEqual(first["launch_env"], {legacy_ppt.ENV: "1"})
        self.assertEqual(first["launch_environment"]["DOCVERS_DB"], str(self.database))
        self.assertIn("--body-edit-only", first["cases"][negative]["action"]["args"])
        macro = first["cases"][DOCM_WEB]
        self.assertEqual(macro["pdf_path"],
                         f"/documents/{macro['document_id']}/versions/{macro['base_version_id']}/preview/export.pdf")

        manifest = self.job / "evidence/prepared-fixtures.json"
        macro.update(status="passed", result="evidence/docm-preview/browser-result.json")
        manifest.write_text(json.dumps(first), encoding="utf-8")
        self.request.write_text(json.dumps({
            "candidate": CANDIDATE, "cases": [NATIVE, negative, DOCM_WEB, DOCM_TABLE],
        }), encoding="utf-8")
        result = self.run_hook(self.database)
        self.assertEqual(result.returncode, 0, result.stderr)
        final = self.read_receipt()
        self.assertEqual(final["cases"].pop(DOCM_TABLE)["action"]["args"], ["<job_dir>", "--case", DOCM_TABLE])
        self.assertEqual(final, first)

    def test_guest_hook_prepares_native_and_reports_missing_converter(self):
        for _ in range(2):
            result = self.run_hook(self.database)
            self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(receipt["candidate"], CANDIDATE)
        self.assertEqual(receipt["status"], "prepared")
        self.assertEqual(receipt["database"], "artifacts/workspace.sqlite")
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})
        cases = receipt["cases"]
        self.assertEqual(set(cases), {NATIVE, ROUNDTRIP, AMBIGUOUS})
        for case in (ROUNDTRIP, AMBIGUOUS):
            with self.subTest(case=case):
                evidence = cases[case]
                self.assertEqual(evidence["status"], "prepared")
                self.assertEqual(evidence["converter_preflight"]["status"], "blocked")
                self.assertEqual(evidence["converter_preflight"]["stage"], "find-soffice")
                self.assertTrue((self.job / evidence["authoring_seed"]["path"]).is_file())
                self.assert_original(evidence["source"])
                self.assert_head(evidence["source"], 1, evidence["source"]["initial_version_id"])

        native = cases[NATIVE]
        self.assertEqual(native["status"], "prepared")
        with store.database(readonly=True) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 4)
        for source in (native["source"], native["unsupported"]):
            self.assert_original(source)
            self.assert_head(source, 1, source["initial_version_id"])

        source = native["source"]
        doc, base = source["document_id"], source["initial_version_id"]
        with patch("editing.convert_for_edit", side_effect=AssertionError("unexpected converter call")):
            saved = bridge.edit(doc, source["branch"], base, native["action"], "QA same-length input")
            self.assertFalse(preview.CACHE.exists())
            comparison = bridge.view(doc, [base, saved["id"]])
            self.assertEqual(comparison["faults"], [])
            before, after = comparison["slides"]
            self.assertEqual([dict(id=slide["id"], hidden=slide["hidden"]) for slide in before],
                             native["expected_slides"])
            self.assertEqual(after[1:], before[1:])
            self.assertEqual(after[0]["text"], before[0]["text"].replace(BEFORE, "Body line Z"))
            self.assertEqual(sha256(bridge.content(doc, saved["id"])).hexdigest(),
                             native["expected_saved_sha256"])
        self.assert_original(source)
        self.assert_head(source, 2, saved["id"])

    def test_requests_prepare_only_the_selected_ppt_cases_and_keep_previous_evidence(self):
        self.request.write_text(json.dumps({"candidate_sha": CANDIDATE, "case_ids": [NATIVE]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        original_cases = self.read_receipt()["cases"]
        self.assertEqual(set(original_cases), {NATIVE})
        self.assertEqual({path.name for path in (self.job / "inputs").glob("*/*.ppt")},
                         {"three-slides.ppt", "unsupported-vba.ppt"})
        self.assertFalse((self.job / "inputs/fallback-roundtrip").exists())

        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [{"case_id": AMBIGUOUS}]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        cases = self.read_receipt()["cases"]
        self.assertEqual(set(cases), {NATIVE, AMBIGUOUS})
        self.assertEqual(cases[NATIVE], original_cases[NATIVE])
        self.assertEqual(cases[AMBIGUOUS]["converter_preflight"]["stage"], "find-soffice")

    def test_verification_retry_selects_only_the_annotated_fallback_cases(self):
        self.request.write_text(json.dumps({
            "candidate": CANDIDATE,
            "required": True,
            "cases": [
                f"{ROUNDTRIP}: Need valid positioned synthetic fallback-unique.ppt and converter.",
                f"{AMBIGUOUS} — 게스트 준비 단계에서 fallback-duplicate.ppt가 생성·등록되지 않았습니다.",
            ],
        }))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(receipt["status"], "prepared")
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})
        self.assertEqual(set(receipt["cases"]), {ROUNDTRIP, AMBIGUOUS})
        expected = {
            ROUNDTRIP: "1894d3002fa8a11f02672d7d9fd5a6cd41984154dab64d3565022b38bae31a6f",
            AMBIGUOUS: "569ccd72a3bdb491a0d6f4517c0a7b41333c0ab8123f7ec227fc5d4f7d971c46",
        }
        for case_id, digest in expected.items():
            evidence = receipt["cases"][case_id]
            self.assertEqual(evidence["source"]["sha256"], digest)
            self.assert_original(evidence["source"])

    def test_guest_hook_restores_missing_native_inputs_from_seeded_versions(self):
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "case_ids": [NATIVE]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        original = self.read_receipt()
        native = original["cases"][NATIVE]
        supported = native["source"]
        saved = bridge.edit(supported["document_id"], supported["branch"], supported["initial_version_id"],
                            native["action"], "QA same-length input")
        for source in (native["source"], native["unsupported"]):
            (self.job / source["path"]).unlink()

        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_receipt(), original)
        for source in (native["source"], native["unsupported"]):
            self.assert_original(source)
        self.assert_head(supported, 2, saved["id"])
        self.assert_head(native["unsupported"], 1, native["unsupported"]["initial_version_id"])

    def test_fallback_actions_use_native_ids_and_preserve_originals(self):
        unique_pptx, duplicate_pptx = fallback_seed(1), fallback_seed(2)

        def binary(count, text=BEFORE):
            return ppt_bytes([{"outline": [], "boxes": [(text, True)] * count}])

        conversions = [(1, unique_pptx), (2, duplicate_pptx)]

        def convert(extension, target, data):
            count, output = conversions.pop(0)
            self.assertEqual((extension, target), ("ppt", "pptx"))
            self.assertEqual([block.text for block in legacy_ppt.read_deck(data).blocks].count(BEFORE), count)
            self.assertEqual(os.environ["DOCVERS_SOFFICE"], "/usr/bin/true")
            return output

        cases = {}
        with (patch("ppt_cases.executable", return_value=os.path.relpath("/usr/bin/true")),
              patch("ppt_cases.convert_format", side_effect=convert)):
            launch = prepare_ppt(self.job, cases)
        self.assertEqual(launch, {legacy_ppt.ENV: "1"})
        self.assertEqual(conversions, [])
        for case, converted, count in ((ROUNDTRIP, unique_pptx, 1), (AMBIGUOUS, duplicate_pptx, 2)):
            evidence = cases[case]
            self.assertEqual(evidence["status"], "prepared")
            self.assertEqual(evidence["converter"]["path"], "/usr/bin/true")
            self.assertEqual(evidence["converter_preflight"], {"status": "passed"})
            self.assertEqual(evidence["converted_target_count"], count)
            self.assertEqual(evidence["expected_converter_calls"], 2 if count == 1 else 1)
            source, action = evidence["source"], evidence["action"]
            doc, base = source["document_id"], source["initial_version_id"]
            self.assertEqual(action["changes"][0]["text"], LONGER)
            self.assertGreater(action["changes"][0]["id"], legacy_ppt.BLOCK_BASE)

            def edit_conversion(extension, target, data):
                if target == "pptx":
                    self.assertEqual(data, (self.job / source["path"]).read_bytes())
                    return converted
                self.assertEqual([block["text"] for block in editable_office_blocks("pptx", data)], [LONGER])
                return binary(1, LONGER)

            with patch("editing.convert_for_edit", side_effect=edit_conversion) as converter:
                if count == 1:
                    saved = bridge.edit(doc, "main", base, action, "QA length change")
                    self.assertEqual([call.args[:2] for call in converter.call_args_list],
                                     [("ppt", "pptx"), ("pptx", "ppt")])
                    self.assert_head(source, 2, saved["id"])
                    self.assertEqual([block["text"] for block in bridge.edit_contents(doc, saved["id"])], [LONGER])
                else:
                    with self.assertRaisesRegex(ValueError, "원본은 그대로"):
                        bridge.edit(doc, "main", base, action, "QA ambiguous length change")
                    converter.assert_called_once()
                    self.assert_head(source, 1, base)
            self.assert_original(source)

    def test_impress_fixture_normalization_retains_nonempty_vba_info(self):
        for fields in ({"project_id": 3}, {"has_macros": 1}):
            with self.subTest(fields=fields):
                data = impress_ppt(1, **fields)
                self.assertEqual(normalize_impress_fixture(data), data)
                with self.assertRaisesRegex(legacy_ppt.OutOfScope, "macro project or encryption"):
                    legacy_ppt.read_deck(data)

    def test_retry_reuses_binary_when_reverse_preflight_failed(self):
        from gitdoc.adapters.documents.external_tools import PreviewError

        authoring = fallback_seed(1)
        cases = {}
        with patch("ppt_cases.executable", return_value="/usr/bin/true"):
            with patch("ppt_cases.convert_format", side_effect=PreviewError("conversion failed")):
                prepare_ppt(self.job, cases, {ROUNDTRIP})
            self.assertEqual(cases[ROUNDTRIP]["converter_preflight"]["stage"], "ppt-to-pptx")
            source = cases[ROUNDTRIP]["source"]
            self.assert_original(source)
            self.assertEqual(cases[ROUNDTRIP]["action"]["changes"][0]["text"], LONGER)
            fixture = cases[ROUNDTRIP]["binary_fixture"]
            path = self.job / fixture["path"]
            binary = path.read_bytes()
            path.unlink()
            with patch("ppt_cases.convert_format", return_value=authoring) as converter:
                prepare_ppt(self.job, cases, {ROUNDTRIP})
                converter.assert_called_once_with("ppt", "pptx", binary)
        self.assertEqual(cases[ROUNDTRIP]["status"], "prepared")
        self.assertEqual(cases[ROUNDTRIP]["converter_preflight"], {"status": "passed"})
        self.assertEqual(cases[ROUNDTRIP]["source"], source)
        self.assert_original(cases[ROUNDTRIP]["source"])

        (self.job / source["path"]).unlink()
        seed_path = self.job / cases[ROUNDTRIP]["authoring_seed"]["path"]
        seed_path.unlink()
        with patch("ppt_cases.convert_format", side_effect=AssertionError("unexpected reconversion")):
            prepare_ppt(self.job, cases, {ROUNDTRIP})
        self.assert_original(source)
        self.assertEqual(seed_path.read_bytes(), authoring)

    def test_hook_rejects_database_outside_job(self):
        result = self.run_hook(self.job.parent / "outside.sqlite")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the disposable QA job", result.stderr)
        self.assertFalse((self.job / "evidence/prepared-fixtures.json").exists())

    def test_request_without_cases_keeps_ppt_inputs_when_the_docx_helper_is_missing(self):
        self.request.write_text(json.dumps({"candidate": CANDIDATE}), encoding="utf-8")
        result = self.run_hook()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gitdoc-pdf helper", result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {*PPT_CASES, DOCX_NATIVE})
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})

    def test_mixed_job_prepares_and_reuses_ppt_and_doc_inputs(self):
        doc_group = "compare.doc-body.macos.native-display — Show the binary DOC comparison."
        selected = [NATIVE, doc_group]
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [*selected, DOCX_BROWSER]}))
        result = self.run_hook()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gitdoc-pdf helper", result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {NATIVE, *DOC_CASES})
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})
        self.assertEqual(receipt["launch_environment"], {"DOCVERS_DB": str(self.database)})
        self.assertEqual(receipt["workspace"]["workspace_name"], self.database.stem)
        self.assert_original(receipt["cases"][NATIVE]["source"])

        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": selected}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_receipt(), receipt)
        with patch("desktop.bridge.inspect_preview", side_effect=AssertionError("unexpected preview conversion")):
            for case_id in DOC_CASES:
                with self.subTest(case=case_id):
                    evidence = receipt["cases"][case_id]
                    actual = bridge.view(**evidence["comparison_request"]["params"])
                    self.assertTrue(actual["doc_comparison"])
                    self.assertTrue(actual["text_only"])
                    self.assertEqual(actual["diff"].splitlines(), evidence["expected_diff_lines"])
                    self.assertEqual(actual["diff_faults"], evidence["expected_faults"])
                    for version in evidence["versions"]:
                        data = bridge.content(evidence["document_id"], version["version_id"])
                        self.assertEqual(data, (self.job / version["path"]).read_bytes())
                        self.assertEqual(sha256(data).hexdigest(), version["sha256"])

    def test_print_retry_completes_shared_receipt_and_retains_prepared_cases(self):
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [NATIVE]}), encoding="utf-8")
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        previous = self.read_receipt()
        previous["launch_environment"] = {"DOCVERS_DB": str(self.database), "GITDOC_RENDER_TRACE": "render.jsonl"}
        previous["cases"].update({
            DOCX_NATIVE: {"fixtures": []},
            HWP_PAGE_COUNT: {"pages": 2},
            PRINT_CASE: {
                "hwp-output": {"pages": 8},
                "controls-and-cancel": {"start_page": 4},
                "errors": {"request": "/preview/6.png?print=1",
                           "safari_console_action": "inputs/print-page-six-failure.js"},
            },
        })
        manifest = self.job / "evidence/prepared-fixtures.json"
        manifest.write_text(json.dumps(previous), encoding="utf-8")
        self.request.write_text(json.dumps({
            "candidate_sha": CANDIDATE,
            "case_ids": [DOCX_NATIVE, f"{HWP_PAGE_COUNT}: Print both pages.",
                         {"id": f"{PRINT_CASE}.errors — Retry the page-six error."}],
        }), encoding="utf-8")

        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(receipt["launch_env"], previous["launch_env"])
        self.assertEqual(receipt["launch_environment"], previous["launch_environment"])
        errors = f"{PRINT_CASE}.errors"
        self.assertEqual(set(receipt["cases"]), {*previous["cases"], PENDING_CONTROLS, errors})
        for case, evidence in previous["cases"].items():
            self.assertEqual(receipt["cases"][case], evidence)
        pending = receipt["cases"][PENDING_CONTROLS]
        self.assertEqual(pending["controls-and-cancel"], previous["cases"][PRINT_CASE]["controls-and-cancel"])
        self.assertEqual(pending["errors"], receipt["cases"][errors])
        self.assertIn("6쪽", pending["errors"]["expected_message"])
        script = self.job / pending["errors"]["safari_console_action"]
        self.assertIn('"/preview/6.png?print=1"', script.read_text(encoding="utf-8"))
        download_script = self.job / "inputs/print-original-size-failure.js"
        self.assertIn('"/preview/export.pdf?print=1&download=1"', download_script.read_text(encoding="utf-8"))

        published = manifest.stat().st_mtime_ns
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_receipt(), receipt)
        self.assertEqual(manifest.stat().st_mtime_ns, published)

        for action in (script, download_script):
            action.unlink()
            result = self.run_hook()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(action.is_file())
            self.assertEqual(self.read_receipt(), receipt)

    def test_guest_hook_prepares_only_the_requested_print_fixtures(self):
        first, second = (f"{PRINT_CASE}.{name}" for name in ("pdf-output", "xlsx-output"))
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [first]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        initial = self.read_receipt()
        self.assertEqual(set(initial["cases"]), {PRINT_CASE, PENDING_CONTROLS, first})
        self.assertEqual(initial["launch_env"], {})
        self.assertEqual(set(initial["cases"][PRINT_CASE]), {"pdf-output"})

        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [second]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {PRINT_CASE, PENDING_CONTROLS, first, second})
        self.assertEqual(receipt["cases"][first], initial["cases"][first])
        self.assertEqual(receipt["cases"][second]["range"], "A1:H40")
        for case in (first, second):
            prepared = receipt["cases"][case]
            expected = prepared["paper_expectations"]
            self.assertIn("recorded in Safari's print dialog", expected["system_print"]["expected"])
            self.assertIn("with the source print layout", expected["original_size_pdf"]["expected"])
            self.assertEqual(set(expected["system_print"]), {"expected"})
            for output in expected.values():
                self.assertTrue(any(output["expected"] in step for step in prepared["steps"]))
                for field in output.keys() - {"expected"}:
                    self.assertNotIn(field, prepared)
        pdf = receipt["cases"][first]["paper_expectations"]["original_size_pdf"]
        self.assertEqual(pdf["default_size_pt"], [480, 700])
        self.assertEqual(pdf["page_6_size_pt"], [700, 480])
        self.assertEqual(pdf["frame_inset_pt"], 12)
        xlsx = receipt["cases"][second]["paper_expectations"]["original_size_pdf"]
        self.assertEqual(xlsx["paper"], "A4 landscape")
        self.assertEqual(xlsx["margin_mm"], 15)
        with store.database(readonly=True) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 4)

    @unittest.skipUnless(os.environ.get("DOCVERS_RHWP"), "Set DOCVERS_RHWP to the candidate HWP converter")
    def test_print_controls_retry_adds_long_korean_hwp_to_an_existing_receipt(self):
        pdf, controls = (f"{PRINT_CASE}.{name}" for name in ("pdf-output", "controls-and-cancel"))
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [pdf]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        previous = self.read_receipt()
        pdf_evidence = previous["cases"][pdf]
        legacy_controls = {"route": pdf_evidence["b"], "viewport_widths": [1280, 375, 390], "start_page": 4}
        previous["cases"][PRINT_CASE]["controls-and-cancel"] = legacy_controls
        previous["cases"][controls] = legacy_controls
        manifest = self.job / "evidence/prepared-fixtures.json"
        manifest.write_text(json.dumps(previous), encoding="utf-8")

        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [controls]}))
        result = self.run_hook(rhwp=os.environ["DOCVERS_RHWP"])
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        case = receipt["cases"][controls]
        hwp = case["narrow_hwp"]
        self.assertEqual(hwp["viewport"], {"width": 640, "height": 420})
        self.assertGreaterEqual(len([char for char in hwp["title"] if "가" <= char <= "힣"]), 40)
        self.assertEqual(hwp["filenames"], [f"{hwp['title']} {label}.hwp" for label in ("원본", "수정본")])
        self.assertEqual(receipt["cases"][PENDING_CONTROLS]["controls-and-cancel"], case)
        self.assertEqual(receipt["cases"][pdf], pdf_evidence)
        self.assertEqual(receipt["launch_env"], {})

        compare = urlsplit(hwp["compare"])
        document = int(compare.path.split("/")[-2])
        ids = [parse_qs(urlsplit(hwp[side]).query)["version"][0] for side in ("a", "b")]
        self.assertEqual(parse_qs(compare.query), {"base": ids[:1], "target": ids[1:]})
        with store.database(readonly=True) as db:
            self.assertEqual(store.find_document(db, document)["title"], hwp["title"])
            for version, filename, path in zip(ids, hwp["filenames"], hwp["files"], strict=True):
                stored = store.find_version(db, document, int(version), "filename, extension, content")
                self.assertEqual(stored["filename"], filename)
                self.assertEqual(stored["extension"], "hwp")
                self.assertEqual(stored["content"], (self.job / path).read_bytes())

        published = manifest.stat().st_mtime_ns
        result = self.run_hook(rhwp=os.environ["DOCVERS_RHWP"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(manifest.stat().st_mtime_ns, published)

    @unittest.skipUnless(os.environ.get("DOCVERS_RHWP"), "Set DOCVERS_RHWP to the candidate HWP converter")
    def test_guest_hook_prepares_print_routes_in_the_ppt_and_doc_workspace(self):
        self.request.write_text(json.dumps({
            "candidate": CANDIDATE, "cases": [NATIVE, "compare.doc-body", PRINT_CASE],
        }), encoding="utf-8")
        result = self.run_hook(rhwp=os.environ["DOCVERS_RHWP"])
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {NATIVE, *DOC_CASES, PRINT_CASE, PENDING_CONTROLS, *ALL_PRINT_CASES})
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})
        self.assertEqual(receipt["launch_environment"]["DOCVERS_DB"], str(self.database))
        printing = receipt["cases"][PRINT_CASE]
        self.assertEqual(printing["pdf-output"]["pages"], 8)
        self.assertEqual(printing["hwp-output"]["pages"], 8)
        self.assertEqual(printing["xlsx-output"]["range"], "A1:H40")
        self.assertEqual(printing["xlsx-output"]["break_after_row"], 20)
        table = receipt["cases"][HWP_PAGE_COUNT]
        self.assertEqual(table["pages"], 2)
        for hwp in (printing["hwp-output"], table):
            self.assertNotIn("paper", hwp)
            self.assertNotIn("paper", hwp["paper_expectations"]["system_print"])
            self.assertEqual(hwp["paper_expectations"]["original_size_pdf"]["paper"], "A4 portrait")
        comparison = receipt["cases"][f"{PRINT_CASE}.compare-version"]
        self.assertEqual(set(comparison["paper_expectations"]), {"system_print", "original_size_pdf"})

        for output, extension in (("pdf-output", "pdf"), ("hwp-output", "hwp"), ("xlsx-output", "xlsx")):
            case = printing[output]
            compare = urlsplit(case["compare"])
            ids = [parse_qs(urlsplit(case[side]).query)["version"][0] for side in ("a", "b")]
            self.assertEqual(parse_qs(compare.query), {"base": ids[:1], "target": ids[1:]})
            document = int(compare.path.split("/")[-2])
            with store.database(readonly=True) as db:
                for version, path in zip(ids, case["files"], strict=True):
                    stored = store.find_version(db, document, int(version), "content, extension")
                    self.assertEqual(stored["extension"], extension)
                    self.assertEqual(stored["content"], (self.job / path).read_bytes())

    def test_hook_rejects_a_request_without_supported_cases(self):
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": ["web.viewer.printing", "other-case"]}),
                                encoding="utf-8")
        result = self.run_hook()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no supported VM cases", result.stderr)
        self.assertFalse((self.job / "evidence/prepared-fixtures.json").exists())

    def test_native_docx_records_staged_layout_and_hangul_reuses_guest_original(self):
        hwpx = "editor.hangul.paragraph-break.hwpx.native"
        helper = self.job / "staged-docx-layout"
        helper.write_bytes(b"synthetic layout helper, must not run during preparation")
        helper.chmod(0o700)
        with open_package(hangul_package([("0", [("0", None)])])) as blank:
            seed = rewrite_package(blank, {}, additions={"Contents/content.hpf": b"<package/>"})
        data = mixed_hwpx(seed)
        store.initialize()
        with store.database(write=True) as db:
            from gitdoc.application.use_cases.revisions import register_initial

            upload = prepare_upload("guest.hwpx", data)
            self.assertEqual(upload[5].splitlines(), list(HANGUL_ORIGINAL))
            document, version = register_initial(store.SQLiteRevisions(db), "VM IME HWPX", upload)
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [
            f"{DOCX_NATIVE} | failed_step: Compare at 100%.",
            f"{hwpx} | failed_step: Save after Shift+Enter.",
        ]}))
        result = self.run_hook(docx_layout=helper)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {DOCX_NATIVE, hwpx})
        self.assertEqual(receipt["launch_env"], {})
        docx = receipt["cases"][DOCX_NATIVE]
        self.assertEqual(receipt["launch_environment"]["DOCVERS_DOCX_LAYOUT"], str(helper))
        self.assertEqual(docx["docx_layout_helper"], {
            "path": str(helper), "sha256": sha256(helper.read_bytes()).hexdigest(),
        })
        self.assertEqual(docx["expected"]["line_reflow_zoom_percent"], [100, 50, 100])
        for pair in docx["comparisons"].values():
            for fixture in pair["fixtures"]:
                content = bridge.content(pair["document_id"], fixture["version_id"])
                self.assertEqual(content, (self.job / fixture["path"]).read_bytes())
                self.assertEqual(sha256(content).hexdigest(), fixture["sha256"])
        hangul = receipt["cases"][hwpx]
        self.assertEqual(hangul["ime_roundtrip"]["saved_extracted_lines"], [
            "Upper guard 012", "가A12", "한mixed 한글", "Z89", "Lower guard 890", "가A12 mixed 한글 Z89",
        ])
        source = hangul["source"]
        self.assertEqual(source["provenance"], {"kind": "scratch-initial-version"})
        self.assertEqual(hangul["ime_roundtrip"]["saved_body_paragraph_count"], 5)
        self.assertEqual(hangul["ime_roundtrip"]["committed_text"], "한")
        self.assertEqual((source["document_id"], source["initial_version_id"]), (document, version))
        self.assert_original(source)
        self.assert_head(source, 1, version)
        self.assertEqual(self.run_hook().returncode, 0)
        self.assertEqual(receipt, self.read_receipt())

    def test_hangul_resume_preserves_other_formats_and_passed_evidence(self):
        doc = next(iter(DOC_CASES))
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [NATIVE, doc]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        manifest = self.job / "evidence/prepared-fixtures.json"
        fixture = {"path": "inputs/hangul-paragraph-break/pending.hwp"}
        receipt["cases"].update({
            SOFT_BREAK: {"status": "passed", "fixtures": [fixture], "evidence": ["soft-break.json"]},
            FRAMES: {"fixtures": [fixture], "evidence": ["protected-pages.json"],
                     "actions": ["Wait for the Metal presentation producer."],
                     "presentation_trace": {"status": "unavailable"}},
            CONVERTER: {"fixtures": [fixture], "evidence": ["roundtrip.json"]},
        })
        receipt["launch_environment"]["DOCVERS_RHWP"] = str(self.job / "artifacts/rhwp")
        manifest.write_text(json.dumps(receipt), encoding="utf-8")
        self.request.write_text(json.dumps({"candidate_sha": CANDIDATE, "case_ids": [
            f"{SOFT_BREAK} — keep prior evidence", f"{FRAMES}: inspect protected pages",
            {"case_id": CONVERTER}, "CI release-catalog — confirm dependency boundaries",
        ]}), encoding="utf-8")
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = self.read_receipt()
        frames = updated["cases"][FRAMES]
        converter = updated["cases"][CONVERTER]
        self.assertNotIn("presentation_trace", frames)
        self.assertIn("protected-pages.json", frames["resume_actions"][0])
        self.assertIn("guest render latency", frames["resume_actions"][0])
        self.assertNotIn("frame-prerequisite", " ".join(frames["resume_actions"]))
        self.assertIn("converter-restart", converter["resume_actions"][0])
        self.assertIn("--sha256 RECORDED_SHA256", converter["resume_actions"][1])
        del receipt["cases"][FRAMES]["presentation_trace"]
        receipt["cases"][FRAMES].update(resume_actions=frames["resume_actions"], actions=frames["actions"])
        receipt["cases"][CONVERTER]["resume_actions"] = converter["resume_actions"]
        self.assertEqual(updated, receipt)

        published = manifest.stat().st_mtime_ns
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_receipt(), receipt)
        self.assertEqual(manifest.stat().st_mtime_ns, published)

    @unittest.skipUnless(os.environ.get("DOCVERS_RHWP"), "Set DOCVERS_RHWP to the candidate helper")
    def test_mixed_job_prepares_hangul_originals_with_ppt_and_doc(self):
        doc = next(iter(DOC_CASES))
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [NATIVE, doc, INPUT]}))
        result = self.run_hook(rhwp=os.environ["DOCVERS_RHWP"])
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {NATIVE, doc, INPUT})
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})
        self.assertEqual(receipt["launch_environment"], {
            "DOCVERS_DB": str(self.database),
            "DOCVERS_RHWP": str(Path(os.environ["DOCVERS_RHWP"]).resolve()),
            "GITDOC_RENDER_TRACE": str(self.job / "evidence/render.jsonl"),
        })
        self.assertEqual(receipt["workspace"]["workspace_name"], self.database.stem)
        fixtures = receipt["cases"][INPUT]["fixtures"]
        self.assertCountEqual([fixture["format"] for fixture in fixtures], ["hwp", "hwpx"])
        for fixture in fixtures:
            source = dict(fixture, initial_version_id=fixture["base_version_id"])
            self.assertEqual(fixture["page_count"], 1)
            self.assert_original(source)
            self.assert_head(source, 1, source["initial_version_id"])

    def test_guest_hook_registers_staged_hangul_original_and_reuses_receipt(self):
        hwpx = "editor.hangul.paragraph-break.hwpx.native"
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "case_ids": [hwpx]}), encoding="utf-8")
        with open_package(hangul_package([("0", [("0", None)])])) as package:
            blank = rewrite_package(package, {}, additions={"Contents/content.hpf": b"<package/>"})
        fixture = self.job / "inputs/hangul-paragraph-break/paragraph-break.hwpx"
        fixture.parent.mkdir(parents=True)
        fixture.write_bytes(mixed_hwpx(blank))

        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual((receipt["candidate"], receipt["status"], receipt["launch_env"]), (CANDIDATE, "prepared", {}))
        self.assertEqual(set(receipt["cases"]), {hwpx})
        case = receipt["cases"][hwpx]
        self.assertEqual(case["source"]["provenance"], {"kind": "staged-job-fixture"})
        self.assert_original(case["source"])
        self.assert_head(case["source"], 1, case["source"]["initial_version_id"])
        self.assertEqual(case["expected"]["diff_rows"], ["-가A12 mixed 한글 Z89", "+가A12 mixed 한글", "+Z89"])
        self.assertEqual(case["expected"]["saved_body_paragraph_count"], 4)
        self.assertEqual(self.run_hook().returncode, 0)
        self.assertEqual(receipt, self.read_receipt())

    def test_doc_save_prepares_native_input_and_keeps_it_when_controls_need_soffice(self):
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [DOC_SAVE_GROUP]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(receipt["launch_env"], {DOC_SAVE_ENV: "1"})
        self.assertEqual(receipt["launch_environment"], {
            DOC_SAVE_ENV: "1", "DOCVERS_DB": str(self.database),
            "GITDOC_RENDER_TRACE": str(self.job / "evidence/render.jsonl"),
        })
        cases = receipt["cases"]
        self.assertEqual(set(cases), {DOC_SAVE_ROUNDTRIP, DOC_SAVE_EXCLUDED})
        excluded = cases[DOC_SAVE_EXCLUDED]
        self.assertEqual(excluded["status"], "blocked")
        self.assertEqual(excluded["preflight"]["stage"], "find-soffice")
        self.assertEqual(excluded["runner"], EXCLUDED_RUNNER)
        self.assertEqual(set(excluded["sources"]), {SHARED_SECTOR})
        runner = subprocess.run(
            [sys.executable, "-B", str(ROOT / EXCLUDED_RUNNER["script"]), str(self.job),
             self.request.name, DOC_SAVE_EXCLUDED],
            check=False, capture_output=True, text=True,
        )
        self.assertEqual(runner.returncode, 1, runner.stderr)
        evidence = json.loads(runner.stdout)
        self.assertEqual((evidence["case_id"], evidence["status"], evidence["stage"]),
                         (DOC_SAVE_EXCLUDED, "blocked", "check-prepared-inputs"))
        self.assertEqual(evidence["preflight"], excluded["preflight"])
        shared = excluded["sources"][SHARED_SECTOR]
        self.assert_original(shared)
        self.assert_head(shared, 1, shared["initial_version_id"])
        native = cases[DOC_SAVE_ROUNDTRIP]
        source = native["source"]
        doc, base = source["document_id"], source["initial_version_id"]
        self.assert_original(source)
        self.assert_head(source, 1, base)

        with patch.dict(os.environ, {DOC_SAVE_ENV: "1"}), patch(
            "subprocess.Popen", side_effect=AssertionError("Unexpected child process")
        ):
            view = bridge.view(doc, [base])
            self.assertTrue(view["doc_body_editable"])
            self.assertIn("둘째 ALPHA 문단", view["doc_body"])
            with self.assertRaisesRegex(ValueError, "같은 길이"):
                bridge.save_doc_body(doc, "main", base, view["doc_body"].replace("ALPHA", "ALPHABET"))
            self.assert_head(source, 1, base)
            saved = bridge.save_doc_body(doc, "main", base, native["expected_saved_body"])["id"]
            self.assertEqual(bridge.view(doc, [saved])["doc_body"], native["expected_saved_body"])
        self.assertEqual(sha256(bridge.content(doc, saved)).hexdigest(), native["expected_saved_sha256"])
        self.assert_original(source)
        self.assert_head(source, 2, saved)
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [DOC_SAVE_ROUNDTRIP]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_receipt(), receipt)

    def test_guest_hook_prepares_only_requested_odt_actions_and_reuses_the_body(self):
        open_case, input_case, reopen_case = ODT_CASES
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "case_ids": [
            f"{input_case} — Attempt typing in the read-only body.",
        ]}), encoding="utf-8")
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        first = self.read_receipt()
        self.assertEqual(set(first["cases"]), {input_case})
        self.assertEqual(first["cases"][input_case]["input_text"], "QA-READONLY-431")

        self.request.write_text(json.dumps({"candidate_sha": CANDIDATE, "cases": [
            {"id": open_case}, {"case_id": input_case}, f"{reopen_case}: Reopen the same file.",
        ]}), encoding="utf-8")
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual((receipt["candidate"], receipt["status"]), (CANDIDATE, "prepared"))
        self.assertEqual(set(receipt["cases"]), set(ODT_CASES))
        self.assertEqual(receipt["cases"][input_case], first["cases"][input_case])
        self.assertEqual(receipt["launch_env"], {})
        self.assertEqual(receipt["launch_environment"], {
            "DOCVERS_DB": str(self.database), "GITDOC_RENDER_TRACE": str(self.job / "evidence/render.jsonl"),
        })
        source = receipt["cases"][open_case]["source"]
        data = (self.job / source["path"]).read_bytes()
        self.assertEqual(data, (self.job / source["baseline_path"]).read_bytes())
        self.assertEqual(sha256(data).hexdigest(), source["sha256"])
        self.assertEqual(odt_body_paragraphs(data), ["첫 문단", "둘째 문단"])
        for evidence in receipt["cases"].values():
            self.assertEqual(evidence["source"], source)
            self.assertEqual(evidence["expected_converter_calls"], 0)
        with store.database(readonly=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 0)

    def test_guest_hook_shares_a_receipt_for_odt_and_print_and_preserves_passed_cases(self):
        open_case, _, reopen_case = ODT_CASES
        print_case = f"{PRINT_CASE}.pdf-output"
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [open_case, print_case]}),
                                encoding="utf-8")
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        first = self.read_receipt()
        self.assertEqual(set(first["cases"]), {open_case, PRINT_CASE, PENDING_CONTROLS, print_case})
        original = first["cases"][print_case]["paper_expectations"]["original_size_pdf"]
        self.assertEqual(original["page_6_size_pt"], [700, 480])
        self.assertEqual(first["launch_environment"], {
            "DOCVERS_DB": str(self.database), "GITDOC_RENDER_TRACE": str(self.job / "evidence/render.jsonl"),
        })

        first["cases"][open_case].update(status="passed", evidence=["open.png"])
        manifest = self.job / "evidence/prepared-fixtures.json"
        manifest.write_text(json.dumps(first), encoding="utf-8")
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [open_case, reopen_case, print_case]}),
                                encoding="utf-8")
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        reopened = receipt["cases"][reopen_case]
        self.assertEqual(reopened["source"], first["cases"][open_case]["source"])
        self.assertEqual(reopened["expected_converter_calls"], 0)
        self.assertEqual(receipt, dict(first, cases={**first["cases"], reopen_case: reopened}))

    def test_mixed_doc_save_and_odt_preview_share_a_workspace_and_launch_environment(self):
        open_case = next(iter(ODT_CASES))
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [open_case, DOC_SAVE_ROUNDTRIP]}))
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.read_receipt()
        self.assertEqual(set(receipt["cases"]), {open_case, DOC_SAVE_ROUNDTRIP})
        environment = receipt["launch_environment"]
        trace = self.job / "evidence/render.jsonl"
        self.assertEqual(environment, {
            DOC_SAVE_ENV: "1", "DOCVERS_DB": str(self.database), "GITDOC_RENDER_TRACE": str(trace),
        })
        odt = receipt["cases"][open_case]
        path = self.job / odt["source"]["path"]
        doc = receipt["cases"][DOC_SAVE_ROUNDTRIP]["source"]

        with patch.dict(os.environ, environment), patch(
            "subprocess.Popen", side_effect=AssertionError("Unexpected child process")
        ), patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")):
            odt_doc = bridge.register(str(path), "Synthetic ODT preview")
            base = bridge.detail(odt_doc)["branch"]["head_id"]
            self.assertTrue(bridge.view(doc["document_id"], [doc["initial_version_id"]])["doc_body_editable"])
            for _ in range(2):
                view = bridge.view(odt_doc, [base])
                self.assertEqual(view["odt_body"], odt["expected_paragraphs"])
                self.assertEqual(view["pages"], 0)
                self.assertEqual(bridge.content(odt_doc, base), path.read_bytes())
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), odt["source"]["sha256"])
        events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        opens = [event for event in events if event["name"] == "odt_body_open"]
        self.assertEqual(len(opens), 2)
        self.assertTrue(all(event["ok"] and event["supported"] for event in opens))
        self.assertNotIn("office_converter_called", {event["name"] for event in events})


class OfficeReaderPreparationTest(unittest.TestCase):
    def test_reader_requests_select_only_reader_cases(self):
        described = [f"{case} · 문서함 → 문서 등록" for case in READER_CASES]
        requested = requested_cases({"cases": described})
        self.assertEqual(reader_cases(requested), list(READER_CASES))
        self.assertEqual(select_cases(requested), (set(), {}, [], [], [], {}, set(), set()))
        self.assertEqual(reader_cases(None), [])
        with self.assertRaisesRegex(ValueError, "no supported VM cases"):
            select_cases(requested_cases({"cases": ["other-case"]}))

    def test_reader_and_hangul_enter_requests_select_independently(self):
        requested = requested_cases({"cases": [f"{READER_ORDER} · 문서함 → 문서 등록", f"{FRAMES} · 한글 Enter"]})
        self.assertEqual(reader_cases(requested), [READER_ORDER])
        self.assertEqual(select_cases(requested), (set(), {}, [], [], [], {}, {FRAMES}, set()))
        enter_only = requested_cases({"cases": [FRAMES]})
        self.assertEqual(reader_cases(enter_only), [])
        self.assertEqual(select_cases(enter_only), (set(), {}, [], [], [], {}, {FRAMES}, set()))

    def test_reader_fixtures_reach_their_product_readers(self):
        import office_readers
        from gitdoc.adapters.documents import native_doc_body

        self.assertEqual(native_doc_body.read_body(office_readers.synthetic_doc()), office_readers.DOC_BODY)
        with self.assertRaisesRegex(ValueError, office_readers.BODY_ERROR):
            native_doc_body.read_body(office_readers.synthetic_doc(damaged=True))
        self.assertEqual(odt_body_paragraphs(office_readers.synthetic_odt()), office_readers.ODT_PARAGRAPHS)
        with TemporaryDirectory(prefix="gitdoc-reader-cases-") as temporary:
            job = Path(temporary).resolve()
            fixtures = job / "inputs"
            fixtures.mkdir()
            cases = office_readers.prepare_cases(job, fixtures, {READER_ORDER, UNSUPPORTED})
        self.assertEqual(cases[READER_ORDER]["expected"], {"body": office_readers.DOC_BODY,
                                                           "label": "DOC 본문 · 읽기 전용"})
        self.assertEqual([Path(fixture["path"]).name for fixture in cases[UNSUPPORTED]["fixtures"]],
                         [*office_readers.INVALID_NAMES, "damaged.doc", "valid.doc"])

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
                    document_id = mixed["cases"][case]["document_id"]
                    for fixture in mixed["cases"][case]["versions"]:
                        stored, = store.find_version(connection, document_id, fixture["version_id"], "content")
                        self.assertEqual((job / fixture["path"]).read_bytes(), stored)
                self.assertEqual(connection.execute("SELECT count(*) FROM versions").fetchone(), (4,))

            # A pending Hangul Enter case resumes in the same job while new reader inputs are prepared.
            manifest = job / "evidence/prepared-fixtures.json"
            pending = {"fixtures": [{"path": "inputs/hangul-paragraph-break/pending.hwp"}]}
            del mixed["cases"][UNSUPPORTED]
            mixed["cases"][FRAMES] = pending
            manifest.write_text(json.dumps(mixed), encoding="utf-8")
            resumed = prepare([f"{UNSUPPORTED} · 문서함 → 문서 등록", f"{FRAMES} — Resume Return coverage"])["cases"]
            self.assertEqual(resumed[UNSUPPORTED], cases[UNSUPPORTED])
            self.assertEqual(resumed[FRAMES]["fixtures"], pending["fixtures"])
            self.assertTrue(resumed[FRAMES]["resume_actions"])


class DocxPreparationTest(unittest.TestCase):
    def selected(self, **request):
        return select_cases(requested_cases(request))

    def test_case_ids_and_recipe_aliases(self):
        both = {DOCX_NATIVE: DOCX_NATIVE, DOCX_BROWSER: DOCX_BROWSER}
        self.assertEqual(self.selected(case_ids=[DOCX_NATIVE, DOCX_BROWSER]), (set(), both, [], [], [], {}, set(), set()))
        self.assertEqual(self.selected(), (set(PPT_CASES), both, [], [], [], {}, set(), ALL_PRINT_CASES))
        alias = "docx.compare.insert-reflow.browser-gui"
        self.assertEqual(self.selected(cases=[{"case_id": alias}, {"id": "other-case"}]),
                         (set(), {alias: DOCX_BROWSER}, [], [], [], {}, set(), set()))

    def test_print_subcases_select_only_the_requested_recipes(self):
        compare = f"{PRINT_CASE}.compare-version"
        self.assertEqual(self.selected(cases=[f"{HWP_PAGE_COUNT}: Print both pages.",
                                              f"{compare} | failed_step: Print version B."]),
                         (set(), {}, [], [], [], {}, set(), {HWP_PAGE_COUNT, compare}))
        self.assertEqual(self.selected(cases=[DOCX_NATIVE, PRINT_CASE]),
                         (set(), {DOCX_NATIVE: DOCX_NATIVE}, [], [], [], {}, set(), ALL_PRINT_CASES))

    def test_print_acceptance_retry_without_case_ids(self):
        retry = ("Complete the actual behaviors still unverified in this candidate's acceptance plan. "
                 "Use existing passing evidence and the recorded local error to determine the remaining scope.")
        self.assertEqual(self.selected(cases=[retry]), (set(), {}, [], [], [], {}, set(), ALL_PRINT_CASES))
        compare = f"{PRINT_CASE}.compare-version"
        self.assertEqual(self.selected(cases=[retry, compare]), (set(), {}, [], [], [], {}, set(), {compare}))

    def test_described_cases_use_case_ids(self):
        self.assertEqual(self.selected(required=True, cases=[
            f"{DOCX_NATIVE}: Seed the DOCX pairs.",
            f"{DOCX_BROWSER}: Verify the browser comparison.",
            f"{NATIVE}: Seed the PPT deck.",
            f"other-case: See also {ROUNDTRIP}.",
        ]), ({NATIVE}, {DOCX_NATIVE: DOCX_NATIVE, DOCX_BROWSER: DOCX_BROWSER}, [], [], [], {}, set(), set()))

    def test_hangul_retry_details_and_grouped_case_ids(self):
        hwpx, hwp = (case for case in HANGUL_CASES if case.endswith(".native"))
        self.assertEqual(self.selected(cases=[f"{hwp}, {hwpx}: Reopen both originals."]),
                         (set(), {}, [], [], [hwpx, hwp], {}, set(), set()))
        self.assertEqual(self.selected(cases=[f"{hwp} | failed_step: Compare after saving."]),
                         (set(), {}, [], [], [hwp], {}, set(), set()))
        self.assertEqual(self.selected(cases=[f"{hwp}, {hwpx} · Reopen both originals."]),
                         (set(), {}, [], [], [hwpx, hwp], {}, set(), set()))
        self.assertEqual(self.selected(cases=[f"{hwp}, {FRAMES} | failed_step: Compare protected pages."]),
                         (set(), {}, [], [], [hwp], {}, {FRAMES}, set()))

    def test_grouped_reader_and_docx_retry_selects_both(self):
        reader = READER_CASES[0]
        requested = requested_cases({"cases": [f"{reader}, {DOCX_NATIVE} · 문서함 → 문서 등록"]})
        self.assertEqual(requested, {reader, DOCX_NATIVE})
        self.assertEqual(reader_cases(requested), [reader])
        self.assertEqual(select_cases(requested), (set(), {DOCX_NATIVE: DOCX_NATIVE}, [], [], [], {}, set(), set()))

    def test_hangul_retry_request_selects_only_the_two_native_recipes(self):
        native = ["editor.hangul.paragraph-break.hwpx.native", "editor.hangul.paragraph-break.hwp.native"]
        self.assertEqual(self.selected(cases=[f"{case}: Missing synthetic original" for case in native]),
                         (set(), {}, [], [], native, {}, set(), set()))

    def test_hwp_cli_retry_selects_its_case_without_native_actions(self):
        case = HWP_CLI_EXTRACTION
        self.assertEqual(self.selected(cases=[f"{case} — Retry HWP conversion and extraction."]),
                         (set(), {}, [], [], [case], {}, set(), set()))

    def test_hangul_and_styled_odt_select_together(self):
        hangul = "editor.hangul.paragraph-break.hwpx.native"
        styled = {AUDIT_CASE: (CONVERTER_AUDIT,)}
        self.assertEqual(self.selected(cases=[hangul, AUDIT_CASE]), (set(), {}, [], [], [hangul], styled, set(), set()))
        self.assertEqual(self.selected(cases=[hangul, AUDIT_CASE, FRAMES]),
                         (set(), {}, [], [], [hangul], styled, {FRAMES}, set()))

    def test_hangul_shift_return_and_enter_recipes_select_independently(self):
        native = "editor.hangul.paragraph-break.hwpx.native"
        self.assertEqual(self.selected(cases=[native, f"{FRAMES} — Return frame coverage"]),
                         (set(), {}, [], [], [native], {}, {FRAMES}, set()))

    def test_mixed_request_expands_doc_group_alongside_docx_alias(self):
        repeated = "compare.doc-body.native.repeated-paragraph"
        damaged = "compare.doc-body.native.damaged-target"
        alias = "docx.compare.insert-reflow.browser-gui"
        group_request = "compare.doc-body.macos.native-display — Show the binary DOC comparison."
        self.assertEqual(self.selected(cases=[alias, group_request]),
                         (set(), {alias: DOCX_BROWSER}, [repeated, damaged], [], [], {}, set(), set()))
        self.assertEqual(self.selected(cases=[alias, group_request, {"id": damaged}]),
                         (set(), {alias: DOCX_BROWSER}, [damaged], [], [], {}, set(), set()))

    def test_hangul_verification_handoff_uses_only_fixture_case_ids(self):
        self.assertEqual(self.selected(cases=[
            *(f"{case} — macOS QA VM 준비: 합성 HWP 및 HWPX" for case in sorted(HANGUL_BREAK_CASES)),
            "CI release-catalog · 기존 작업 152406670376 — Run dependency checks",
            "CI document-objects (core) · 기존 작업 152406808262 — Run editor regressions",
        ]), (set(), {}, [], [], [], {}, HANGUL_BREAK_CASES, set()))

    def test_doc_save_group_and_comparison_select_independently(self):
        self.assertEqual(self.selected(cases=[DOC_SAVE_GROUP]),
                         (set(), {}, [DOC_SAVE_ROUNDTRIP, DOC_SAVE_EXCLUDED], [], [], {}, set(), set()))
        comparison = next(iter(DOC_CASES))
        odt = next(iter(ODT_CASES))
        hangul = "editor.hangul.paragraph-break.hwpx.native"
        self.assertEqual(self.selected(cases=[comparison, DOC_SAVE_GROUP, DOC_SAVE_EXCLUDED, odt, hangul]),
                         (set(), {}, [comparison, DOC_SAVE_EXCLUDED], [odt], [hangul], {}, set(), set()))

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

            native_request = f"{DOCX_NATIVE}: Seed DOCX paragraph insertion and long-line reflow."
            browser_request = f"{DOCX_BROWSER}: Open the same seeded pair in the VM browser."
            first = prepare(native_request)
            native = first["cases"][DOCX_NATIVE]
            self.assertNotIn(DOCX_BROWSER, first["cases"])
            receipt = prepare(native_request, browser_request)
            self.assertEqual(receipt["cases"]["previous-case"], previous_case)
            self.assertEqual(evidence.read_text(encoding="utf-8"), '{"passed":true}\n')
            self.assertEqual(receipt["cases"][DOCX_NATIVE], native)
            self.assertEqual(receipt["launch_env"], {})
            browser = receipt["cases"][DOCX_BROWSER]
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

            mixed = prepare(NATIVE, native_request, browser_request)
            self.assertEqual(mixed["cases"].pop(NATIVE)["status"], "prepared")
            self.assertEqual(mixed, dict(receipt, launch_env={legacy_ppt.ENV: "1"}))


class PrepareOdtTests(unittest.TestCase):
    def setUp(self):
        self.job = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.request = self.job / "product-qa-request.json"
        self.receipt = self.job / "evidence/prepared-fixtures.json"
        self.candidate = "c0574640129ee522cef624a896a56349fecc13f3"
        self.env = dict(os.environ, DOCVERS_DB=str(self.job / "artifacts/ODT QA.sqlite"),
                        GITDOC_VERSION_READER="python")

    def hook(self, cases, *, request_field="case_ids", hook_path=None):
        self.request.write_text(json.dumps({"candidate": self.candidate, request_field: cases}), encoding="utf-8")
        hook_path = hook_path or Path(__file__).with_name("prepare.py").resolve()
        return subprocess.run(
            [sys.executable, "-B", str(hook_path), str(self.job), str(self.request)],
            cwd=self.job, env=self.env, capture_output=True, text=True, timeout=30,
        )

    def prepare(self, cases, **options):
        result = self.hook(cases, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(self.receipt.read_text(encoding="utf-8"))

    def staged_hook(self):
        root = Path(__file__).resolve().parents[2]
        app = self.job / "GitDoc VM QA.app/Contents/Resources/app"
        hook_folder = app / "qa/vm"
        hook_folder.mkdir(parents=True)
        for file in root.glob("*.py"):
            copy2(file, app)
        copytree(root / "src", app / "src", ignore=ignore_patterns("__pycache__"))
        (app / "desktop").mkdir()
        for file in (root / "desktop").glob("*.py"):
            copy2(file, app / "desktop")
        for recipe in (root / "qa/vm").glob("*.py"):
            copy2(recipe, hook_folder)
        return hook_folder / "prepare.py"

    def bridge(self, env, commands):
        result = subprocess.run(
            [sys.executable, "-B", "-c", odt_regression.BRIDGE_WITH_AUDIT],
            input="".join(json.dumps({"op": op, "params": params}) + "\n" for op, params in commands),
            env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stderr), [])
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_resumed_installation_scenarios_round_trip_or_preserve_original(self):
        suite = "editor.odt.styled-roundtrip"
        self.receipt.parent.mkdir()
        previous_evidence = self.receipt.with_name("body.jsonl")
        previous_evidence.write_bytes(b'{"previous_bridge_pass":true}\n')
        receipt = self.prepare(
            [f"{suite}: Prepare styled-linked-image.odt in the isolated VM database.",
             "editor.odt.native-text-save.bridge: Previous bridge pass."],
            request_field="missing_cases", hook_path=self.staged_hook(),
        )
        self.assertEqual(receipt["candidate"], self.candidate)
        self.assertEqual(receipt["status"], "prepared")
        self.assertEqual(receipt["database"], "artifacts/ODT QA.sqlite")
        self.assertTrue((self.job / receipt["database"]).is_file())
        self.assertEqual(previous_evidence.read_bytes(), b'{"previous_bridge_pass":true}\n')
        self.assertEqual(set(receipt["cases"]), {suite})
        self.assertEqual(set(receipt["launch_env"]), {NATIVE_TEXT_QA_FIXTURE})
        self.assertEqual(receipt["render_trace"], "evidence/render.jsonl")
        self.assertEqual(receipt["launch_environment"], {
            "DOCVERS_DB": str(self.job / receipt["database"]),
            "GITDOC_RENDER_TRACE": str(self.job / receipt["render_trace"]),
            **receipt["launch_env"],
        })
        cases = receipt["cases"][suite]
        self.assertEqual(set(cases), {*SCENARIOS, BOOKMARK_NAVIGATION})
        self.assertEqual(len({case["document_id"] for case in cases.values()}), len(cases))
        for name in SCENARIOS:
            with self.subTest(name=name):
                self.check_scenario(name, cases[name], receipt)

    def check_scenario(self, name, case, receipt):
        launch = receipt["launch_env"]
        env = dict(
            self.env,
            DOCVERS_DB=str(self.job / receipt["database"]),
            GITDOC_RENDER_TRACE=str(self.job / receipt["render_trace"]),
            **launch,
        )
        for key in case["unset_environment"]:
            env.pop(key)
        fixture, = case["fixtures"]
        self.assertEqual(fixture["path"], "inputs/styled-linked-image.odt")
        source = (self.job / fixture["path"]).read_bytes()
        self.assertEqual(sha256(source).hexdigest(), fixture["sha256"])
        self.assertEqual(launch[NATIVE_TEXT_QA_FIXTURE], fixture["sha256"])
        self.assertEqual(receipt["render_trace"], case["render_trace"])
        self.assertEqual(case["edit"], SCENARIOS[name])

        doc, base = case["document_id"], case["base_version_id"]
        edit = case["edit"]
        blocks = case["initial_blocks"]
        self.assertEqual([block["text"] for block in blocks],
                         ["합성 문서 제목", ODT_BEFORE, "끝 문단 ", "제목으로 이동"])
        fields = {"operation": NATIVE_TEXT_EDIT}
        if edit["mode"] == "본문 편집":
            fields["changes"] = [{"id": blocks[1]["id"], "text": edit["text"]}]
        else:
            fields.update(find=edit["find"], replacement=edit["replacement"])
        before, edited, history = self.bridge(env, [
            ("edit_contents", {"doc": doc, "version": base}),
            ("edit", {"doc": doc, "branch": "main", "base": base, "fields": fields, "reason": name}),
            ("detail", {"doc": doc}),
        ])
        self.assertEqual(before["result"], blocks)
        versions = history["result"]["versions"]
        self.assertEqual(len(versions), case["expected"]["version_count"])
        self.assertEqual([(row["id"], row["sha256"]) for row in versions if row["id"] == base],
                         [(base, fixture["sha256"])])
        original = self.job / f"{name}-base.odt"
        requests = [("save", {"doc": doc, "version": base, "path": str(original), "format": "odt"})]
        if len(versions) == 2:
            current = edited["result"]["id"]
            saved_version, = [row for row in versions if row["id"] == current]
            self.assertEqual(
                (saved_version["base_id"], saved_version["extension"], saved_version["status"]),
                (base, "odt", "approved"),
            )
            target = self.job / f"{name}-new.odt"
            requests.extend([
                ("edit_contents", {"doc": doc, "version": current}),
                ("save", {"doc": doc, "version": current, "path": str(target), "format": "odt"}),
            ])
            exported, reopened, saved = self.bridge(env, requests)
            self.assertEqual(saved["result"], "odt")
            self.assertEqual(reopened["result"], [blocks[0], dict(blocks[1], text=AFTER), *blocks[2:]])
            # Reuse the product regression's package, bookmark, and image checks.
            regression = odt_regression.OdtNativeTextTests()
            regression.source = source
            regression.check_package(target.read_bytes(), "18")
            with open_package(target.read_bytes()) as package:
                styles = parse_part(package, STYLES)
                number = styles.find(".//style:style[@style:name='NumberStyle']/style:text-properties", NS)
                self.assertEqual(number.get(q("fo:color")), COLOR)
        else:
            self.assertIn(case["expected"]["error_contains"], edited["error"])
            self.assertEqual(history["result"]["branch"]["head_id"], case["expected"]["branch_head_id"])
            exported, = self.bridge(env, requests)
        self.assertEqual(exported["result"], "odt")
        self.assertEqual(original.read_bytes(), source)

    def test_selected_case_uses_same_fixture_with_default_database(self):
        from odt_cases import fixture_data

        del self.env["DOCVERS_DB"]
        case = "editor.odt.styled-roundtrip/unqualified"
        receipt = self.prepare([{"case_id": f"{case}: Check the fixture without the opt-in."}])
        self.assertEqual(receipt["database"], "artifacts/workspace.sqlite")
        selected = receipt["cases"][case]
        self.assertEqual(set(selected), {"unqualified"})
        fixture = selected["unqualified"]["fixtures"][0]
        data = (self.job / fixture["path"]).read_bytes()
        self.assertEqual(data, fixture_data())
        self.assertEqual(receipt["launch_env"], {})
        self.assertNotIn(NATIVE_TEXT_QA_FIXTURE, receipt["launch_environment"])
        self.assertEqual(selected["unqualified"]["unset_environment"], [NATIVE_TEXT_QA_FIXTURE])

    def test_styled_and_plain_body_cases_share_a_resumable_workspace(self):
        styled = "editor.odt.styled-roundtrip/body-edit"
        plain = next(iter(ODT_CASES))
        first = self.prepare([styled])
        receipt = self.prepare([styled, plain], request_field="missing_cases")
        self.assertEqual(set(receipt["cases"]), {styled, plain})
        self.assertEqual(receipt["cases"][styled], first["cases"][styled])
        self.assertEqual(receipt["launch_environment"], first["launch_environment"])
        self.assertEqual(receipt["workspace"], first["workspace"])
        body = receipt["cases"][plain]
        env = {**self.env, **receipt["launch_environment"]}
        registered, = self.bridge(env, [
            ("register", {"file": str(self.job / body["source"]["path"]), "title": "Synthetic plain ODT"}),
        ])
        doc = registered["result"]
        detail, = self.bridge(env, [("detail", {"doc": doc})])
        view, = self.bridge(env, [("view", {"doc": doc, "ids": [detail["result"]["branch"]["head_id"]]})])
        self.assertEqual(view["result"]["odt_body"], body["expected_paragraphs"])
        self.assertEqual(view["result"]["pages"], 0)
        self.check_scenario("body-edit", receipt["cases"][styled]["body-edit"], receipt)

    def test_bookmark_navigation_seeds_two_versions_independently_of_body_edit(self):
        bookmark_id = f"{CASE}.macos-gui/{BOOKMARK_NAVIGATION}"
        body_id = f"{CASE}.macos-gui/body-edit"
        cases = self.prepare([bookmark_id, body_id])["cases"]
        bookmark = cases[bookmark_id][BOOKMARK_NAVIGATION]
        body = cases[body_id]["body-edit"]
        self.assertNotEqual(bookmark["document_id"], body["document_id"])
        self.assertNotIn("saved_version_id", body)
        self.assertTrue(any("버튼을 누른 채 8" in action for action in body["actions"]))
        self.assertTrue(any("스크롤이 멈춘 뒤에도" in action for action in bookmark["actions"]))
        detail, = self.bridge(self.env, [("detail", {"doc": bookmark["document_id"]})])
        self.assertEqual([version["id"] for version in detail["result"]["versions"]],
                         [bookmark["saved_version_id"], bookmark["base_version_id"]])

    def test_converter_audit_resume_prepares_both_versions_without_rendering(self):
        case_id = AUDIT_CASE
        hook = self.staged_hook()
        receipt = self.prepare([f"{case_id}: Audit only the open and saved version reopen."],
                               request_field="missing_cases", hook_path=hook)
        self.assertEqual(set(receipt["cases"]), {case_id})
        selected = receipt["cases"][case_id]
        self.assertEqual(set(selected), {CONVERTER_AUDIT})
        case = selected[CONVERTER_AUDIT]
        self.assertEqual(case["audit_scope"]["case_id"], case_id)
        self.assertEqual(case["audit_scope"]["collection"], "one_case_per_lease")
        self.assertEqual(case["positive_control_cases"],
                         [f"{case_id}/{DOCX_CONTROL}", f"{case_id}/{SERVICE_CONTROL}"])
        self.assertEqual(case["service_positive_control_required"], f"{case_id}/{SERVICE_CONTROL}")
        self.assertEqual(case["service_recipe"]["receipt"], "evidence/odt-service-access.json")
        verify_argv = case["service_recipe"]["verify_argv"]
        self.assertEqual(verify_argv, [sys.executable, "-B", str(hook.with_name("odt_service_evidence.py")), str(self.job)])
        verification = subprocess.run(verify_argv, cwd=self.job, capture_output=True, text=True, timeout=10)
        self.assertEqual(verification.returncode, 1)
        self.assertIn("Missing or unreadable current-job evidence: evidence/odt-service-access.json", verification.stderr)
        self.assertEqual(case["expected"]["converter_execs"], 0)
        self.assertNotIn("output", case)
        fixture, = case["fixtures"]
        self.assertEqual((fixture["sha256"], case["saved_version_sha256"]), (AUDIT_ORIGINAL_SHA256, AUDIT_SAVED_SHA256))
        source = (self.job / fixture["path"]).read_bytes()
        self.assertEqual(receipt["launch_env"], {NATIVE_TEXT_QA_FIXTURE: sha256(source).hexdigest()})
        self.assertFalse((self.job / receipt["database"]).with_name("previews-v2").exists())

        doc, base, current = case["document_id"], case["base_version_id"], case["saved_version_id"]
        original, revised = self.job / "audit-original.odt", self.job / "audit-saved.odt"
        detail, exported_original, exported_revised = self.bridge(self.env, [
            ("detail", {"doc": doc}),
            ("save", {"doc": doc, "version": base, "path": str(original), "format": "odt"}),
            ("save", {"doc": doc, "version": current, "path": str(revised), "format": "odt"}),
        ])
        self.assertEqual([row["id"] for row in detail["result"]["versions"]], [current, base])
        self.assertEqual(exported_original["result"], "odt")
        self.assertEqual(exported_revised["result"], "odt")
        self.assertEqual(original.read_bytes(), source)
        saved = revised.read_bytes()
        self.assertEqual(sha256(saved).hexdigest(), case["saved_version_sha256"])
        regression = odt_regression.OdtNativeTextTests()
        regression.source = source
        regression.check_package(saved, "18")

    def test_docx_control_prepares_only_the_saved_version_export_request(self):
        case_id = f"{AUDIT_CASE}/{DOCX_CONTROL}"
        receipt = self.prepare([f"{case_id} — Resume DOCX export in a separate lease."])
        self.assertEqual(set(receipt["cases"]), {case_id})
        case = receipt["cases"][case_id][DOCX_CONTROL]
        self.assertEqual(case["audit_scope"]["case_id"], case_id)
        self.assertEqual(case["expected"], {"min_converter_execs": 1})
        self.assertEqual(case["bridge_request"], {"op": "save", "params": {
            "doc": case["document_id"], "version": case["saved_version_id"], "path": case["output"], "format": "docx",
            "overwrite": False,
        }})
        self.assertFalse((self.job / case["output"]).exists())

    def test_service_control_prepares_only_the_saved_version_pdf_request(self):
        case_id = f"{AUDIT_CASE}/{SERVICE_CONTROL}"
        hook = self.staged_hook()
        receipt = self.prepare([f"{case_id} — Resume loopback PDF export."], request_field="missing_cases", hook_path=hook)
        self.assertEqual(set(receipt["cases"]), {case_id})
        case = receipt["cases"][case_id][SERVICE_CONTROL]
        self.assertEqual(case["audit_scope"]["case_id"], case_id)
        self.assertEqual(case["expected"], {"conversion_service_requests": 1, "http_status": 200, "pages": 1})
        self.assertEqual(case["service_recipe"], {
            "argv": [sys.executable, "-B", str(hook.with_name("odt_service_audit.py")), str(self.job)],
            "receipt": "evidence/odt-service-positive-control.json",
        })
        self.assertEqual(case["http_request"], {
            "method": "GET",
            "path": f"/documents/{case['document_id']}/versions/{case['saved_version_id']}/preview/export.pdf",
        })
        self.assertFalse((self.job / case["output"]).exists())

    def test_mixed_odt_retry_prepares_all_inputs_and_requests_dedicated_audit_leases(self):
        gui = [f"{CASE}.macos-gui/{name}" for name in (
            "body-edit", BOOKMARK_NAVIGATION, "cross-paragraph", "cross-style", "unqualified",
        )]
        audits = [AUDIT_CASE, f"{AUDIT_CASE}/{DOCX_CONTROL}", f"{AUDIT_CASE}/{SERVICE_CONTROL}"]
        request = [f"{case_id}: Retry with synthetic inputs." for case_id in [*gui, *audits]]
        receipt = self.prepare(request, request_field="missing_cases", hook_path=self.staged_hook())
        self.assertEqual(receipt["status"], "prepared")
        self.assertEqual(set(receipt["cases"]), set(gui + audits))
        self.assertEqual(receipt["dedicated_lease_requests"], [
            {"candidate": self.candidate, "case_ids": [case_id]} for case_id in audits
        ])
        self.assertFalse(self.receipt.with_name("render.jsonl").exists())
        self.assertFalse((self.job / receipt["database"]).with_name("previews-v2").exists())
        self.assertEqual(self.prepare(request, request_field="missing_cases"), receipt)

        case = receipt["cases"][AUDIT_CASE][CONVERTER_AUDIT]
        result = subprocess.run(case["service_recipe"]["verify_argv"], cwd=self.job,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn("dedicated VM lease", result.stderr)

    def test_styled_odt_and_hangul_enter_cases_resume_in_one_job(self):
        first = self.prepare([AUDIT_CASE])
        self.assertNotIn("dedicated_lease_requests", first)
        pending = {"fixtures": [{"path": "inputs/hangul-paragraph-break/pending.hwp"}]}
        self.receipt.write_text(json.dumps(dict(first, cases={**first["cases"], FRAMES: pending})), encoding="utf-8")
        styled = f"{CASE}.macos-gui/body-edit"
        request = [AUDIT_CASE, styled, f"{FRAMES} — Resume Return coverage"]
        receipt = self.prepare(request)
        self.assertEqual(set(receipt["cases"]), {AUDIT_CASE, styled, FRAMES})
        self.assertEqual(receipt["cases"][AUDIT_CASE], first["cases"][AUDIT_CASE])
        self.assertEqual(receipt["cases"][FRAMES]["fixtures"], pending["fixtures"])
        self.assertTrue(receipt["cases"][FRAMES]["resume_actions"])
        self.assertEqual(receipt["dedicated_lease_requests"],
                         [{"candidate": self.candidate, "case_ids": [AUDIT_CASE]}])
        self.assertEqual(self.prepare(request), receipt)

    def test_odt_audit_requests_a_dedicated_lease_with_docm_on_prepare_and_resume(self):
        first = self.prepare([AUDIT_CASE])
        self.assertNotIn("dedicated_lease_requests", first)
        request = [AUDIT_CASE, DOCM_TABLE]
        receipt = self.prepare(request)
        leases = [{"candidate": self.candidate, "case_ids": [AUDIT_CASE]}]
        self.assertEqual(receipt["dedicated_lease_requests"], leases)
        self.assertEqual(set(receipt["cases"]), set(request))
        self.assertEqual(receipt["cases"][AUDIT_CASE], first["cases"][AUDIT_CASE])
        self.assertEqual(receipt["cases"][DOCM_TABLE]["cells"], [["Writer A1", "Writer B1"], ["Writer A2", "Writer B2"]])

        receipt["cases"][DOCM_TABLE]["status"] = "passed"
        del receipt["dedicated_lease_requests"]
        self.receipt.write_text(json.dumps(receipt), encoding="utf-8")
        resumed = self.prepare(request)
        self.assertEqual(resumed["cases"], receipt["cases"])
        self.assertEqual(resumed["dedicated_lease_requests"], leases)

    def test_odt_audit_requests_a_dedicated_lease_when_browser_print_is_selected(self):
        first = self.prepare([AUDIT_CASE])
        self.assertNotIn("dedicated_lease_requests", first)
        print_case = f"{PRINT_CASE}.pdf-output"
        request = [AUDIT_CASE, print_case]
        receipt = self.prepare(request)
        self.assertEqual(set(receipt["cases"]), {AUDIT_CASE, PRINT_CASE, PENDING_CONTROLS, print_case})
        self.assertEqual(receipt["cases"][AUDIT_CASE], first["cases"][AUDIT_CASE])
        original = receipt["cases"][print_case]["paper_expectations"]["original_size_pdf"]
        self.assertEqual(original["page_6_size_pt"], [700, 480])
        self.assertEqual(receipt["dedicated_lease_requests"],
                         [{"candidate": self.candidate, "case_ids": [AUDIT_CASE]}])

        published = self.receipt.stat().st_mtime_ns
        self.assertEqual(self.prepare(request), receipt)
        self.assertEqual(self.receipt.stat().st_mtime_ns, published)

        # Every input is ready, so the lease request is the only change to save.
        previous = {key: value for key, value in receipt.items() if key != "dedicated_lease_requests"}
        self.receipt.write_text(json.dumps(previous), encoding="utf-8")
        self.assertEqual(self.prepare(request), receipt)

    def test_resume_without_odt_cases_does_not_seed_the_default_suite(self):
        result = self.hook(["editor.odt.native-text-save.bridge: Previous bridge pass."], request_field="missing_cases")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("contains no supported VM cases", result.stderr)
        self.assertFalse((self.job / "inputs").exists())
        self.assertFalse((self.job / "artifacts").exists())
        self.assertFalse(self.receipt.exists())

    def test_rejects_database_outside_the_job(self):
        outside = self.job.parent / f"{self.job.name}.sqlite"
        self.env["DOCVERS_DB"] = str(outside)
        result = self.hook([CASE])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the disposable QA job", result.stderr)
        self.assertFalse(outside.exists())
        self.assertFalse(self.receipt.exists())


if __name__ == "__main__":
    unittest.main()
