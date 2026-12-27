import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from PIL import Image
from pypdf.annotations import Highlight, Link, Text
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject,
    RectangleObject, TextStringObject,
)
from pypdfium2 import PdfDocument

from editing import edit_pdf, read_pdf_notes
from qa.engine_contracts.document_repository import document_repository
from desktop.pdf_exports import annotation_summary, embedded_image_png, plain_text
from pdf_edit import extract_pdf_pages
from pdf_text_edit import render


def write(writer):
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def pdf_pages(data):
    return list(PdfReader(io.BytesIO(data)).pages)


def mixed_pages():
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for index, (width, height, label) in enumerate([
        (200, 300, "Repeat"), (250, 310, "Excluded"),
        (320, 240, "Repeat"), (360, 280, "Last page"),
    ]):
        page = writer.add_blank_page(width, height)
        if index == 0:
            page["/Parent"][NameObject("/MediaBox")] = page.pop("/MediaBox")
        page.pop("/Resources")
        page["/Parent"][NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 18 Tf 45 80 Td ({label}) Tj ET 0 0 1 rg 45 90 20 10 re f".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
        if index == 2:
            page.cropbox = RectangleObject((10, 20, width - 10, height - 20))
            page.rotate(90)
            writer.add_annotation(index, Text(rect=(20, 40, 35, 55), text="선택 메모"))
    writer.add_annotation(1, Text(rect=(20, 40, 35, 55), text="Excluded note"))
    return writer


class PdfExtractionTests(unittest.TestCase):
    def test_move_then_extract_preserves_original_and_web_pdf_export(self):
        from app import app
        from browser_viewer import WORKSPACE_PREFIX
        from mcp_server import export_document
        with tempfile.TemporaryDirectory() as directory, document_repository():
            folder = Path(directory)
            source, moved, subset = (folder / name for name in
                                     ("fixture.pdf", "moved.pdf", "subset.pdf"))
            data = write(mixed_pages())
            source.write_bytes(data)
            replies = run_bridge(folder, [
                ("register", {"file": str(source), "title": "Synthetic PDF recovery"}),
                ("edit", {"doc": 1, "branch": "main", "base": 1, "reason": "Move fixture page",
                          "fields": {"operation": "move", "page": 4, "destination": 1}}),
                ("save", {"doc": 1, "version": 2, "format": "pdf", "path": str(moved)}),
                ("save_pdf_pages", {"doc": 1, "version": 2, "pages": [3, 1], "path": str(subset)}),
            ], existing_repository=True)
            self.assertEqual(len(replies), 4)
            self.assertTrue(all("result" in reply for reply in replies), replies)
            self.assertEqual(replies[-1]["result"], 2)
            self.assertEqual(source.read_bytes(), data)
            moved_data = moved.read_bytes()
            for file_data, expected in [
                (moved_data, [360, 200, 250, 320]), (subset.read_bytes(), [360, 250]),
            ]:
                self.assertEqual([page.mediabox.width for page in PdfReader(io.BytesIO(file_data)).pages],
                                 expected)

            with patch("preview.CACHE", folder / "previews"), app.test_client() as client:
                for version, expected in ((1, data), (2, moved_data)):
                    path = f"{WORKSPACE_PREFIX}/documents/1/versions/{version}/preview/export.pdf"
                    with client.get(path) as response:
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.mimetype, "application/pdf")
                        self.assertIn("fixture.pdf", response.headers["Content-Disposition"])
                        self.assertEqual(response.data, expected)
                target = folder / "moved.txt"
                self.assertEqual(export_document(1, 2, str(target))["format"], "txt")
                self.assertEqual(target.read_text(encoding="utf-8"),
                                 "Last page\n\nRepeat\n\nExcluded\n\nRepeat\n")

    def test_round_trip_mixed_pages_through_desktop_bridge(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            original, output = folder / "original.pdf", folder / "selection.pdf"
            data = write(mixed_pages())
            original.write_bytes(data)
            digest = hashlib.sha256(data).digest()
            messages = [
                ("register", {"file": str(original), "title": "Synthetic extraction"}),
                ("detail", {"doc": 1}),
                ("save_pdf_pages", {"doc": 1, "version": 1, "pages": [4, 3, 1, 3], "path": str(output)}),
                ("save_pdf_pages", {"doc": 1, "version": 1, "pages": [1], "path": str(original)}),
                ("save_pdf_pages", {"doc": 1, "version": 1, "pages": [5], "path": str(folder / "invalid.pdf")}),
                ("detail", {"doc": 1}),
                ("save", {"doc": 1, "version": 1, "format": "pdf", "path": str(folder / "stored.pdf")}),
            ]
            replies = run_bridge(folder, messages)
            self.assertEqual(replies[2], {"result": 3})
            self.assertIn("같은 이름", replies[3]["error"])
            self.assertIn("페이지 번호", replies[4]["error"])
            self.assertFalse((folder / "invalid.pdf").exists())
            self.assertEqual(replies[1]["result"], replies[5]["result"])
            self.assertEqual(hashlib.sha256(original.read_bytes()).digest(), digest)
            self.assertEqual(hashlib.sha256((folder / "stored.pdf").read_bytes()).digest(), digest)
            extracted = output.read_bytes()
            pages = pdf_pages(extracted)
            self.assertEqual([page.extract_text() for page in pages], ["Repeat", "Repeat", "Last page"])
            self.assertEqual([page.mediabox.width for page in pages], [200, 320, 360])
            self.assertEqual(list(pages[1].cropbox), [10, 20, 310, 220])
            self.assertEqual(pages[1].rotation, 90)
            self.assertEqual(read_pdf_notes(extracted, 2), ["선택 메모"])
            self.assertNotIn(b"Excluded", extracted)
            with PdfDocument(data) as source, PdfDocument(extracted) as result:
                for before, after in enumerate((0, 2, 3)):
                    with closing(source[after]) as original_page, closing(result[before]) as saved_page:
                        source_bitmap, saved_bitmap = render(original_page), render(saved_page)
                        self.assertEqual(source_bitmap.size, saved_bitmap.size)
                        self.assertEqual(source_bitmap.tobytes(), saved_bitmap.tobytes())

    def test_separate_files_preserve_selected_pages_and_roll_back_on_collision(self):
        writer = mixed_pages()
        writer.add_annotation(3, Link(rect=(0, 0, 20, 30), target_page_index=1))
        with tempfile.TemporaryDirectory() as directory, document_repository():
            folder = Path(directory)
            destination = folder / "output"
            destination.mkdir()
            original = folder / "source.pdf"
            data = write(writer)
            original.write_bytes(data)
            collision = destination / "page-3.pdf"
            collision.write_bytes(b"Synthetic existing file")
            operation = "save_separate_pdf_pages"
            args = {"doc": 1, "version": 1, "path": str(destination)}
            replies = run_bridge(folder, [
                ("register", {"file": str(original), "title": "Synthetic split"}),
                (operation, dict(args, pages=[1, 3])),
                (operation, dict(args, pages=[1, 4])),
                (operation, dict(args, pages=[1, True])),
            ], existing_repository=True)
            self.assertIn("같은 이름", replies[1]["error"])
            self.assertIn("안전하게", replies[2]["error"])
            self.assertIn("페이지 번호", replies[3]["error"])
            self.assertEqual(list(destination.iterdir()), [collision])
            self.assertEqual(collision.read_bytes(), b"Synthetic existing file")

            collision.unlink()
            replies = run_bridge(folder, [
                ("detail", {"doc": 1}),
                (operation, dict(args, pages=[3, 1, 3])),
                ("detail", {"doc": 1}),
            ], existing_repository=True)
            self.assertEqual(replies[1], {"result": 2})
            self.assertEqual(replies[0], replies[2])
            self.assertEqual(sorted(file.name for file in destination.iterdir()), ["page-1.pdf", "page-3.pdf"])
            with PdfDocument(data) as source:
                for number in (1, 3):
                    output = destination / f"page-{number}.pdf"
                    reader = PdfReader(output)
                    self.assertEqual(len(reader.pages), 1)
                    self.assertEqual(reader.pages[0].extract_text(), "Repeat")
                    with PdfDocument(output) as exported, closing(exported[0]) as actual, \
                            closing(source[number - 1]) as expected:
                        self.assertEqual(render(actual).tobytes(), render(expected).tobytes())
            self.assertEqual(read_pdf_notes(collision.read_bytes(), 1), ["선택 메모"])
            self.assertEqual(original.read_bytes(), data)

    def test_invalid_selection_and_unsafe_sources(self):
        data = write(mixed_pages())
        for pages in ([], [0], [1, 5], [True], ["1"], [1.5], None):
            with self.subTest(pages=pages), self.assertRaisesRegex(ValueError, "페이지 번호"):
                extract_pdf_pages(data, pages)
        for password in ("", "synthetic-password"):
            writer = mixed_pages()
            writer.encrypt(password)
            with self.assertRaisesRegex(ValueError, "암호가 걸렸거나 서명된"):
                extract_pdf_pages(write(writer), [1])
        writer = mixed_pages()
        signature = DictionaryObject({
            NameObject("/ByteRange"): ArrayObject([NumberObject(n) for n in (0, 20, 40, 10)]),
            NameObject("/Contents"): TextStringObject("synthetic signature marker"),
        })
        writer.root_object[NameObject("/Perms")] = writer._add_object(signature)
        with self.assertRaisesRegex(ValueError, "암호가 걸렸거나 서명된"):
            extract_pdf_pages(write(writer), [1])
        for key in ("/AcroForm", "/OCProperties"):
            writer = mixed_pages()
            writer.root_object[NameObject(key)] = DictionaryObject()
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "안전하게"):
                extract_pdf_pages(write(writer), [1])
        writer = mixed_pages()
        writer.add_annotation(0, Link(rect=(0, 0, 20, 30), target_page_index=1))
        with self.assertRaisesRegex(ValueError, "안전하게"):
            extract_pdf_pages(write(writer), [1])
        writer = mixed_pages()
        annotation = writer.add_annotation(0, Text(rect=(0, 0, 20, 30), text="Unsafe page reference"))
        annotation[NameObject("/P")] = writer.pages[1].indirect_reference
        with self.assertRaisesRegex(ValueError, "안전하게"):
            extract_pdf_pages(write(writer), [1])


class PdfContentExportTests(unittest.TestCase):
    def test_bridge_exports_embedded_png_text_and_annotation_summary(self):
        writer = mixed_pages()
        page = writer.pages[0]
        mask = add_image(writer, "DeviceGray", bytes([255, 128, 64, 0]))
        target = add_image(writer, "DeviceRGB", bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0]))
        target.get_object()[NameObject("/SMask")] = mask
        resources = DictionaryObject({
            NameObject("/Font"): page["/Parent"]["/Resources"]["/Font"],
            NameObject("/XObject"): DictionaryObject({
                NameObject("/Decoy"): add_image(writer, "DeviceGray", bytes([90] * 4)),
                NameObject("/Target"): target,
            }),
        })
        page[NameObject("/Resources")] = resources
        stream = page["/Contents"]
        stream.set_data(stream.get_data() + b" q 20 0 0 20 30 200 cm /Decoy Do Q"
                        b" q 40 0 0 40 150 140 cm /Target Do Q")
        highlight = writer.add_annotation(0, Highlight(
            rect=(44, 78, 105, 98),
            quad_points=ArrayObject([NumberObject(n) for n in (44, 98, 105, 98, 44, 78, 105, 78)]),
        ))
        highlight[NameObject("/T")] = TextStringObject("QA")
        highlight[NameObject("/Contents")] = TextStringObject("한글 하이라이트")
        page[NameObject("/Annots")] = writer._add_object(page["/Annots"])
        data = write(writer)

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            original = folder / "source.pdf"
            original.write_bytes(data)
            source = {"doc": 1, "version": 1}
            replies = run_bridge(folder, [
                ("register", {"file": str(original), "title": "Synthetic content export"}),
                ("pdf_image_targets", dict(source, page=1)),
                ("save_pdf_image", dict(source, page=1, index=1, path=str(folder / "image.png"))),
                ("save_pdf_image", dict(source, page=2, index=0, path=str(folder / "bad.png"))),
                ("save", dict(source, format="txt", path=str(folder / "body.txt"))),
                ("save_pdf_annotations", dict(source, path=str(folder / "annotations.txt"))),
                ("save", dict(source, format="pdf", path=str(folder / "stored.pdf"))),
                ("view", {"doc": 1, "ids": [1]}),
            ])
            self.assertEqual(replies[1], {"result": ["/Decoy", "/Target"]})
            self.assertEqual(replies[2], {"result": "png"})
            self.assertIn("이미지를 선택", replies[3]["error"])
            self.assertFalse((folder / "bad.png").exists())
            self.assertEqual(replies[4:6], [{"result": "txt"}, {"result": "txt"}])
            self.assertEqual(replies[7]["result"]["save_as"], ["pdf", "txt"])
            self.assertEqual(replies[7]["result"]["counts"], [4])
            with Image.open(folder / "image.png") as image:
                self.assertEqual(image.size, (2, 2))
                self.assertEqual(image.mode, "RGBA")
                self.assertEqual(list(image.get_flattened_data()),
                                 [(255, 0, 0, 255), (0, 255, 0, 128), (0, 0, 255, 64), (0, 0, 0, 0)])
            self.assertEqual((folder / "body.txt").read_text(encoding="utf-8"),
                             "Repeat\n\nExcluded\n\nRepeat\n\nLast page\n")
            self.assertEqual((folder / "annotations.txt").read_text(encoding="utf-8"),
                             "페이지 1\n[Highlight] QA\nRepeat\n한글 하이라이트\n\n"
                             "페이지 2\n[Text]\nExcluded note\n\n페이지 3\n[Text]\n선택 메모\n")
            self.assertEqual(original.read_bytes(), data)
            self.assertEqual((folder / "stored.pdf").read_bytes(), data)

    def test_annotation_formats_render_pdf_text_as_literal_content(self):
        writer = mixed_pages()
        note = writer.add_annotation(0, Text(rect=(0, 0, 20, 30), text=(
            "<script>alert(1)</script>\n# Title\n[link](https://example.invalid) & 한글"
        )))
        note[NameObject("/T")] = TextStringObject('QA "Author"')
        data = write(writer)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            original = folder / "source.pdf"
            original.write_bytes(data)
            exports = [
                ("save_pdf_annotations", {"doc": 1, "version": 1, "path": str(folder / f"notes.{extension}")})
                for extension in ("html", "md", "html", "png")
            ]
            replies = run_bridge(folder, [
                ("register", {"file": str(original), "title": "Synthetic annotation formats"}),
                *exports,
            ])
            self.assertEqual(replies[1:3], [{"result": "html"}, {"result": "md"}])
            self.assertIn("같은 이름", replies[3]["error"])
            self.assertIn("확장자", replies[4]["error"])
            self.assertFalse((folder / "notes.png").exists())
            html = (folder / "notes.html").read_text(encoding="utf-8")
            self.assertIn("<h2>페이지 1</h2>", html)
            self.assertIn("[Text] QA &quot;Author&quot;", html)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
            self.assertNotIn("<script>", html)
            self.assertIn("&amp; 한글", html)
            markdown = (folder / "notes.md").read_text(encoding="utf-8")
            self.assertIn("## 페이지 1", markdown)
            self.assertIn(r"> \[Text\] QA \"Author\"", markdown)
            self.assertIn(r"> \<script\>alert\(1\)\<\/script\>", markdown)
            self.assertIn(r"> \# Title", markdown)
            self.assertIn(r"> \[link\]\(https\:\/\/example\.invalid\) \& 한글", markdown)
            for summary in (html, markdown):
                self.assertLess(summary.index("페이지 1"), summary.index("페이지 2"))
                self.assertIn("선택 메모", summary)

    def test_empty_and_encrypted_content_exports_are_explicit(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 300)
        blank = write(writer)
        with self.assertRaisesRegex(ValueError, "OCR"):
            plain_text(blank)
        with self.assertRaisesRegex(ValueError, "주석이 없습니다"):
            annotation_summary(blank)
        writer.encrypt("")
        encrypted = write(writer)
        for export in (plain_text, annotation_summary, lambda data: embedded_image_png(data, 1, 0)):
            with self.assertRaisesRegex(ValueError, "암호가 걸린"):
                export(encrypted)


def add_image(writer, color_space, pixels):
    image = DecodedStreamObject()
    image.set_data(pixels)
    image.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(2),
        NameObject("/Height"): NumberObject(2),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/ColorSpace"): NameObject(f"/{color_space}"),
    })
    return writer._add_object(image)


def run_bridge(folder, messages, *, existing_repository=False):
    from desktop import bridge

    requests = "".join(json.dumps({"op": op, "params": params}) + "\n" for op, params in messages)
    repo_context = nullcontext() if existing_repository else document_repository()
    with (repo_context, patch("preview.CACHE", folder / "previews"),
          io.TextIOWrapper(io.BytesIO(requests.encode("utf-8"))) as stdin,
          io.TextIOWrapper(io.BytesIO()) as stdout,
          patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout)):
        bridge.main()
        stdout.flush()
        return [json.loads(line) for line in stdout.buffer.getvalue().splitlines()]



class PdfEditTests(unittest.TestCase):
    def test_move_preserves_page_references_and_inherited_properties_after_reopen(self):
        writer = PdfWriter()
        moved = writer.add_blank_page(200, 400)
        middle = writer.add_blank_page(300, 500)
        writer.add_blank_page(400, 600)
        parent = moved["/Parent"]
        parent[NameObject("/MediaBox")] = moved.pop("/MediaBox")
        parent[NameObject("/CropBox")] = RectangleObject([10, 20, 190, 390])
        parent[NameObject("/Rotate")] = NumberObject(90)
        middle[NameObject("/Rotate")] = NumberObject(180)
        moved.pop("/Resources")
        parent[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })}),
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 40 80 Td (Moved page) Tj ET")
        moved[NameObject("/Contents")] = writer._add_object(content)
        writer.add_annotation(0, Text(rect=(0, 0, 10, 10), text="Page note"))
        writer.add_annotation(1, Link(rect=(0, 0, 10, 10), target_page_index=0))
        writer.add_named_destination("Moved page", 0)
        writer.add_outline_item("Moved page", 0)
        parent[NameObject("/Kids")] = writer._add_object(parent["/Kids"])

        original = write(writer)
        before = pdf_pages(original)
        edited, receipt = edit_pdf(original, {"operation": "move", "page": 1, "destination": 3})
        reader = PdfReader(io.BytesIO(edited), strict=True)
        after = list(reader.pages)
        self.assertEqual(receipt, (3, None, 0, None))
        self.assertEqual([page.indirect_reference.idnum for page in after],
                         [before[i].indirect_reference.idnum for i in (1, 2, 0)])
        self.assertEqual([page.mediabox.width for page in after], [300, 400, 200])
        self.assertEqual([page.rotation for page in after], [180, 90, 90])
        self.assertEqual(list(after[2].cropbox), [10, 20, 190, 390])
        self.assertEqual(after[2].extract_text(), "Moved page")
        self.assertEqual(read_pdf_notes(edited, 3), ["Page note"])
        self.assertEqual(after[2]["/Annots"][0].get_object().raw_get("/P"), after[2].indirect_reference)
        self.assertEqual(after[0]["/Annots"][0].get_object()["/Dest"][0], after[2].indirect_reference)
        self.assertEqual(reader.get_destination_page_number(reader.named_destinations["Moved page"]), 2)
        self.assertEqual(reader.get_destination_page_number(reader.outline[0]), 2)

        restored, reverse_receipt = edit_pdf(edited, {"operation": "move", "page": 3, "destination": 1})
        self.assertEqual(reverse_receipt, receipt)
        self.assertEqual([page.mediabox.width for page in pdf_pages(restored)], [200, 300, 400])

    def test_move_rejects_invalid_positions(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        writer.add_blank_page(300, 500)
        original = write(writer)
        for invalid in (None, True, 1.0, "1", 0, -1, 3):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "PDF 페이지 번호"):
                    edit_pdf(original, {"operation": "move", "page": invalid, "destination": 2})
                with self.assertRaisesRegex(ValueError, "PDF 페이지 이동 위치"):
                    edit_pdf(original, {"operation": "move", "page": 1, "destination": invalid})
        with self.assertRaisesRegex(ValueError, "다른 이동 위치"):
            edit_pdf(original, {"operation": "move", "page": 1, "destination": 1})

    def test_move_stays_within_one_leaf_parent(self):
        writer = PdfWriter()
        root = writer.root_object.raw_get("/Pages")
        pages = [writer.add_blank_page(width, 400) for width in (200, 300, 400)]
        branches = []
        for siblings, rotation in ((pages[:2], 90), (pages[2:], 180)):
            branch = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Pages"),
                NameObject("/Parent"): root,
                NameObject("/Kids"): ArrayObject([page.indirect_reference for page in siblings]),
                NameObject("/Count"): NumberObject(len(siblings)),
                NameObject("/Rotate"): NumberObject(rotation),
            }))
            for page in siblings:
                page[NameObject("/Parent")] = branch
            branches.append(branch)
        root.get_object()[NameObject("/Kids")] = ArrayObject(branches)
        original = write(writer)
        with self.assertRaisesRegex(ValueError, "PDF 페이지 구조"):
            edit_pdf(original, {"operation": "move", "page": 1, "destination": 3})
        edited, _ = edit_pdf(original, {"operation": "move", "page": 1, "destination": 2})
        self.assertEqual([(page.mediabox.width, page.rotation) for page in pdf_pages(edited)],
                         [(300, 90), (200, 90), (400, 180)])

    def test_import_preserves_inherited_geometry_and_renderable_content(self):
        source = PdfWriter()
        page = source.add_blank_page(300, 420)
        parent = page["/Parent"]
        parent[NameObject("/MediaBox")] = page.pop("/MediaBox")
        parent[NameObject("/CropBox")] = RectangleObject([20, 30, 280, 400])
        parent[NameObject("/Rotate")] = NumberObject(90)
        page.pop("/Resources")
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        parent[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 40 80 Td (Imported page) Tj ET")
        page[NameObject("/Contents")] = source._add_object(content)

        target = PdfWriter()
        target.add_blank_page(210, 310)
        target.add_blank_page(220, 320)
        original = write(target)
        edited, receipt = edit_pdf(original, {"operation": "insert", "page": 2}, write(source))
        before, imported, after = pdf_pages(edited)
        self.assertEqual(receipt, (2, 2, 1, None))
        self.assertEqual([before.mediabox.width, after.mediabox.width], [210, 220])
        self.assertEqual(list(imported.cropbox), [20, 30, 280, 400])
        self.assertEqual(imported.rotation, 90)
        self.assertEqual(imported.extract_text(), "Imported page")
        self.assertEqual(len(pdf_pages(original)), 2)

    def test_rotation_and_unicode_note_preserve_an_existing_annotation(self):
        writer = PdfWriter()
        page = writer.add_blank_page(200, 400)
        page["/Parent"][NameObject("/Rotate")] = NumberObject(270)
        writer.add_annotation(0, Text(rect=(0, 0, 10, 10), text="First"))
        page[NameObject("/Annots")] = writer._add_object(page["/Annots"])
        rotated, receipt = edit_pdf(write(writer), {"operation": "right", "page": 1})
        self.assertEqual(receipt, (1, None, 0, None))
        self.assertEqual(pdf_pages(rotated)[0].rotation, 0)
        edit = {"operation": "note", "page": 1, "note": "한글 메모\n검토 👋"}
        annotated, _ = edit_pdf(rotated, edit)
        self.assertEqual(read_pdf_notes(annotated, 1), ["First", edit["note"]])

    def test_encrypted_and_signed_originals_remain_read_only(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        writer.add_blank_page(300, 500)
        writer.encrypt("")
        operations = [{"operation": "right", "page": 1}, {"operation": "move", "page": 1, "destination": 2}]
        encrypted = write(writer)

        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        writer.add_blank_page(300, 500)
        signature = DictionaryObject({
            NameObject("/FT"): NameObject("/Sig"),
            NameObject("/V"): TextStringObject("signed"),
        })
        writer.root_object[NameObject("/AcroForm")] = DictionaryObject({
            NameObject("/Fields"): ArrayObject([writer._add_object(signature)]),
        })
        signed = write(writer)
        for original in (encrypted, signed):
            for operation in operations:
                with self.assertRaisesRegex(ValueError, "암호가 걸렸거나 서명된"):
                    edit_pdf(original, operation)

    def test_delete_rejects_removing_the_last_page(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        with self.assertRaisesRegex(ValueError, "적어도 한 페이지"):
            edit_pdf(write(writer), {"operation": "delete", "page": 1})
