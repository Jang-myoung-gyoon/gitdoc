"""Exercise the ODT preparation hook and its inputs against the desktop bridge."""

from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from odt_cases import (
    AFTER, AUDIT_CASE, AUDIT_ORIGINAL_SHA256, AUDIT_SAVED_SHA256, BEFORE, CASE, COLOR,
    CONVERTER_AUDIT, DOCX_CONTROL, SCENARIOS, SERVICE_CONTROL,
)
from odt_edit import NATIVE_TEXT_EDIT, NATIVE_TEXT_QA_FIXTURE, STYLES, NS, q
from editing import open_package, parse_part
from tests import test_odt_native_text as odt_regression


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
        for name in ("prepare.py", "odt_cases.py", "odt_service_audit.py", "odt_service_evidence.py"):
            copy2(root / "qa/vm" / name, hook_folder)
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
        cases = receipt["cases"][suite]
        self.assertEqual(set(cases), set(SCENARIOS))
        self.assertEqual(len({case["document_id"] for case in cases.values()}), len(cases))
        for name, case in cases.items():
            with self.subTest(name=name):
                self.check_scenario(name, case, receipt)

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
                         ["합성 문서 제목", BEFORE, "끝 문단 ", "제목으로 이동"])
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
        self.assertEqual(receipt["launch_env"], {NATIVE_TEXT_QA_FIXTURE: sha256(data).hexdigest()})

    def test_bookmark_navigation_case_seeds_the_saved_body_edit(self):
        case = "editor.odt.styled-roundtrip/bookmark-navigation"
        selected = self.prepare([case])["cases"][case]
        self.assertEqual(set(selected), {"body-edit"})
        self.assertTrue(any("‘제목으로 이동’을 클릭" in action for action in selected["body-edit"]["actions"]))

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

    def test_converter_audit_rejects_mixed_cases_before_seeding(self):
        result = self.hook([AUDIT_CASE, f"{AUDIT_CASE}/{DOCX_CONTROL} — Resume DOCX export."])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("own VM lease", result.stderr)
        self.assertFalse((self.job / "inputs").exists())
        self.assertFalse(self.receipt.exists())

    def test_resume_without_odt_cases_does_not_seed_the_default_suite(self):
        result = self.hook(["editor.odt.native-text-save.bridge: Previous bridge pass."], request_field="missing_cases")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("contains no ODT native text-save VM cases", result.stderr)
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
