"""Regression checks for the PPT VM job contract and its synthetic inputs."""

import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ppt_cases import AMBIGUOUS, BEFORE, LONGER, NATIVE, ROUNDTRIP, fallback_seed, normalize_impress_fixture, prepare_ppt
from desktop import bridge
from editing import editable_office_blocks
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
        self.request.write_text(json.dumps({"candidate": CANDIDATE}), encoding="utf-8")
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
        env.pop("DOCVERS_DB", None)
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
