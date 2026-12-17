"""Regression checks for the VM fixtures and their job-local handoff."""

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

from doc_compare_cases import CASES as DOC_CASES
from docx_reflow import BROWSER as DOCX_BROWSER, NATIVE as DOCX_NATIVE
from odt_body_cases import CASES as ODT_CASES
from prepare import (
    ALL_PRINT_CASES, HWP_PAGE_COUNT, PENDING_CONTROLS, PPT_CASES, PRINT_CASE, ROOT, requested_cases, select_cases,
)

sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from ppt_cases import AMBIGUOUS, BEFORE, LONGER, NATIVE, ROUNDTRIP, fallback_seed, normalize_impress_fixture, prepare_ppt
from desktop import bridge
from editing import editable_office_blocks
from extract import odt_body_paragraphs
from gitdoc.adapters.documents import legacy_ppt
from test_legacy_ppt import ppt_bytes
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

    def run_hook(self, database=None):
        env = {**os.environ, "DOCVERS_SOFFICE": str(self.job / "missing-soffice")}
        for key in ("DOCVERS_DB", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR"):
            env.pop(key, None)
        if database is not None:
            env["DOCVERS_DB"] = str(database)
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
        self.assertEqual(set(receipt["cases"]), set(PPT_CASES))
        self.assertEqual(receipt["launch_env"], {legacy_ppt.ENV: "1"})

    def test_mixed_job_prepares_and_reuses_ppt_and_doc_inputs(self):
        doc_group = "compare.doc-body.macos.native-display — Show the binary DOC comparison."
        selected = [NATIVE, doc_group]
        self.request.write_text(json.dumps({"candidate": CANDIDATE, "cases": [*selected, DOCX_NATIVE]}))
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
        result = self.run_hook()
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
        result = self.run_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(manifest.stat().st_mtime_ns, published)

    @unittest.skipUnless(os.environ.get("DOCVERS_RHWP"), "Set DOCVERS_RHWP to the candidate HWP converter")
    def test_guest_hook_prepares_print_routes_in_the_ppt_and_doc_workspace(self):
        self.request.write_text(json.dumps({
            "candidate": CANDIDATE, "cases": [NATIVE, "compare.doc-body", PRINT_CASE],
        }), encoding="utf-8")
        result = self.run_hook()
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
        self.assertIn("no supported PPT, DOCX, DOC, ODT or web print VM cases", result.stderr)
        self.assertFalse((self.job / "evidence/prepared-fixtures.json").exists())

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


class DocxPreparationTest(unittest.TestCase):
    def selected(self, **request):
        return select_cases(requested_cases(request))

    def test_case_ids_and_recipe_aliases(self):
        both = {DOCX_NATIVE: DOCX_NATIVE, DOCX_BROWSER: DOCX_BROWSER}
        self.assertEqual(self.selected(case_ids=[DOCX_NATIVE, DOCX_BROWSER]), (set(), both, [], [], set()))
        self.assertEqual(self.selected(), (set(PPT_CASES), both, [], [], ALL_PRINT_CASES))
        alias = "docx.compare.insert-reflow.browser-gui"
        self.assertEqual(self.selected(cases=[{"case_id": alias}, {"id": "other-case"}]),
                         (set(), {alias: DOCX_BROWSER}, [], [], set()))

    def test_print_subcases_select_only_the_requested_recipes(self):
        compare = f"{PRINT_CASE}.compare-version"
        self.assertEqual(self.selected(cases=[f"{HWP_PAGE_COUNT}: Print both pages.",
                                              f"{compare} | failed_step: Print version B."]),
                         (set(), {}, [], [], {HWP_PAGE_COUNT, compare}))
        self.assertEqual(self.selected(cases=[DOCX_NATIVE, PRINT_CASE]),
                         (set(), {DOCX_NATIVE: DOCX_NATIVE}, [], [], ALL_PRINT_CASES))

    def test_print_acceptance_retry_without_case_ids(self):
        retry = ("Complete the actual behaviors still unverified in this candidate's acceptance plan. "
                 "Use existing passing evidence and the recorded local error to determine the remaining scope.")
        self.assertEqual(self.selected(cases=[retry]), (set(), {}, [], [], ALL_PRINT_CASES))
        compare = f"{PRINT_CASE}.compare-version"
        self.assertEqual(self.selected(cases=[retry, compare]), (set(), {}, [], [], {compare}))

    def test_described_cases_use_case_ids(self):
        self.assertEqual(self.selected(required=True, cases=[
            f"{DOCX_NATIVE}: Seed the DOCX pairs.",
            f"{DOCX_BROWSER}: Verify the browser comparison.",
            f"{NATIVE}: Seed the PPT deck.",
            f"other-case: See also {ROUNDTRIP}.",
        ]), ({NATIVE}, {DOCX_NATIVE: DOCX_NATIVE, DOCX_BROWSER: DOCX_BROWSER}, [], [], set()))

    def test_mixed_request_expands_doc_group_alongside_docx_alias(self):
        repeated = "compare.doc-body.native.repeated-paragraph"
        damaged = "compare.doc-body.native.damaged-target"
        alias = "docx.compare.insert-reflow.browser-gui"
        group_request = "compare.doc-body.macos.native-display — Show the binary DOC comparison."
        self.assertEqual(self.selected(cases=[alias, group_request]),
                         (set(), {alias: DOCX_BROWSER}, [repeated, damaged], [], set()))
        self.assertEqual(self.selected(cases=[alias, group_request, {"id": damaged}]),
                         (set(), {alias: DOCX_BROWSER}, [damaged], [], set()))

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


if __name__ == "__main__":
    unittest.main()
