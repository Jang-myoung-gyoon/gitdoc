"""Verify supported PDF color ranges after the real desktop save route."""

from contextlib import closing
import io
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pypdfium2 import PdfDocument

from desktop.bridge import detail, edit, edit_pdf_contents, register
from pdf_text_edit import render
import store


def sample():
    with PdfWriter() as writer:
        page = writer.add_blank_page(width=440, height=270)
        fonts = {
            NameObject(f"/{key}"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(family),
            })
            for key, family in (("Regular", "/Helvetica"), ("Bold", "/Times-Bold"))
        }
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject(fonts),
        })
        contents = DecodedStreamObject()
        contents.set_data(
            b"0.12 0.28 0.52 rg BT /Regular 18 Tf 40 210 Td (Reference A12) Tj ET\n"
            b"0.2 0.1 0.3 rg BT /Bold 23 Tf 40 150 Td (Keep A12 Target B34 End C56) Tj ET\n"
        )
        page.replace_contents(contents)
        output = io.BytesIO()
        writer.write(output)
    return output.getvalue()


def raster(data):
    with PdfDocument(data) as pdf, closing(pdf[0]) as page:
        return render(page)


def region(boxes, size):
    width, height = size
    return (math.floor(min(box[0] for box in boxes) * width),
            math.floor(min(box[1] for box in boxes) * height),
            math.ceil(max(box[2] for box in boxes) * width),
            math.ceil(max(box[3] for box in boxes) * height))


class PdfColorPreservationTests(unittest.TestCase):
    def test_other_line_color_keeps_the_entire_reference(self):
        self.check_range(same_line=False)

    def test_same_line_color_keeps_text_before_selection(self):
        self.check_range(same_line=True)

    def check_range(self, *, same_line):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ):
            store.initialize()
            original = sample()
            path = Path(folder) / "range.pdf"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic PDF color ranges")
            base = detail(doc, "main")["branch"]["head_id"]
            reference, target = edit_pdf_contents(doc, base, 1)
            start = target["text"].index("Target")
            end = start + len("Target B34")
            saved = edit(doc, "main", base, {
                "operation": "recolor_text_range", "page": 1, "index": target["index"],
                "original": target["text"], "color": "#C53140", "start": start, "end": end,
            }, "Recolor the synthetic PDF range")
            with store.database(readonly=True) as database:
                version = store.find_version(database, doc, saved["id"], "content, extension")
            self.assertEqual(version["extension"], "pdf")
            reopened = PdfReader(io.BytesIO(version["content"])).pages[0]
            original_page = PdfReader(io.BytesIO(original)).pages[0]
            self.assertEqual(reopened.extract_text(), original_page.extract_text())
            shows = [arguments[0].original_bytes
                     for arguments, operator in reopened.get_contents().operations
                     if operator == b"Tj"]
            self.assertEqual(shows, [item.encode("ascii") for item in (
                reference["text"], target["text"][:start],
                target["text"][start:end], target["text"][end:],
            )])
            self.assertEqual(
                [item["fill_color"] for item in edit_pdf_contents(doc, saved["id"], 1)],
                [reference["fill_color"], target["fill_color"], "#C53140", target["fill_color"]],
            )
            before, after = raster(original), raster(version["content"])
            delta = ImageChops.difference(before, after)
            protected = target["char_boxes"][:start] if same_line else [reference["box"]]
            protected_roi = region(protected, delta.size)
            target_roi = region(target["char_boxes"][start:end], delta.size)

            def changed_pixels(roi):
                return sum(pixel != (0, 0, 0) for pixel in delta.crop(roi).get_flattened_data())

            protected_count = changed_pixels(protected_roi)
            target_count = changed_pixels(target_roi)
            operation = "same-line-color" if same_line else "other-line-color"
            label = f"pdf-{operation}-reopened"
            report = (f"{label} protected={protected_roi} changed={protected_count} "
                      f"target={target_roi} changed={target_count}")
            print(report)
            artifacts = os.environ.get("DOCVERS_QA_ARTIFACTS")
            if artifacts and (protected_count != 0 or target_count == 0):
                for kind, image in (("before", before), ("after", after), ("diff", delta)):
                    image.save(Path(artifacts) / f"{label}-{kind}.png")
                (Path(artifacts) / f"{label}.txt").write_text(report, encoding="utf-8")
            self.assertEqual(protected_count, 0, report)
            self.assertGreater(target_count, 0, report)
