import asyncio
import io
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdfium2 import PdfDocument

import store
from qa.engine_contracts.document_repository import document_repository
from desktop import bridge
from desktop.pdf_exports import plain_text
from mcp_server import export_document, register_document, server
from page_text import bounds, embedded_text, spread
from pdf_objects import edit_objects, open_objects
from pdf_ocr import searchable_pdf, searchable_pdf_pages
from pdf_text_edit import render


def scan():
    image = Image.new("RGB", (400, 500), "#ede5cd")
    ImageDraw.Draw(image).rectangle((40, 40, 220, 180), outline="black", width=4)
    raster = io.BytesIO()
    image.save(raster, format="PDF")

    out = io.BytesIO()
    writer = PdfWriter(clone_from=io.BytesIO(raster.getvalue()))
    page = writer.pages[0]
    page.cropbox.lower_left = (10, 15)
    page.cropbox.upper_right = (380, 480)
    page.rotate(90)
    writer.add_blank_page(100, 100)
    writer.write(out)
    return out.getvalue()


def image_at(data, index):
    with PdfDocument(data) as document:
        return render(document[index])


class PDFOCRTests(unittest.TestCase):
    def test_mcp_creates_a_searchable_draft_at_the_recognized_position(self):
        original = scan()
        lines = [spread("Invoice 543", [.12, .24, .57, .33]), spread("Next line", [.12, .36, .43, .44])]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(store, "DATABASE", folder / "qa.sqlite3"), \
                    patch("pdf_ocr.recognize_image", return_value=lines), document_repository():
                source, exported = folder / "scan.pdf", folder / "searchable.pdf"
                source.write_bytes(original)
                base = register_document(str(source), "Scanned PDF")["version"]
                document_id, base_id = base["document_id"], base["id"]
                _, result = asyncio.run(server.call_tool("edit_revision", {
                    "document_id": document_id,
                    "base_version_id": base_id,
                    "edit": {"operation": "ocr_page", "page": 1},
                    "reason": "Add a search layer",
                }))
                saved = result["version"]
                self.assertEqual(saved["status"], "pending")
                self.assertEqual(saved["base_id"], base_id)
                export_document(document_id, saved["id"], str(exported))
            output = exported.read_bytes()
            self.assertEqual(source.read_bytes(), original)
            reader = PdfReader(exported)
            self.assertEqual(len(reader.pages), 2)
            self.assertEqual(reader.pages[0].rotation, 90)
            self.assertEqual(reader.pages[0].cropbox, PdfReader(source).pages[0].cropbox)
            self.assertEqual(reader.pages[0].extract_text().splitlines(), ["Invoice 543", "Next line"])
            self.assertEqual(reader.pages[1].extract_text(), "")
            self.assertEqual(plain_text(output).decode("utf-8").strip(), "Invoice 543\nNext line")
            with PdfDocument(exported) as pdf, closing(pdf[0].get_textpage()) as text:
                with closing(text.search("Invoice 543")) as search:
                    self.assertIsNotNone(search.get_next())
            selected = embedded_text(exported, 1, tight=True)
            self.assertEqual(["".join(value for value, _ in line) for line in selected], ["Invoice 543", "Next line"])
            for geometry, expected in zip(selected, lines):
                for value, reference in zip(bounds(geometry), bounds(expected)):
                    self.assertAlmostEqual(value, reference, delta=.025)
            for index in range(2):
                self.assertIsNone(ImageChops.difference(image_at(original, index), image_at(output, index)).getbbox())

    def test_desktop_saves_multiple_pages_as_one_revision_or_leaves_history_unchanged(self):
        fixture = scan()
        writer = PdfWriter(clone_from=io.BytesIO(fixture))
        writer.append_pages_from_reader(PdfReader(io.BytesIO(fixture)))
        binary = io.BytesIO()
        writer.write(binary)
        original = binary.getvalue()
        first = [spread("Invoice 543", [.12, .24, .57, .33])]
        third = [spread("Archive 789", [.12, .36, .43, .44])]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(store, "DATABASE", folder / "qa.sqlite3"), document_repository():
                source, exported = folder / "batch.pdf", folder / "searchable.pdf"
                source.write_bytes(original)
                bridge.register(str(source), "Synthetic multi-page scan")
                history = bridge.detail(1)
                fields = {"operation": "ocr_pages", "pages": [3, 1, 3]}
                with patch("pdf_ocr.recognize_image", side_effect=[first, []]):
                    with self.assertRaisesRegex(ValueError, "인식하지 못했습니다"):
                        bridge.edit(1, "main", 1, fields, "Batch OCR")
                self.assertEqual(bridge.detail(1), history)
                with patch("pdf_ocr.recognize_image", side_effect=[first, third]) as recognize:
                    saved = bridge.edit(1, "main", 1, fields, "Batch OCR")
                    self.assertEqual(recognize.call_count, 2)
                self.assertEqual(saved["id"], 2)
                bridge.save_file(1, saved["id"], exported, "pdf")

            self.assertEqual(source.read_bytes(), original)
            updated = exported.read_bytes()
            self.assertEqual([page.extract_text().strip() for page in PdfReader(exported).pages],
                             ["Invoice 543", "", "Archive 789", ""])
            self.assertEqual(plain_text(updated).decode().split(), ["Invoice", "543", "Archive", "789"])
            for index in range(4):
                self.assertIsNone(ImageChops.difference(image_at(original, index), image_at(updated, index)).getbbox())
            with patch("pdf_ocr.recognize_image") as recognize:
                for selection in ([], [1, True], [1, 5], [1.0], "1"):
                    with self.subTest(selection=selection), self.assertRaisesRegex(ValueError, "페이지 번호"):
                        searchable_pdf_pages(original, selection)
                with self.assertRaisesRegex(ValueError, "이미"):
                    searchable_pdf_pages(updated, [2, 3])
                recognize.assert_not_called()

    def test_no_text_protected_pdf_and_repeated_ocr_return_no_output(self):
        original = scan()
        with patch("pdf_ocr.recognize_image", return_value=[]):
            with self.assertRaisesRegex(ValueError, "인식하지 못했습니다"):
                searchable_pdf(original, 1)
            with self.assertRaisesRegex(ValueError, "페이지 번호"):
                searchable_pdf(original, 3)
            output = io.BytesIO()
            writer = PdfWriter(clone_from=PdfReader(io.BytesIO(original)))
            writer.encrypt("fixture")
            writer.write(output)
            with self.assertRaisesRegex(ValueError, "암호"):
                searchable_pdf(output.getvalue(), 1)
        with patch("pdf_ocr.recognize_image", return_value=[spread("Search", [.12, .24, .4, .32])]):
            result = searchable_pdf(original, 1)
        with patch("pdf_ocr.recognize_image") as recognize, self.assertRaisesRegex(ValueError, "이미"):
            searchable_pdf(result, 1)
        recognize.assert_not_called()

    def test_existing_gitdoc_shapes_remain_editable(self):
        original = edit_objects(scan(), 1, [{"kind": "ellipse", "box": [.2, .3, .4, .5]}])
        with patch("pdf_ocr.recognize_image", return_value=[spread("Archive", [.1, .15, .3, .19])]):
            result = searchable_pdf(original, 1)
        self.assertEqual(open_objects(result, 1)[0], open_objects(original, 1)[0])
        self.assertEqual(PdfReader(io.BytesIO(edit_objects(result, 1, []))).pages[0].extract_text().strip(), "Archive")
