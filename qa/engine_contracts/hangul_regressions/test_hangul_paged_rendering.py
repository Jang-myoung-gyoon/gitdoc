"""Physical rhwp pagination and saved-revision rendering through the desktop bridge."""

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops

import preview
import store
from desktop.bridge import CanvasSession, content, detail, register
from preview import PreviewError, preview_path, preview_png, rhwp_command, run_converter
from qa.engine_contracts.document_repository import document_repository


class HangulPageRasterTests(unittest.TestCase):
    def require_converter_sandbox(self):
        if sys.platform == "darwin":
            result = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)", "/usr/bin/true"],
                capture_output=True, timeout=10,
            )
            if result.returncode:
                self.skipTest("macOS disallows the converter's nested sandbox")

    def test_hangul_pdf_fallback_reflow_saves_and_reopens(self):
        self.require_converter_sandbox()
        try:
            command = rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spec = root / "fixture.json"
            spec.write_text(json.dumps({"version": "1", "blocks": [
                {"type": "paragraph", "text": f"Synthetic {index:03} | 가나다라마"}
                for index in range(82)
            ]}), encoding="utf-8")
            hwpx, hwp = root / "fixture.hwpx", root / "fixture.hwp"
            run_converter([command, "scaffold", str(spec), "-o", str(hwpx)], root)
            run_converter([command, "convert", str(hwpx), str(hwp), "--verify", "--verify-pages"], root)
            for path in (hwp, hwpx):
                with self.subTest(extension=path.suffix), patch.object(
                        store, "DATABASE", path.with_suffix(path.suffix + ".sqlite3")
                ), patch("desktop.paged_editor.native_worker", return_value=None), patch.object(
                        preview, "CACHE", root / (path.suffix[1:] + "-previews")
                ), closing(CanvasSession()) as canvas, document_repository():
                    store.set_desktop_review(False)
                    doc = register(str(path), "Synthetic pagination fixture")
                    head = detail(doc, "main")["branch"]["head_id"]
                    opened = canvas.open(doc, "main", head, 1)
                    self.assertGreaterEqual(opened["count"], 2)
                    target = {"id": opened["objects"][0]["id"]}
                    original = opened["objects"][0]["text"]
                    self.assertNotIn("immutable_image", opened)
                    self.assertNotIn("immutable_image", canvas.page(number=2, operation="page"))
                    # A taller first paragraph changes layout on following pages.
                    text = original + "\n" + "\n".join(f"extra line {index:02}" for index in range(18))
                    revised = canvas.page(number=1, text_edit={"target": target, "text": text})
                    self.assertNotEqual(revised["edit_digest"], opened["edit_digest"])
                    data = canvas.working.data
                    pdf = preview_path(path.suffix[1:], hashlib.sha256(data).hexdigest(), lambda: data,
                                       hangul_editor=True)
                    self.assertEqual(revised["count"], len(preview.page_dimensions(pdf)))
                    for number in range(1, revised["count"] + 1):
                        shown = canvas.page(number=number, operation="page")
                        with Image.open(shown["image"]) as actual, Image.open(
                                io.BytesIO(preview_png(pdf, number, prefer_pdfium=True))) as expected:
                            self.assertIsNone(ImageChops.difference(actual.convert("RGB"),
                                                                    expected.convert("RGB")).getbbox())
                    self.assertEqual(canvas.page(number=1, operation="undo")["objects"][0]["text"], original)
                    self.assertEqual(canvas.page(number=1, operation="redo")["objects"][0]["text"], text)
                    saved = canvas.save("Synthetic pagination", 1)
                    reopened = canvas.open(doc, "main", saved["id"], 1)
                    self.assertEqual(reopened["objects"][0]["text"], text)

    def test_hangul_bridge_follows_wrapped_body_across_four_pages(self):
        self.require_converter_sandbox()
        try:
            command = rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, paragraphs in (("stored", [f"합성 문단 {i}" for i in range(125)]),
                                     ("growing", ["시작 표식", "보존 본문"])):
                spec = root / f"{name}.json"
                spec.write_text(json.dumps({"version": "1", "blocks": [
                    {"type": "paragraph", "text": para} for para in paragraphs
                ]}), encoding="utf-8")
                hwpx, hwp = root / f"{name}.hwpx", root / f"{name}.hwp"
                run_converter([command, "scaffold", str(spec), "-o", str(hwpx)], root)
                if name == "growing":
                    with_table = root / "with-table.hwpx"
                    run_converter([command, "edit", "insert-table", str(hwpx), "--section", "0", "--para", "1",
                                   "--offset", "5", "--rows", "1", "--cols", "2", "-o", str(with_table)], root)
                    with_table.replace(hwpx)
                run_converter([command, "convert", str(hwpx), str(hwp), "--verify", "--verify-pages"], root)
            for extension in ("hwp", "hwpx"):
                with self.subTest(extension=extension), patch.object(
                        store, "DATABASE", root / f"{extension}.sqlite3"
                ), patch.object(preview, "CACHE", root / "previews"), closing(CanvasSession()) as canvas, document_repository():
                    store.set_desktop_review(False)
                    stored = root / f"stored.{extension}"
                    doc = register(str(stored), "Stored four-page fixture")
                    version = detail(doc, "main")["branch"]["head_id"]
                    cli = json.loads(run_converter([command, "dump-pages", str(stored), "--json"], root))
                    self.assertEqual(cli["pageCount"], 4)
                    opened = canvas.open(doc, "main", version, 1)
                    self.assertEqual((opened["page"], opened["count"]), (1, 4))
                    for number in (2, 3, 4, 3, 2, 1):
                        frame = canvas.page(number=number, operation="page")
                        self.assertEqual((frame["page"], frame["count"]), (number, 4))

                    source = root / f"growing.{extension}"
                    doc = register(str(source), "Wrapped body fixture")
                    version = detail(doc, "main")["branch"]["head_id"]
                    stored_data = stored.read_bytes()
                    oversized = preview_path(extension, hashlib.sha256(stored_data).hexdigest(),
                                             lambda: stored_data, hangul_editor=True)

                    def inconsistent_preview(*args, **kwargs):
                        if kwargs.get("hangul_editor"):
                            return oversized
                        return preview_path(*args, **kwargs)

                    with patch("desktop.paged_editor.native_worker", return_value=None), patch(
                        "desktop.paged_editor.preview_path", side_effect=inconsistent_preview
                    ):
                        clamped = canvas.open(doc, "main", version, 4)
                        self.assertEqual((clamped["page"], clamped["count"]), (1, 1))
                    frame = canvas.open(doc, "main", version, 1)
                    self.assertEqual(frame["count"], 1)
                    full = frame["objects"][0]["text"]
                    original_texts = dict(canvas.working.texts)
                    original_tables = [(table["address"], table["rows"], table["columns"])
                                       for table in frame["tables"]]
                    self.assertEqual(len(original_tables), 1)
                    for page, repetitions in ((2, 250), (3, 240), (4, 240)):
                        item = frame["objects"][0]
                        # The first crossing is automatic wrapping alone. Enter
                        # and later text edits operate on the visible fragment.
                        marker = f"끝 표식 {page}"
                        addition = "가나다라마바사 " * repetitions + ("" if page == 2 else "\n") + marker
                        draft = item["text"] + addition
                        full += addition
                        frame = canvas.page(number=frame["page"], text_edit={
                            "target": {"id": item["id"]}, "text": draft, "hangul_caret": len(draft),
                        })
                        self.assertEqual((frame["page"], frame["count"]), (page, page))
                        self.assertEqual(canvas.working.texts[(0, 0)], full)
                        current = frame["objects"][0]["text"]
                        self.assertTrue(current.endswith(marker))
                        self.assertEqual(frame["hangul_selection"], [len(current)] * 2)
                    self.assertEqual(canvas.page(number=4, operation="undo")["count"], 3)
                    self.assertEqual(canvas.page(number=4, operation="redo")["count"], 4)
                    saved = canvas.save("Synthetic four pages", 4)
                    frame = canvas.open(doc, "main", saved["id"], 4)
                    self.assertEqual((frame["page"], frame["count"]), (4, 4))
                    self.assertEqual(canvas.working.texts, {**original_texts, (0, 0): full})
                    self.assertEqual([(table["address"], table["rows"], table["columns"])
                                      for table in frame["tables"]], original_tables)
                    self.assertEqual(content(doc, version), source.read_bytes())
