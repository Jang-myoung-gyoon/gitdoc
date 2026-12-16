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
from lxml import etree
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

import preview
import store
from blank_documents import blank_bytes
from desktop import docx_layout
from desktop.bridge import CanvasSession, content, detail, register
from desktop.paged_editor import PagedEditor
from desktop.paged_preview import page_raster_key
from editing import WORD, open_package, parse_part, rewrite_package
from preview import (
    BUNDLED_BIN, PreviewError, docx_layout_worker, executable, preview_path, preview_png, render_docx_layout,
    rhwp_command, run_converter,
)


class PageRasterTests(unittest.TestCase):
    def test_preview_cache_state_distinguishes_initial_and_reused_pdf(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(preview, "CACHE", Path(folder)):
            writer = PdfWriter()
            writer.add_blank_page(40, 50)
            buffer = io.BytesIO()
            writer.write(buffer)
            path, reused = preview.preview_with_cache_state("pdf", "fixture", buffer.getvalue)
            self.assertFalse(reused)
            self.assertEqual(path.read_bytes(), buffer.getvalue())
            with patch.object(buffer, "getvalue", side_effect=AssertionError("cache hit")) as load:
                self.assertEqual(preview.preview_with_cache_state("pdf", "fixture", load), (path, True))

    def require_converter_sandbox(self):
        if sys.platform == "darwin":
            result = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)", "/usr/bin/true"],
                capture_output=True, timeout=10,
            )
            if result.returncode:
                self.skipTest("macOS disallows the converter's nested sandbox")

    def test_word_format_preserves_other_page_and_persists(self):
        self.require_converter_sandbox()
        try:
            executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError as error:
            self.skipTest(str(error))
        self.check_word_formatting(worker=None, backend="libreoffice")

    def test_rust_word_format_preserves_other_page_and_persists(self):
        worker = docx_layout_worker()
        if worker is None:
            self.skipTest("Build the Rust helper for DOCX rendering checks")
        self.check_word_formatting(worker=worker, backend="rust")

    def check_word_formatting(self, *, worker, backend):
        with tempfile.TemporaryDirectory() as folder, \
                patch("desktop.paged_editor.docx_layout_worker", return_value=worker):
            root = Path(folder)
            source = root / "synthetic.docx"
            w = "{" + WORD + "}"
            part = "word/document.xml"
            with open_package(blank_bytes("docx")) as package:
                document = parse_part(package, part)
                body = document.find(w + "body")
                body.remove(body.find(w + "p"))
                for index, label in enumerate(("Editable first page", "Protected second page")):
                    paragraph = etree.Element(w + "p")
                    body.insert(index, paragraph)
                    if index:
                        etree.SubElement(etree.SubElement(paragraph, w + "pPr"), w + "pageBreakBefore")
                    etree.SubElement(etree.SubElement(paragraph, w + "r"), w + "t").text = label
                source.write_bytes(rewrite_package(package, {part: document}))
            with patch.object(store, "DATABASE", root / "synthetic.sqlite3"), \
                    patch.object(preview, "CACHE", root / "previews"), closing(CanvasSession()) as canvas:
                store.initialize()
                store.set_desktop_review(False)
                doc = register(str(source), "Synthetic Word formatting")
                head = detail(doc, "main")["branch"]["head_id"]
                first = canvas.open(doc, "main", head, 1)
                self.assertEqual(first["docx_layout_backend"], backend)
                self.assertEqual(first["count"], 2)
                with Image.open(first["image"]) as image:
                    initial_pixels = image.convert("RGB")
                target = {"id": first["objects"][0]["id"]}
                protected = canvas.page(number=2, operation="page")
                with Image.open(protected["image"]) as image:
                    protected_pixels = image.convert("RGB")
                edited = canvas.page(number=1, operation="bold", target=target, selection=[0, 8])
                self.assertEqual(edited["docx_layout_backend"], backend)
                self.assertNotEqual(edited["edit_digest"], first["edit_digest"])
                data = canvas.working.data
                # Compare against a fresh render using the canvas's selected backend.
                if worker is None:
                    pdf = preview_path("docx", edited["edit_digest"], lambda: data, cache=root / "reference")
                    reference = io.BytesIO(preview_png(pdf, 1, prefer_pdfium=True))
                else:
                    model, _ = docx_layout.model(data)
                    reference = root / "reference.png"
                    render_docx_layout(worker, dict(model, number=1), reference)
                with Image.open(edited["image"]) as actual, Image.open(reference) as expected:
                    edited_pixels = actual.convert("RGB")
                    self.assertIsNotNone(ImageChops.difference(edited_pixels, initial_pixels).getbbox())
                    self.assertIsNone(ImageChops.difference(edited_pixels, expected.convert("RGB")).getbbox())
                second = canvas.page(number=2, operation="page")
                with Image.open(second["image"]) as after:
                    self.assertIsNone(ImageChops.difference(protected_pixels, after.convert("RGB")).getbbox())
                self.assertEqual(second["objects"], protected["objects"])
                self.assertEqual(canvas.page(number=1, operation="undo")["edit_digest"], first["edit_digest"])
                self.assertEqual(canvas.page(number=1, operation="redo")["edit_digest"], edited["edit_digest"])
                saved = canvas.save("Synthetic formatting", 1)
                canvas.shutdown()
                reopened = canvas.open(doc, "main", saved["id"], 1)
                self.assertEqual(reopened["docx_layout_backend"], backend)
                self.assertEqual(reopened["edit_digest"], edited["edit_digest"])
                with Image.open(reopened["image"]) as after:
                    self.assertIsNone(ImageChops.difference(edited_pixels, after.convert("RGB")).getbbox())

    def test_visual_identity_tracks_resources_and_rejects_annotations(self):
        def write(path, color, extra_page, *, annotate=False):
            pdf = PdfWriter()
            # Renumber the form in the second document.
            if extra_page:
                pdf.add_blank_page(40, 50)
            page = pdf.add_blank_page(40, 50)
            form = DecodedStreamObject()
            form.update({NameObject("/Type"): NameObject("/XObject"),
                         NameObject("/Subtype"): NameObject("/Form"),
                         NameObject("/BBox"): ArrayObject(map(NumberObject, (0, 0, 20, 20)))})
            form.set_data(f"{color} rg 0 0 20 20 re f".encode())
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/XObject"): DictionaryObject({NameObject("/Tile"): pdf._add_object(form)})
            })
            stream = DecodedStreamObject()
            stream.set_data(b"q /Tile Do Q")
            page[NameObject("/Contents")] = pdf._add_object(stream)
            if annotate:
                page[NameObject("/Annots")] = ArrayObject()
            pdf.write(path)

        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / f"{index}.pdf" for index in range(4)]
            write(paths[0], "0 0 0", False)
            write(paths[1], "0 0 0", True)
            write(paths[2], "1 0 0", True)
            write(paths[3], "0 0 0", False, annotate=True)
            key = page_raster_key(paths[0], 1)
            self.assertIsNotNone(key)
            self.assertEqual(key, page_raster_key(paths[1], 2))
            self.assertNotEqual(key, page_raster_key(paths[2], 2))
            self.assertIsNone(page_raster_key(paths[3], 1))
            with closing(PagedEditor("docx", b"")) as editor:
                original = editor.cached_preview_image(paths[0], 1)
                with patch("desktop.paged_editor.preview_raster", side_effect=AssertionError("cache hit")):
                    self.assertEqual(original, editor.cached_preview_image(paths[1], 2))
                changed = editor.cached_preview_image(paths[2], 2)
                self.assertNotEqual(original, changed)
                with Image.open(original) as before, Image.open(changed) as after:
                    self.assertIsNotNone(ImageChops.difference(before, after).getbbox())

    def test_fallback_raster_reuse_is_scoped_to_its_pdf(self):
        with closing(PagedEditor("docx", b"")) as editor, \
                patch("desktop.paged_editor.page_raster_key", return_value=("same-visual", "same-policy")), \
                patch("desktop.paged_editor.preview_raster", side_effect=[(b"first", False), (b"second", False)]) as raster:
            first = editor.cached_preview_image(Path("first.pdf"), 1)
            self.assertEqual(editor.cached_preview_image(Path("first.pdf"), 1), first)
            second = editor.cached_preview_image(Path("second.pdf"), 1)
            self.assertEqual(first.read_bytes(), b"first")
            self.assertEqual(second.read_bytes(), b"second")
            self.assertEqual(raster.call_count, 2)

    def test_page_navigation_reuses_snapshots_until_document_revision_changes(self):
        before = blank_bytes("docx")
        w = "{" + WORD + "}"
        part = "word/document.xml"
        with open_package(before) as package:
            document = parse_part(package, part)
            paragraph = document.find(f"{w}body/{w}p")
            etree.SubElement(etree.SubElement(paragraph, w + "r"), w + "t").text = "Synthetic change"
            after = rewrite_package(package, {part: document})
        with patch("desktop.paged_editor.docx_layout_worker", return_value=None), \
                tempfile.TemporaryDirectory() as folder, closing(PagedEditor("docx", before)) as editor:
            pdf = Path(folder) / "two-pages.pdf"
            writer = PdfWriter()
            for _ in range(2):
                writer.add_blank_page(40, 50)
            writer.write(pdf)
            with patch("desktop.paged_editor.preview_with_cache_state", return_value=(pdf, True)), \
                    patch("desktop.paged_editor.word_locations", return_value=[[], []]) as layout, \
                    patch("desktop.paged_editor.word_tables", return_value=[]), \
                    patch("desktop.paged_editor.shape_catalog", return_value=[]):
                with patch("desktop.paged_editor.preview_with_cache_state", return_value=(pdf, False)), \
                        patch.object(editor, "cached_preview_image", side_effect=AssertionError("cold render")):
                    cold = editor.render(before, 1)
                    self.assertNotIn("immutable_image", cold)
                first = editor.render(before, 1)
                self.assertTrue(first["immutable_image"])
                self.assertEqual(first["docx_layout_backend"], "libreoffice")
                self.assertTrue(first["docx_layout_fallback"])
                second = editor.render(before, 2)
                returned = editor.render(before, 1)
                self.assertEqual(returned["image"], first["image"])
                self.assertNotIn("word_search_pages", returned)
                self.assertNotEqual(returned["move_layout"], first["move_layout"])
                self.assertEqual(editor.move_layout, returned["move_layout"])
                self.assertEqual(editor.object_moves, returned["object_moves"])
                self.assertEqual(editor.render(before, 2)["image"], second["image"])
                self.assertEqual(layout.call_count, 1)
                revised = editor.render(after, 1)
                self.assertNotEqual(revised["edit_digest"], first["edit_digest"])
                self.assertEqual(editor.render(after, 2)["edit_digest"], revised["edit_digest"])
                self.assertEqual(layout.call_count, 2)
                new_font_preview = pdf.with_name("different-font-policy.pdf")
                new_font_preview.write_bytes(pdf.read_bytes())
                with patch("desktop.paged_editor.preview_with_cache_state", return_value=(new_font_preview, True)):
                    font_changed = editor.render(after, 2)
                self.assertEqual(font_changed["edit_digest"], revised["edit_digest"])
                self.assertEqual(layout.call_count, 3)

    def test_legacy_doc_does_not_use_docx_optimization(self):
        with patch("desktop.paged_editor.open_doc", return_value=blank_bytes("docx")), \
                patch("desktop.paged_editor.tracking_enabled", return_value=False), \
                closing(PagedEditor("doc", b"synthetic DOC")) as editor, \
                patch("desktop.paged_editor.preview_with_cache_state") as preview_lookup, \
                patch.object(editor, "render_page", return_value={"page": 1}) as render:
            result = editor.render(editor.data, 1)
            self.assertEqual(result, {"page": 1})
            preview_lookup.assert_not_called()
            self.assertEqual(render.call_args.args[4:6], (None, False))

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
                ), closing(CanvasSession()) as canvas:
                    store.initialize()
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
                ), patch.object(preview, "CACHE", root / "previews"), closing(CanvasSession()) as canvas:
                    store.initialize()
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


if __name__ == "__main__":
    unittest.main()
