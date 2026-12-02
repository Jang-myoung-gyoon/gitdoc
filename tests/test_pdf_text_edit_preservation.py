"""Verify supported PDF text edits through the desktop save route."""

from contextlib import closing
import io
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pypdfium2 import PdfDocument

from desktop.bridge import detail, edit, edit_pdf_contents, pdf_objects, register
from pdf_objects import text_form
from pdf_text_edit import render
import store


def sample(*, paragraph=False):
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
        reference = b"0.12 0.28 0.52 rg BT /Regular 18 Tf 40 210 Td (Reference A12) Tj ET\n"
        target = b"0.2 0.1 0.3 rg BT /Bold 23 Tf 40 150 Td (Keep A12 Target B34 End C56) Tj ET\n"
        if paragraph:
            target += b"BT /Bold 23 Tf 40 122 Td (Keep second C56) Tj ET\n"
        contents.set_data(reference + target)
        page.replace_contents(contents)
        output = io.BytesIO()
        writer.write(output)
    return output.getvalue()


def raster(data):
    with PdfDocument(data) as pdf, closing(pdf[0]) as page:
        return render(page)


def mixed_language_sample():
    # Use top-level text rather than a GitDoc form object so the same body
    # selection path used for imported documents can address these lines.
    with PdfWriter() as writer:
        page = writer.add_blank_page(width=440, height=270)
        form = text_form("기준 English A12\n대상 English B34", 440, 270, writer)
        page[NameObject("/Resources")] = form["/Resources"]
        page.replace_contents(form)
        page.merge_page(PdfReader(io.BytesIO(sample())).pages[0])
        output = io.BytesIO()
        writer.write(output)
    return output.getvalue()


def region(boxes, size):
    width, height = size
    return (math.floor(min(box[0] for box in boxes) * width),
            math.floor(min(box[1] for box in boxes) * height),
            math.ceil(max(box[2] for box in boxes) * width),
            math.ceil(max(box[3] for box in boxes) * height))


def pixel_checkpoint(before, after, protected, target, stage, *, target_changed=True):
    if before.mode != "RGB" or after.mode != "RGB" or before.size != after.size:
        raise AssertionError("PDF checkpoint requires matching RGB rasters")
    delta = ImageChops.difference(before, after)
    protected_roi = region(protected, before.size)
    target_roi = region(target, before.size)

    def changed_pixels(roi):
        left, top, right, bottom = roi
        if not (0 <= left < right <= before.width and 0 <= top < bottom <= before.height):
            raise AssertionError(f"ROI outside reference frame: {roi}")
        return sum(pixel != (0, 0, 0) for pixel in delta.crop(roi).get_flattened_data())

    protected_count = changed_pixels(protected_roi)
    target_count = changed_pixels(target_roi)
    label = f"pdf-{stage}"
    report = (f"{label} protected={protected_roi} changed={protected_count} "
              f"target={target_roi} changed={target_count} expected_target_change={target_changed}")
    print(report)
    if protected_count != 0 or (target_count > 0) != target_changed:
        configured = os.environ.get("DOCVERS_QA_ARTIFACTS")
        artifacts = Path(configured) if configured else Path(tempfile.mkdtemp(prefix="gitdoc-pixel-failure-"))
        artifacts.mkdir(parents=True, exist_ok=True)
        for kind, image in (("before", before), ("after", after), ("diff", delta)):
            image.save(artifacts / f"{label}-{kind}.png")
        (artifacts / f"{label}.txt").write_text(report, encoding="utf-8")
        print(f"Pixel failure evidence: {artifacts}")
    return protected_count, target_count, report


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
            protected = target["char_boxes"][:start] if same_line else [reference["box"]]
            selected = target["char_boxes"][start:end]
            operation = "same-line-color" if same_line else "other-line-color"
            protected_count, target_count, report = pixel_checkpoint(
                before, after, protected, selected, f"{operation}-reopened",
            )
            self.assertEqual(protected_count, 0, report)
            self.assertGreater(target_count, 0, report)
            if not same_line:
                # Keep the intended target edit and recolor exactly one protected glyph.
                injected = edit(doc, "main", saved["id"], {
                    "operation": "recolor_text_range", "page": 1, "index": reference["index"],
                    "original": reference["text"], "color": "#FF3100", "start": 0, "end": 1,
                }, "Inject a protected glyph recolor into the synthetic PDF")
                with store.database(readonly=True) as database:
                    mutated = store.find_version(database, doc, injected["id"], "content")
                changed = raster(mutated["content"])
                protected_count, injected_target_count, report = pixel_checkpoint(
                    before, changed, protected, selected, f"{operation}-injected-reopened",
                )
                self.assertGreater(protected_count, 0, report)
                self.assertEqual(injected_target_count, target_count, report)
                self.assertEqual(ImageChops.difference(after, changed).crop(
                    region(selected, before.size)).getbbox(), None, report)


class PdfTextReplacementPreservationTests(unittest.TestCase):
    def test_replaces_embedded_korean_body_text_and_keeps_mixed_style_neighbors(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ):
            store.initialize()
            original = mixed_language_sample()
            path = Path(folder) / "mixed-language.pdf"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic mixed-language PDF")
            base = detail(doc, "main")["branch"]["head_id"]
            targets = edit_pdf_contents(doc, base, 1)
            self.assertEqual([item["text"] for item in targets], [
                "기준 English A12", "대상 English B34", "Reference A12", "Keep A12 Target B34 End C56",
            ])
            target = targets[1]
            replacement = "대기 English A12"
            self.assertNotIn("char_boxes", target, "CID text has no Latin-only range color control")
            saved = edit(doc, "main", base, {
                "operation": "replace_text_object", "page": 1, "index": target["index"],
                "original": target["text"], "replacement": replacement,
            }, "Replace part of a synthetic embedded-font text line")["id"]
            with store.database(readonly=True) as database:
                version = store.find_version(database, doc, saved, "content, extension")
            self.assertEqual(version["extension"], "pdf")
            reopened = edit_pdf_contents(doc, saved, 1)
            self.assertEqual([item["text"] for item in reopened], [
                replacement if item is target else item["text"] for item in targets
            ])
            before, after = raster(original), raster(version["content"])
            for neighbor in targets:
                if neighbor is target:
                    continue
                protected_count, target_count, report = pixel_checkpoint(
                    before, after, [neighbor["box"]], [target["box"]],
                    f"mixed-language-replacement-neighbor-{neighbor['index']}-reopened",
                )
                self.assertEqual(protected_count, 0, report)
                self.assertGreater(target_count, 0, report)

    def test_replaces_one_existing_line(self):
        self.check_replacement(paragraph=False)

    def test_replaces_one_line_in_an_existing_paragraph(self):
        self.check_replacement(paragraph=True)

    def check_replacement(self, *, paragraph):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ):
            store.initialize()
            original = sample(paragraph=paragraph)
            path = Path(folder) / "replacement.pdf"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic PDF text replacement")
            base = detail(doc, "main")["branch"]["head_id"]
            reference, target, *neighbors = edit_pdf_contents(doc, base, 1)
            if paragraph:
                source, index = target["paragraph_text"], target["paragraph_index"]
                operation = "replace_text_paragraph"
            else:
                source, index = target["text"], target["index"]
                operation = "replace_text_object"
            # Shorter text stays inside the existing line bounds.
            replacement = source.replace("Target B34", "New B34")
            saved = edit(doc, "main", base, {
                "operation": operation, "page": 1, "index": index,
                "original": source, "replacement": replacement,
            }, "Replace a synthetic PDF line")
            with store.database(readonly=True) as database:
                version = store.find_version(database, doc, saved["id"], "content, extension")
            self.assertEqual(version["extension"], "pdf")
            reopened = edit_pdf_contents(doc, saved["id"], 1)
            self.assertEqual([item["text"] for item in reopened],
                             [reference["text"], target["text"].replace("Target B34", "New B34"),
                              *(item["text"] for item in neighbors)])
            before, after = raster(original), raster(version["content"])
            for index, protected in enumerate([reference, *neighbors]):
                protected_count, target_count, report = pixel_checkpoint(
                    before, after, [protected["box"]], [target["box"]],
                    f"{operation}-neighbor-{index}-reopened",
                )
                self.assertEqual(protected_count, 0, report)
                self.assertGreater(target_count, 0, report)


class PdfTextBoxPreservationTests(unittest.TestCase):
    def test_multiline_insertion_keeps_existing_body_in_preview_and_after_reopen(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ):
            store.initialize()
            path = Path(folder) / "textbox.pdf"
            path.write_bytes(sample())
            doc = register(str(path), "Synthetic PDF text box")
            base = detail(doc, "main")["branch"]["head_id"]
            original = pdf_objects(doc, base, 1)
            self.assertEqual(original["objects"], [])
            with Image.open(original["image"]) as image:
                before = image.copy()
            protected = [line["box"] for line in edit_pdf_contents(doc, base, 1)]
            # The blank box is in the lower half of a 440 × 270 point page.
            box = [0.1, 0.62, 0.9, 0.91]
            changed = {"kind": "text", "box": box, "text": "기준 A12\n대상 B34"}
            rows = (
                [box[0], box[1], box[2], box[1] + 17 / 270],
                [box[0], box[1] + 19 / 270, box[2], box[3]],
            )

            def check(stage, version, *, objects=None, expected=None):
                result = pdf_objects(doc, version, 1, objects)
                active = stage != "undo"
                if active:
                    actual, = result["objects"]
                    self.assertEqual({key: actual[key] for key in changed}, changed)
                else:
                    self.assertEqual(result["objects"], [])
                with Image.open(result["image"]) as image:
                    for index, row in enumerate(rows, 1):
                        outside, visible, report = pixel_checkpoint(
                            before, image, protected, [row], f"textbox-line-{index}-{stage}",
                            target_changed=active,
                        )
                        self.assertEqual(outside, 0, report)
                        self.assertEqual(visible > 0, active, report)
                        if expected is not None:
                            outside, different, report = pixel_checkpoint(
                                expected, image, protected, [row], f"textbox-line-{index}-{stage}-match",
                                target_changed=False,
                            )
                            self.assertEqual((outside, different), (0, 0), report)
                    return image.copy()

            preview = check("preview", base, objects=[changed])
            # Match the canvas history requests: open the base on Undo and
            # render the original pending object payload again on Redo.
            check("undo", base)
            check("redo", base, objects=[changed], expected=preview)
            saved = edit(doc, "main", base, {
                "operation": "edit_page_objects", "page": 1, "objects": [changed],
            }, "Insert a synthetic multiline text box")["id"]
            with store.database(readonly=True) as database:
                stored = store.find_version(database, doc, saved, "extension, content")
            self.assertEqual(stored["extension"], "pdf")
            self.assertEqual(PdfReader(io.BytesIO(stored["content"])).pages[0].extract_text().splitlines()[-2:],
                             changed["text"].splitlines())
            check("reopened", saved, expected=preview)
