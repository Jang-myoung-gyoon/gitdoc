import ctypes
import io
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pypdfium2 import PdfDocument, raw

import store
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.pdf_raster import pdftoppm_double
from desktop.bridge import edit, edit_pdf_contents
from mcp_server import get_preview_info, register_document, render_document_page
from pdf_text_edit import pdf_text_targets, recolor_pdf_text, recolor_pdf_text_range, replace_pdf_text


def sample(rows=(("Alpha original", 30, 170), ("Alpha original", 30, 100), ("Keep this text", 30, 55))):
    def add_line(pdf, page, font, text, x, y, color=(0, 0, 0, 255)):
        data = text.encode("utf-16-le") + b"\x00\x00"
        obj = raw.FPDFPageObj_CreateTextObj(pdf, font, 18)
        assert raw.FPDFText_SetText(obj, (ctypes.c_ushort * (len(data)//2)).from_buffer_copy(data))
        assert raw.FPDFPageObj_SetFillColor(obj, *color)
        raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, y)
        raw.FPDFPage_InsertObject(page, obj)
    source = io.BytesIO()
    with PdfDocument.new() as pdf:
        font = raw.FPDFText_LoadStandardFont(pdf, b"Helvetica")
        with closing(pdf.new_page(360, 240)) as page:
            for row in rows:
                add_line(pdf, page, font, *row)
            page.gen_content()
        pdf.save(source)
    return source.getvalue()


def write_pdf(writer):
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def with_stream(writer, stream_data):
    stream = DecodedStreamObject()
    stream.set_data(stream_data)
    writer.pages[0].replace_contents(stream)
    return write_pdf(writer)


def rendered(data):
    with PdfDocument(data) as pdf, closing(pdf[0]) as page, closing(page.render(scale=2)) as bitmap:
        return bitmap.to_pil().convert("RGB").copy()


class PdfTextEditTests(unittest.TestCase):
    def setUp(self):
        self.prepare_raster()

    def prepare_raster(self):
        # qa/engine_contracts/office_regressions overrides this to render with Poppler.
        self.enterContext(pdftoppm_double())

    def test_recolor_middle_of_second_duplicate_and_reopen_draft(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "DATABASE", Path(folder)/"qa.sqlite3"), document_repository():
            store.set_desktop_review(True)
            original = sample()
            path = Path(folder)/"source.pdf"
            path.write_bytes(original)
            version = register_document(str(path), "PDF range QA")["version"]
            doc, base = version["document_id"], version["id"]
            first, target, last = edit_pdf_contents(doc, base, 1)
            self.assertEqual(first["text"], target["text"])
            for item in (first, target, last):
                boxes = item["char_boxes"]
                self.assertEqual(len(boxes), len(item["text"]))
                self.assertTrue(all(0 <= l < r <= 1 and 0 <= t < b <= 1 for l, t, r, b in boxes))
                self.assertTrue(all(a[2] == b[0] for a, b in zip(boxes, boxes[1:])))
            fields = dict(operation="recolor_text_range", page=1, index=target["index"],
                          original=target["text"], color="#1976D2", start=2, end=4)
            saved = edit(doc, "main", base, fields, "Color the middle of the second object")
            self.assertEqual(saved["status"], "pending")
            with store.database(readonly=True) as db:
                self.assertEqual(store.find_version(db, doc, base, "content")["content"], original)
                changed = store.find_version(db, doc, saved["id"], "content, extension")
            self.assertEqual(changed["extension"], "pdf")
            self.assertEqual(path.read_bytes(), original)
            reopened = PdfReader(io.BytesIO(changed["content"])).pages[0]
            self.assertEqual(reopened.extract_text(), PdfReader(io.BytesIO(original)).pages[0].extract_text())
            self.assertEqual([(item["text"], item["fill_color"])
                              for item in edit_pdf_contents(doc, saved["id"], 1)],
                             [("Alpha original", "#000000"), ("Al", "#000000"), ("ph", "#1976D2"),
                              ("a original", "#000000"), ("Keep this text", "#000000")])
            delta = ImageChops.difference(rendered(original), rendered(changed["content"]))
            left, top, right, bottom = delta.getbbox()
            selected = target["char_boxes"][2:4]
            self.assertGreaterEqual(left, selected[0][0] * delta.width - 1)
            self.assertLessEqual(right, selected[-1][2] * delta.width + 1)
            self.assertGreaterEqual(top, min(box[1] for box in selected) * delta.height - 1)
            self.assertLessEqual(bottom, max(box[3] for box in selected) * delta.height + 1)
            _, png = render_document_page(doc, saved["id"], base_version_id=base)
            self.assertEqual(png.to_image_content().mimeType, "image/png")

    def test_recolor_literal_ascii_keeps_stream_neighbors_and_restores_fill(self):
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.pages[0]["/Resources"]["/Font"]["/FXF1"][NameObject("/Name")] = NameObject("/FXF1")
        stream = (b"0.1250000001 g\nBT /FXF1 18 Tf 1 0 0 1 30.123456789 170 Tm "
                  b"(Ab\\103D) Tj\nET\nBT /FXF1 18 Tf 30 100 Td (Neighbor) Tj ET\n")
        original = with_stream(writer, stream)
        result = recolor_pdf_text_range(original, 1, 0, "AbCD", "#EE362B", 1, 3)
        saved_page = PdfReader(io.BytesIO(result)).pages[0]
        saved_stream = saved_page.get_contents().get_data()
        before, after = stream.split(b"(Ab\\103D) Tj")
        self.assertTrue(saved_stream.startswith(before))
        self.assertTrue(saved_stream.endswith(after))
        self.assertIn(b"<41> Tj", saved_stream)
        self.assertIn(b"<6243> Tj", saved_stream)
        self.assertIn(b"<44> Tj", saved_stream)
        self.assertEqual(saved_page.extract_text(), "AbCD\nNeighbor")
        self.assertEqual([item["fill_color"] for item in pdf_text_targets(original, 1)],
                         ["#202020", "#202020"])
        self.assertEqual([item["fill_color"] for item in pdf_text_targets(result, 1)],
                         ["#202020", "#EE362B", "#202020", "#202020"])

    def test_range_keeps_another_page_using_the_same_content_stream_intact(self):
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        first = writer.pages[0]
        second = writer.add_blank_page(width=360, height=240)
        for key in ("/Contents", "/Resources"):
            second[NameObject(key)] = first.raw_get(key)
        original = write_pdf(writer)
        before = PdfReader(io.BytesIO(original))
        self.assertNotEqual(before.pages[0].indirect_reference, before.pages[1].indirect_reference)
        self.assertEqual(before.pages[0].raw_get("/Contents"), before.pages[1].raw_get("/Contents"))
        result = recolor_pdf_text_range(original, 2, 1, "Alpha original", "#EE362B", 2, 4)
        after = PdfReader(io.BytesIO(result))
        self.assertEqual(after.pages[0].get_contents().get_data(), before.pages[0].get_contents().get_data())
        self.assertEqual(after.pages[1].extract_text(), before.pages[1].extract_text())
        self.assertIsNone(ImageChops.difference(rendered(original), rendered(result)).getbbox())

        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.add_page(writer.pages[0])
        aliased_page = write_pdf(writer)
        self.assertNotIn("char_boxes", pdf_text_targets(aliased_page, 2)[1])
        with self.assertRaises(ValueError):
            recolor_pdf_text_range(aliased_page, 2, 1, "Alpha original", "#EE362B", 2, 4)

    def test_range_rejects_ambiguous_unsupported_or_invisible_text(self):
        ambiguous = sample((("Alpha original", 30, 170), ("Alpha original", 30, 170)))
        for target in pdf_text_targets(ambiguous, 1):
            self.assertNotIn("char_boxes", target)
        with self.assertRaises(ValueError):
            recolor_pdf_text_range(ambiguous, 1, 0, "Alpha original", "#1976D2", 2, 4)

        source = sample()
        writer = PdfWriter(clone_from=io.BytesIO(source))
        stream = writer.pages[0].get_contents().get_data()
        kerned = with_stream(writer, stream.replace(b"[<416C706861206F726967696E616C>]",
                                                   b"[<416C70> 2 <6861206F726967696E616C>]"))
        writer = PdfWriter(clone_from=io.BytesIO(source))
        font = writer.pages[0]["/Resources"]["/Font"]["/FXF1"]
        font[NameObject("/Encoding")] = DictionaryObject({NameObject("/BaseEncoding"): NameObject("/WinAnsiEncoding")})
        custom_font = write_pdf(writer)
        faded = sample((("Alpha original", 30, 170, (0, 0, 0, 128)),))
        for data in (kerned, custom_font, faded):
            with self.subTest(data=data):
                self.assertNotIn("char_boxes", pdf_text_targets(data, 1)[0])
                with self.assertRaises(ValueError):
                    recolor_pdf_text_range(data, 1, 0, "Alpha original", "#1976D2", 2, 4)

        white = sample((("Alpha original", 30, 170, (255, 255, 255, 255)),))
        with self.assertRaises(ValueError):
            recolor_pdf_text_range(white, 1, 0, "Alpha original", "#1976D2", 2, 4)
        for start, end in ((-1, 1), (3, 3), (5, 6), (2, 15), (True, 3)):
            with self.assertRaisesRegex(ValueError, "다시 선택"):
                recolor_pdf_text_range(source, 1, 0, "Alpha original", "#1976D2", start, end)

    def test_range_rejects_signed_and_encrypted_pdf(self):
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.root_object[NameObject("/Perms")] = DictionaryObject()
        signed = write_pdf(writer)
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.encrypt("test-password")
        encrypted = write_pdf(writer)
        for data in (signed, encrypted):
            with self.assertRaisesRegex(ValueError, "암호"):
                recolor_pdf_text_range(data, 1, 0, "Alpha original", "#1976D2", 2, 4)

    def test_same_text_separate_objects_with_original_format_draft_and_render(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "DATABASE", Path(folder)/"qa.sqlite3"), document_repository():
            store.set_desktop_review(True)
            path = Path(folder)/"source.pdf"
            original = sample()
            path.write_bytes(original)
            version = register_document(str(path), "PDF text QA")["version"]
            doc, base = version["document_id"], version["id"]
            targets = edit_pdf_contents(doc, base, 1)
            self.assertEqual([item["text"] for item in targets], ["Alpha original", "Alpha original", "Keep this text"])
            self.assertLess(targets[0]["box"][1], targets[1]["box"][1])
            with self.assertRaisesRegex(ValueError, "다시 선택"):
                replace_pdf_text(original, 1, targets[1]["index"], "wrong", "Beta")
            with self.assertRaises(ValueError):
                replace_pdf_text(original, 1, targets[1]["index"], targets[1]["text"], "WWW" * 30)
            saved = edit(doc, "main", base, {"operation": "replace_text_object", "page": 1,
                         "index": targets[1]["index"], "original": targets[1]["text"], "replacement": "Beta"},
                         "Edit second duplicate")
            self.assertEqual(saved["status"], "pending")
            with store.database(readonly=True) as db:
                original_row = store.find_version(db, doc, base, "content")
                edited = store.find_version(db, doc, saved["id"], "content, extension")
            self.assertEqual(original_row["content"], original)
            self.assertEqual(edited["extension"], "pdf")
            self.assertEqual(PdfReader(io.BytesIO(edited["content"])).pages[0].extract_text().splitlines(),
                             ["Alpha original", "Beta", "Keep this text"])
            self.assertEqual(get_preview_info(doc, saved["id"], base)["page_counts"], [1, 1])
            _, png = render_document_page(doc, saved["id"], base_version_id=base)
            self.assertEqual(png.to_image_content().mimeType, "image/png")

    def test_recolor_through_desktop_bridge_preserves_text_and_the_original_version(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "DATABASE", Path(folder)/"qa.sqlite3"), document_repository():
            store.set_desktop_review(True)
            original = sample()
            path = Path(folder)/"source.pdf"
            path.write_bytes(original)
            version = register_document(str(path), "PDF color QA")["version"]
            doc, base = version["document_id"], version["id"]
            targets = edit_pdf_contents(doc, base, 1)
            self.assertEqual([item["fill_color"] for item in targets], ["#000000"] * 3)
            fields = dict(operation="recolor_text_object", page=1, index=targets[1]["index"],
                          original=targets[1]["text"], color="#1976D2")
            for changes, message in (({"original": "stale"}, "다시 선택"),
                                     ({"color": "#000000"}, "바뀌지"),
                                     ({"color": "#12345678"}, "#RRGGBB")):
                with self.assertRaisesRegex(ValueError, message):
                    edit(doc, "main", base, fields | changes, "Invalid color edit")
            saved = edit(doc, "main", base, fields, "Color the second object")
            self.assertEqual(saved["status"], "pending")
            self.assertEqual([item["fill_color"] for item in edit_pdf_contents(doc, saved["id"], 1)],
                             ["#000000", "#1976D2", "#000000"])
            with store.database(readonly=True) as db:
                self.assertEqual(store.find_version(db, doc, base, "content")["content"], original)
                changed = store.find_version(db, doc, saved["id"], "content, extension")
            self.assertEqual(changed["extension"], "pdf")
            reopened = PdfReader(io.BytesIO(changed["content"])).pages[0]
            self.assertEqual(reopened.extract_text(),
                             PdfReader(io.BytesIO(original)).pages[0].extract_text())
            # Inspect an actual RGB fill operator in the saved PDF independently of PDFium.
            fills = [params for params, op in reopened.get_contents().operations if op == b"rg"]
            self.assertIn((25, 118, 210), [tuple(round(float(v) * 255) for v in rgb) for rgb in fills])
            _, png = render_document_page(doc, saved["id"], base_version_id=base)
            self.assertEqual(png.to_image_content().mimeType, "image/png")

    def test_recolor_preserves_partial_opacity_and_rejects_invisible_fill(self):
        original = sample((("Faded text", 30, 170, (21, 70, 120, 128)),))
        changed = recolor_pdf_text(original, 1, 0, "Faded text", "#EE362B")
        self.assertEqual(pdf_text_targets(changed, 1)[0]["fill_color"], "#EE362B")
        for data in (original, changed):
            states = PdfReader(io.BytesIO(data)).pages[0]["/Resources"]["/ExtGState"]
            self.assertTrue(any(round(float(state.get_object().get("/ca", 1)) * 255) == 128
                                for state in states.values()))
        invisible = sample((("Invisible text", 30, 170, (21, 70, 120, 0)),))
        self.assertNotIn("fill_color", pdf_text_targets(invisible, 1)[0])
        with self.assertRaises(ValueError):
            recolor_pdf_text(invisible, 1, 0, "Invisible text", "#EE362B")

    def test_recolor_rotated_crop_and_reject_encrypted_input(self):
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.pages[0].rotate(90)
        writer.pages[0].cropbox.lower_left = (15, 20)
        writer.pages[0].cropbox.upper_right = (340, 220)
        output = io.BytesIO()
        writer.write(output)
        rotated = output.getvalue()
        changed = recolor_pdf_text(rotated, 1, 0, "Alpha original", "#0Ac459")
        target = pdf_text_targets(changed, 1)[0]
        self.assertEqual(target["fill_color"], "#0AC459")
        page = PdfReader(io.BytesIO(changed)).pages[0]
        self.assertEqual(page.rotation, 90)
        self.assertEqual(page.cropbox.lower_left, (15, 20))
        writer.encrypt("test-password")
        encrypted = io.BytesIO()
        writer.write(encrypted)
        with self.assertRaisesRegex(ValueError, "암호"):
            recolor_pdf_text(encrypted.getvalue(), 1, 0, "Alpha original", "#0Ac459")

    def test_paragraph_saves_changed_lines_in_one_draft_and_preserves_neighbor(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "DATABASE", Path(folder)/"qa.sqlite3"), document_repository():
            store.set_desktop_review(True)
            path = Path(folder)/"source.pdf"
            original = sample((("Alpha original", 30, 170), ("Keep middle line", 30, 145),
                               ("Third original", 30, 120), ("Keep this text", 180, 95)))
            path.write_bytes(original)
            version = register_document(str(path), "PDF paragraph QA")["version"]
            doc, base = version["document_id"], version["id"]
            targets = edit_pdf_contents(doc, base, 1)
            self.assertEqual([t.get("paragraph_index") for t in targets], [0, 0, 0, None])
            self.assertEqual(targets[2]["paragraph_text"], "Alpha original\nKeep middle line\nThird original")
            self.assertLess(targets[2]["paragraph_box"][1], targets[2]["box"][1])
            fields = dict(operation="replace_text_paragraph", page=1, index=targets[2]["paragraph_index"],
                          original=targets[2]["paragraph_text"], replacement="New alpha\nKeep middle line\nNew third")
            saved = edit(doc, "main", base, fields, "Change two lines")
            self.assertEqual(saved["status"], "pending")
            with store.database(readonly=True) as db:
                self.assertEqual(store.find_version(db, doc, base, "content")["content"], original)
                changed = store.find_version(db, doc, saved["id"], "content, extension")
            self.assertEqual(changed["extension"], "pdf")
            reopened = PdfReader(io.BytesIO(changed["content"])).pages[0]
            self.assertEqual(reopened.extract_text().splitlines(),
                             ["New alpha", "Keep middle line", "New third", "Keep this text"])
            self.assertEqual(get_preview_info(doc, saved["id"], base)["page_counts"], [1, 1])
            _, png = render_document_page(doc, saved["id"], base_version_id=base)
            self.assertEqual(png.to_image_content().mimeType, "image/png")

    def test_paragraph_rejects_wrong_line_count_overflow_and_cross_group_selection(self):
        original = sample((("Alpha original", 30, 170), ("Beta original", 30, 145), ("Keep text", 180, 120)))
        with self.assertRaisesRegex(ValueError, "줄 수"):
            replace_pdf_text(original, 1, 0, "Alpha original\nBeta original", "One line", paragraph=True)
        with self.assertRaisesRegex(ValueError, "본문 상자"):
            replace_pdf_text(original, 1, 0, "Alpha original\nBeta original", "Alpha\n" + "W" * 30,
                             paragraph=True)
        with self.assertRaisesRegex(ValueError, "문단을 다시 선택"):
            replace_pdf_text(original, 1, 1, "Beta original\nKeep text", "Beta\nKeep", paragraph=True)

    def test_rotated_page_and_unrenderable_new_glyph(self):
        second = io.BytesIO()
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.pages[0].rotate(90)
        writer.write(second)
        rotated = second.getvalue()
        target = pdf_text_targets(rotated, 1)[0]
        self.assertTrue(all(0.0 <= v <= 1.0 for v in target["box"]))
        changed = replace_pdf_text(rotated, 1, target["index"], target["text"], "Beta")
        page = PdfReader(io.BytesIO(changed)).pages[0]
        self.assertEqual(page.rotation, 90)
        self.assertEqual(page.extract_text().splitlines()[0], "Beta")
        with self.assertRaises(ValueError):
            replace_pdf_text(rotated, 1, target["index"], target["text"], "한글")

    def test_encrypted_pdf_has_no_editable_targets(self):
        output = io.BytesIO()
        writer = PdfWriter(clone_from=io.BytesIO(sample()))
        writer.encrypt("test-password")
        writer.write(output)
        with self.assertRaisesRegex(ValueError, "암호"):
            pdf_text_targets(output.getvalue(), 1)
