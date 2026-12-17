"""Verify supported PDF text edits through the desktop save route."""

from contextlib import closing
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pypdfium2 import PdfDocument

from desktop.bridge import detail, edit, edit_pdf_contents, pdf_objects, register, save_file
from pdf_objects import text_form
from pdf_text_edit import pdf_text_targets, render
import store
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.text_pixel_checkpoint import pixel_checkpoint, region


def sample(*, paragraph=False, near_page_end=False):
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
        baseline = 18 if near_page_end else 150
        target = (f"0.2 0.1 0.3 rg BT /Bold 23 Tf 40 {baseline} Td "
                  "(Keep A12 Target B34 End C56) Tj ET\n").encode("ascii")
        if paragraph:
            target += b"BT /Bold 23 Tf 40 122 Td (Keep second C56) Tj ET\n"
        contents.set_data(reference + target)
        page.replace_contents(contents)
        if near_page_end:
            following_page = writer.add_blank_page(width=440, height=270)
            following_page[NameObject("/Resources")] = page["/Resources"]
            next_contents = DecodedStreamObject()
            next_contents.set_data(b"BT /Regular 18 Tf 40 210 Td (Next page D78) Tj ET\n")
            following_page.replace_contents(next_contents)
        output = io.BytesIO()
        writer.write(output)
    return output.getvalue()


def raster(data, number=1):
    with PdfDocument(data) as pdf, closing(pdf[number - 1]) as page:
        return render(page)


def reopen_pdf(folder, doc, version):
    path = Path(folder) / "reopened.pdf"
    save_file(doc, version, str(path), "pdf", overwrite=False)
    imported = register(str(path), "Reopened synthetic PDF")
    head = detail(imported, "main")["branch"]["head_id"]
    return imported, head, path.read_bytes()


def mixed_language_sample():
    # Use top-level text rather than a GitDoc form object so the same body
    # selection path used for imported documents can address these lines.
    with PdfWriter() as writer:
        page = writer.add_blank_page(width=440, height=270)
        form = text_form("기준 English A12\n대상 English B34", 440, 270, writer)
        latin_page = PdfReader(io.BytesIO(sample())).pages[0]
        resources = form["/Resources"]
        resources["/Font"].update(latin_page["/Resources"]["/Font"])
        page[NameObject("/Resources")] = resources
        # The range-color route supports an unclipped page stream. Combine
        # the two fixtures without merge_page adding a clipping operation.
        contents = DecodedStreamObject()
        contents.set_data(form.get_data() + b"\n" + latin_page.get_contents().get_data())
        page.replace_contents(contents)
        output = io.BytesIO()
        writer.write(output)
    return output.getvalue()


class PdfColorPreservationTests(unittest.TestCase):
    def test_other_line_color_keeps_the_entire_reference(self):
        self.check_range(same_line=False)

    def test_same_line_color_keeps_text_before_selection(self):
        self.check_range(same_line=True)

    def test_rejects_stale_raster_and_saves_failure_evidence(self):
        data = mixed_language_sample()
        original = raster(data)
        *_, reference, target = pdf_text_targets(data, 1)
        start = target["text"].index("Target")
        protected = [reference["box"]]
        selected = target["char_boxes"][start:start + len("Target B34")]
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(os.environ.get("DOCVERS_QA_ARTIFACTS") or temporary)
            stage = "other-line-color-stale"
            with patch.dict(os.environ, {"DOCVERS_QA_ARTIFACTS": str(folder)}):
                unchanged, invisible, report = pixel_checkpoint(
                    "pdf", original, original.copy(), protected, selected, stage,
                )
            self.assertEqual((unchanged, invisible), (0, 0), report)
            self.assertIn("expected_target_change=True", report)
            label = f"pdf-{stage}"
            self.assertEqual((folder / f"{label}.txt").read_text(encoding="utf-8"), report)
            for kind in ("before", "after", "diff"):
                with Image.open(folder / f"{label}-{kind}.png") as image:
                    self.assertEqual(image.size, original.size)
                    self.assertEqual(image.mode, "RGB")

    def check_range(self, *, same_line):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ), document_repository():
            original = mixed_language_sample()
            path = Path(folder) / "range.pdf"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic PDF color ranges")
            base = detail(doc, "main")["branch"]["head_id"]
            korean_reference, korean_neighbor, reference, target = edit_pdf_contents(doc, base, 1)
            self.assertEqual([korean_reference["text"], korean_neighbor["text"]],
                             ["기준 English A12", "대상 English B34"])
            start = target["text"].index("Target")
            end = start + len("Target B34")
            saved = edit(doc, "main", base, {
                "operation": "recolor_text_range", "page": 1, "index": target["index"],
                "original": target["text"], "color": "#C53140", "start": start, "end": end,
            }, "Recolor the synthetic PDF range")
            with store.database(readonly=True) as database:
                version = store.find_version(database, doc, saved["id"], "content, extension")
            self.assertEqual(version["extension"], "pdf")
            before = raster(original)
            rendered = raster(version["content"])
            protected = target["char_boxes"][:start] if same_line else [reference["box"]]
            selected = target["char_boxes"][start:end]
            operation = "same-line-color" if same_line else "other-line-color"
            protected_count, target_count, report = pixel_checkpoint(
                "pdf", before, rendered, protected, selected, f"{operation}-bridge-rendered",
            )
            self.assertEqual(protected_count, 0, report)
            self.assertGreater(target_count, 0, report)

            imported, head, output = reopen_pdf(folder, doc, saved["id"])
            self.assertEqual(output, version["content"])
            reopened = PdfReader(io.BytesIO(output)).pages[0]
            original_page = PdfReader(io.BytesIO(original)).pages[0]
            self.assertEqual(reopened.extract_text(), original_page.extract_text())

            def text_shows(page):
                return [arguments[0].original_bytes
                        for arguments, operator in page.get_contents().operations
                        if operator == b"Tj"]

            shows = text_shows(original_page)
            self.assertEqual(shows[-1], target["text"].encode("ascii"))
            self.assertEqual(text_shows(reopened), [
                *shows[:-1], *(fragment.encode("ascii") for fragment in (
                    target["text"][:start], target["text"][start:end], target["text"][end:],
                )),
            ])
            reopened_targets = edit_pdf_contents(imported, head, 1)
            self.assertEqual(reopened_targets[:3], [korean_reference, korean_neighbor, reference])
            # PDFium can include an inferred boundary space in a split
            # object's text. The source operands above check exact offsets.
            self.assertEqual(
                [(item["text"].strip(), item["fill_color"]) for item in reopened_targets[3:]],
                [(target["text"][:start].strip(), target["fill_color"]),
                 (target["text"][start:end], "#C53140"),
                 (target["text"][end:].strip(), target["fill_color"])],
            )
            after = raster(output)
            protected_count, reopened_count, report = pixel_checkpoint(
                "pdf", before, after, protected, selected, f"{operation}-reopened",
            )
            self.assertEqual((protected_count, reopened_count), (0, target_count), report)
            protected_count, reopened_count, report = pixel_checkpoint(
                "pdf", rendered, after, protected, selected, f"{operation}-reopen-against-render",
                target_changed=False,
            )
            self.assertEqual((protected_count, reopened_count), (0, 0), report)
            # Locate each protected Korean line independently in the original
            # frame so whitespace between separate lines cannot hide overlap.
            for index, neighbor in enumerate((korean_reference, korean_neighbor), 1):
                protected_count, neighbor_target_count, report = pixel_checkpoint(
                    "pdf", before, after, [neighbor["box"]], selected,
                    f"{operation}-korean-neighbor-{index}-reopened",
                )
                self.assertEqual((protected_count, neighbor_target_count), (0, target_count), report)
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
                    "pdf", before, changed, protected, selected, f"{operation}-injected-render",
                )
                self.assertGreater(protected_count, 0, report)
                self.assertEqual(injected_target_count, target_count, report)
                self.assertEqual(ImageChops.difference(after, changed).crop(
                    region(selected, before.size)).getbbox(), None, report)


class PdfTextReplacementPreservationTests(unittest.TestCase):
    def test_line_near_page_end_accepts_a_replacement_without_reflowing_to_next_page(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ), document_repository():
            original = sample(near_page_end=True)
            path = Path(folder) / "page-end.pdf"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic PDF page boundary")
            base = detail(doc, "main")["branch"]["head_id"]
            reference, target = edit_pdf_contents(doc, base, 1)
            next_line, = edit_pdf_contents(doc, base, 2)
            fields = {"operation": "replace_text_object", "page": 1, "index": target["index"],
                      "original": target["text"]}
            replacement = target["text"].replace("Target B34", "New B34")
            before_edit = detail(doc, "main")
            with self.assertRaisesRegex(ValueError, "한 줄로"):
                edit(doc, "main", base, fields | {"replacement": replacement + "\nExtra C56"},
                     "Reject a second line at the PDF page boundary")
            self.assertEqual(detail(doc, "main"), before_edit)

            saved = edit(doc, "main", base, fields | {"replacement": replacement},
                         "Replace the existing line at the PDF page boundary")["id"]
            imported, head, output = reopen_pdf(folder, doc, saved)
            self.assertEqual(len(PdfReader(io.BytesIO(output)).pages), 2)
            self.assertEqual([line["text"] for line in edit_pdf_contents(imported, head, 1)],
                             [reference["text"], replacement])
            self.assertEqual(edit_pdf_contents(imported, head, 2), [next_line])
            protected, changed, report = pixel_checkpoint(
                "pdf", raster(original), raster(output), [reference["box"]], [target["box"]],
                "page-end-replacement-reopened",
            )
            self.assertEqual(protected, 0, report)
            self.assertGreater(changed, 0, report)
            # Protect the entire following page, including its unoccupied space.
            same_page, same_line, report = pixel_checkpoint(
                "pdf", raster(original, 2), raster(output, 2), [[0, 0, 1, 1]], [next_line["box"]],
                "page-end-replacement-next-page-reopened", target_changed=False,
            )
            self.assertEqual((same_page, same_line), (0, 0), report)

    def test_replaces_embedded_korean_body_text_and_keeps_mixed_style_neighbors(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ), document_repository():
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
            imported, head, output = reopen_pdf(folder, doc, saved)
            self.assertEqual(output, version["content"])
            reopened = edit_pdf_contents(imported, head, 1)
            self.assertEqual([item["text"] for item in reopened], [
                replacement if item is target else item["text"] for item in targets
            ])
            before, after = raster(original), raster(output)
            for neighbor in targets:
                if neighbor is target:
                    continue
                protected_count, target_count, report = pixel_checkpoint(
                    "pdf", before, after, [neighbor["box"]], [target["box"]],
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
        ), document_repository():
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
            imported, head, output = reopen_pdf(folder, doc, saved["id"])
            self.assertEqual(output, version["content"])
            reopened = edit_pdf_contents(imported, head, 1)
            self.assertEqual([item["text"] for item in reopened],
                             [reference["text"], target["text"].replace("Target B34", "New B34"),
                              *(item["text"] for item in neighbors)])
            before, after = raster(original), raster(output)
            for index, protected in enumerate([reference, *neighbors]):
                protected_count, target_count, report = pixel_checkpoint(
                    "pdf", before, after, [protected["box"]], [target["box"]],
                    f"{operation}-neighbor-{index}-reopened",
                )
                self.assertEqual(protected_count, 0, report)
                self.assertGreater(target_count, 0, report)


class PdfTextBoxPreservationTests(unittest.TestCase):
    def test_multiline_insertion_keeps_existing_body_in_preview_and_after_reopen(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            store, "DATABASE", Path(folder) / "synthetic.sqlite3"
        ), document_repository():
            path = Path(folder) / "textbox.pdf"
            path.write_bytes(sample())
            doc = register(str(path), "Synthetic PDF text box")
            base = detail(doc, "main")["branch"]["head_id"]
            original = pdf_objects(doc, base, 1)
            self.assertEqual(original["objects"], [])
            with Image.open(original["image"]) as image:
                before = image.copy()
            protected = [line["box"] for line in edit_pdf_contents(doc, base, 1)]
            self.assertEqual(len(protected), 2)
            # The blank box is in the lower half of a 440 × 270 point page.
            box = [0.1, 0.62, 0.9, 0.91]
            changed = {"kind": "text", "box": box, "text": "기준 A12\n대상 B34"}
            rows = (
                [box[0], box[1], box[2], box[1] + 17 / 270],
                [box[0], box[1] + 19 / 270, box[2], box[3]],
            )

            def check(stage, document, version, *, objects=None, expected=None):
                result = pdf_objects(document, version, 1, objects)
                active = stage != "undo"
                if active:
                    actual, = result["objects"]
                    self.assertEqual({key: actual[key] for key in changed}, changed)
                else:
                    self.assertEqual(result["objects"], [])
                with Image.open(result["image"]) as image:
                    for index, row in enumerate(rows, 1):
                        for line, body in enumerate(protected, 1):
                            label = f"textbox-line-{index}-body-{line}-{stage}"
                            outside, visible, report = pixel_checkpoint(
                                "pdf", before, image, [body], [row], label, target_changed=active,
                            )
                            self.assertEqual((outside, visible > 0), (0, active), report)
                            if expected is not None:
                                outside, different, report = pixel_checkpoint(
                                    "pdf", expected, image, [body], [row], f"{label}-match",
                                    target_changed=False,
                                )
                                self.assertEqual((outside, different), (0, 0), report)
                    return image.copy()

            preview = check("preview", doc, base, objects=[changed])
            # Match the canvas history requests: open the base on Undo and
            # render the original pending object payload again on Redo.
            check("undo", doc, base)
            check("redo", doc, base, objects=[changed], expected=preview)
            saved = edit(doc, "main", base, {
                "operation": "edit_page_objects", "page": 1, "objects": [changed],
            }, "Insert a synthetic multiline text box")["id"]
            with store.database(readonly=True) as database:
                stored = store.find_version(database, doc, saved, "extension, content")
            self.assertEqual(stored["extension"], "pdf")
            imported, head, output = reopen_pdf(folder, doc, saved)
            self.assertEqual(output, stored["content"])
            self.assertEqual(PdfReader(io.BytesIO(output)).pages[0].extract_text().splitlines()[-2:],
                             changed["text"].splitlines())
            check("reopened", imported, head, expected=preview)
