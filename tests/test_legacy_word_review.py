"""Synthetic Word 97–2003 review and form values through the desktop bridge."""

import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import olefile
from pypdf import PdfReader

import preview
import store
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.office_converter import office_converter_double, word_page_double
from blank_documents import blank_bytes
from desktop import bridge
from desktop.exporting import convert_format
from desktop.legacy_word import (
    DOCUMENT, SETTINGS, W, element, enabled, set_tracking, validate_doc, verified_roundtrip,
)
from editing import XML_SPACE, open_package, parse_part, rewrite_package


def form_document(working, *, protected=False):
    with open_package(working) as package:
        root = parse_part(package, DOCUMENT)
        settings = parse_part(package, SETTINGS)
        body = root.find(W + "body")
        paragraph = body.find(W + "p")
        paragraph.clear()
        element(element(paragraph, "r"), "t").text = "Original value."
        section = body.find(W + "sectPr")
        form = element(body, "p")
        section.addprevious(form)
        ff = element(element(element(form, "r"), "fldChar", fldCharType="begin"), "ffData")
        element(ff, "name", val="SyntheticText")
        element(ff, "enabled")
        element(element(ff, "textInput"), "maxLength", val="30")
        instruction = element(element(form, "r"), "instrText")
        instruction.set(XML_SPACE, "preserve")
        instruction.text = " FORMTEXT "
        element(element(form, "r"), "fldChar", fldCharType="separate")
        element(element(form, "r"), "t").text = "Filled"
        element(element(form, "r"), "fldChar", fldCharType="end")
        unchanged = element(body, "p")
        section.addprevious(unchanged)
        run = element(unchanged, "r")
        element(element(run, "rPr"), "b")
        element(run, "t").text = "Keep bold."
        if protected:
            element(settings, "documentProtection", edit="forms", enforcement="1")
        return rewrite_package(package, {DOCUMENT: root, SETTINGS: settings})


class LegacyWordReviewTests(unittest.TestCase):
    real_renderer = False

    @classmethod
    def prepare_renderer(cls):
        # qa/engine_contracts/office_regressions overrides this to use LibreOffice.
        cls.enterClassContext(word_page_double())
        converter = cls.enterClassContext(office_converter_double())
        cls.addClassCleanup(cls.check_converter, converter)

    @staticmethod
    def check_converter(converter):
        if converter.unsupported:
            raise AssertionError(f"Unmodelled Office conversions: {converter.unsupported}")

    @classmethod
    def setUpClass(cls):
        cls.prepare_renderer()
        cls.blank_binary = convert_format("docx", "doc", blank_bytes("docx"))
        cls.blank = convert_format("doc", "docx", cls.blank_binary)

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        for module, name, value in (
            (store, "DATABASE", self.folder / "synthetic.sqlite3"),
            (preview, "CACHE", self.folder / "preview"),
        ):
            override = patch.object(module, name, value)
            override.start()
            self.addCleanup(override.stop)
        self.enterContext(document_repository())
        store.set_desktop_review(True)
        self.canvas = bridge.CanvasSession()
        self.addCleanup(self.canvas.close)

    def register(self, binary):
        self.source = self.folder / "synthetic.doc"
        self.source.write_bytes(binary)
        doc = bridge.register(str(self.source), "Synthetic DOC")
        return doc, bridge.detail(doc, "main")["branch"]["head_id"]

    def change(self, doc, base, revision, action):
        return bridge.edit(doc, "main", base, {
            "operation": "resolve_docx_tracked_change", "change_id": revision, "action": action,
        }, "Synthetic review")["id"]

    def test_track_undo_review_and_reopen_doc_with_form_and_format(self):
        original = convert_format("docx", "doc", form_document(self.blank))
        doc, base = self.register(original)
        opening = self.canvas.open(doc, "main", base, 1)
        self.assertFalse(opening["track_changes"])
        self.assertTrue(self.canvas.page(number=1, operation="track_changes", value=True)["dirty"])
        undone = self.canvas.page(number=1, operation="undo")
        self.assertFalse(undone["track_changes"])
        self.assertFalse(undone["dirty"])
        page = self.canvas.page(number=1, operation="redo")
        self.assertTrue(page["track_changes"])
        target = next(item for item in page["objects"] if item["text"] == "Original value.")
        page = self.canvas.page(number=1, text_edit={"target": {"id": target["id"]}, "text": "Updated value."})
        self.assertIn("Updated value.", [item["text"] for item in page["objects"]])
        self.assertIn("Original value.", [item["text"] for item in
                                        self.canvas.page(number=1, operation="undo")["objects"]])
        self.canvas.page(number=1, operation="redo")
        draft = self.canvas.save("Synthetic tracked text", 1)
        self.assertEqual(draft["status"], "pending")
        self.assertEqual(bridge.detail(doc, "main")["branch"]["head_id"], base)
        exported = self.folder / "tracked.doc"
        bridge.save_file(doc, draft["id"], str(exported), "doc")
        validate_doc(exported.read_bytes(), exported=True)
        bridge.review(doc, draft["id"], "approve", base, "")
        reopened = self.canvas.open(doc, "main", draft["id"], 1)
        self.assertTrue(reopened["track_changes"])
        self.assertIn("Updated value.", [item["text"] for item in reopened["objects"]])
        self.canvas.close()

        entries = bridge.docx_revision_targets(doc, draft["id"])
        self.assertEqual({(entry["kind"], entry["text"], entry["author"]) for entry in entries},
                         {("insertion", "Updated", "GitDoc"), ("deletion", "Original", "GitDoc")})
        self.assertTrue(all(entry["date"] for entry in entries))
        deletion = next(entry for entry in entries if entry["kind"] == "deletion")
        resolved = self.change(doc, draft["id"], deletion["id"], "accept")
        remaining, = bridge.docx_revision_targets(doc, resolved)
        self.assertEqual(remaining["kind"], "insertion")
        bridge.review(doc, resolved, "approve", draft["id"], "")
        rejected = self.change(doc, resolved, remaining["id"], "reject")
        self.assertEqual(bridge.docx_revision_targets(doc, rejected), [])
        self.assertNotIn("Updated", bridge.legacy_word_structure(doc, rejected)["paragraphs"][0]["text"])
        accepted = self.change(doc, resolved, remaining["id"], "accept")
        self.assertEqual(bridge.docx_revision_targets(doc, accepted), [])
        bridge.review(doc, accepted, "approve", resolved, "")

        self.canvas.open(doc, "main", accepted, 1)
        page = self.canvas.page(number=1, operation="track_changes", value=False)
        target = next(item for item in page["objects"] if item["text"] == "Filled")
        self.canvas.page(number=1, text_edit={"target": {"id": target["id"]}, "text": "Reviewed form"})
        saved = self.canvas.save("Synthetic unprotected form value", 1)["id"]
        self.assertEqual(bridge.legacy_word_structure(doc, saved)["paragraphs"][1]["fields"],
                         [{"instruction": "FORMTEXT", "result": "Reviewed form"}])
        binary = bridge.content(doc, saved)
        validate_doc(binary, exported=True)
        with open_package(convert_format("doc", "docx", binary)) as package:
            root = parse_part(package, DOCUMENT)
            tracking = parse_part(package, SETTINGS).find(W + "trackRevisions")
            self.assertFalse(enabled(tracking))
            if self.real_renderer:
                self.assertIsNone(tracking)
            paragraphs = ["".join(node.text or "" for node in paragraph.iter(W + "t"))
                          for paragraph in root.iter(W + "p")]
            self.assertEqual(paragraphs, ["Updated value.", "Reviewed form", "Keep bold."])
            self.assertEqual(root.find(".//" + W + "ffData/" + W + "name").get(W + "val"), "SyntheticText")
            self.assertEqual(root.find(".//" + W + "maxLength").get(W + "val"), "30")
            self.assertTrue(any(run.find(f"{W}rPr/{W}b") is not None for run in root.iter(W + "r")
                                if run.findtext(W + "t") == "Keep bold."))
        pdf = self.folder / "render.pdf"
        bridge.save_file(doc, saved, str(pdf), "pdf")
        page, = PdfReader(pdf).pages
        if self.real_renderer:
            text = page.extract_text()
            for content in ("Updated value.", "Reviewed form", "Keep bold."):
                self.assertIn(content, text)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(bridge.content(doc, base), original)

    def test_protection_blocks_editing_and_failed_round_trip_creates_no_version(self):
        protected = convert_format("docx", "doc", form_document(self.blank, protected=True))
        doc, base = self.register(protected)
        with self.assertRaisesRegex(ValueError, "편집이 제한"):
            self.canvas.open(doc, "main", base, 1)
        with self.assertRaisesRegex(ValueError, "편집이 제한"):
            self.change(doc, base, 1, "reject")
        self.assertEqual(bridge.content(doc, base), protected)

        original = convert_format("docx", "doc", form_document(self.blank))
        reserved = io.BytesIO(original)
        with olefile.OleFileIO(reserved, write_mode=True) as container:
            fib = bytearray(container.openstream("WordDocument").read())
            flags, = struct.unpack_from("<H", fib, 10)
            struct.pack_into("<H", fib, 10, flags | 0x0800)
            container.write_stream("WordDocument", bytes(fib))
        with self.assertRaisesRegex(ValueError, "쓰기 제한"):
            validate_doc(reserved.getvalue())

        doc, base = self.register(original)
        self.canvas.open(doc, "main", base, 1)
        self.canvas.page(number=1, operation="track_changes", value=True)
        with patch("desktop.legacy_word.convert_for_edit", side_effect=[original, self.blank]):
            with self.assertRaisesRegex(ValueError, "변경 추적 또는 양식이 달라져"):
                self.canvas.save("Synthetic converter loss", 1)
        self.assertEqual(len(bridge.detail(doc, "main")["versions"]), 1)
        self.assertEqual(bridge.content(doc, base), original)
        self.assertTrue(self.canvas.active().track_changes)

    def test_turning_off_tracking_checks_binary_even_without_marks_or_forms(self):
        disabled = set_tracking(self.blank, False)
        unexpectedly_enabled = set_tracking(self.blank, True)
        with patch("desktop.legacy_word.convert_for_edit", side_effect=[self.blank_binary, unexpectedly_enabled]):
            with self.assertRaisesRegex(ValueError, "변경 추적 또는 양식이 달라져"):
                verified_roundtrip(disabled, structure=False)

    def test_review_resolution_checks_binary_even_after_removing_the_last_mark(self):
        unexpected_tracking = set_tracking(self.blank, True)
        with patch("desktop.legacy_word.convert_for_edit", side_effect=[self.blank_binary, unexpected_tracking]):
            with self.assertRaisesRegex(ValueError, "변경 추적 또는 양식이 달라져"):
                verified_roundtrip(self.blank, structure=False, verify_review=True)
