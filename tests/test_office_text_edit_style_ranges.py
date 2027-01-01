"""Check serialized Word and slide runs with the production formatters."""

from contextlib import ExitStack, closing
import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Inches, Pt

from blank_documents import blank_bytes
from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.paged_editor import PagedEditor, attach_word_marks
from desktop.presentation import Deck, find_shape, frame_at, save
from editing import WORD, office_blocks, open_package, parse_part, rewrite_package
from page_text import embedded_text
from preview import preview_path
import store
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.office_converter import office_converter_double, preview_cache
from qa.engine_contracts.text_pixel_checkpoint import centered_line_offset, pixel_checkpoint


def reopen_canvas_file(canvas, source, doc, version):
    path = source.with_stem("reopened")
    extension = source.suffix[1:]
    save_file(doc, version, str(path), extension, overwrite=False)
    reopened = register(str(path), "Reopened synthetic Office file")
    head = detail(reopened, "main")["branch"]["head_id"]
    return canvas.open(reopened, "main", head, 1)


def word_frame(data, number, result):
    pdf = preview_path("docx", hashlib.sha256(data).hexdigest(), lambda: data)
    with Image.open(result["image"]) as image:
        return image.convert("RGB"), embedded_text(pdf, number, styled=True, tight=True)


def check_range_pixels(test, format_name, frames, unit, operation, same_line):
    def glyphs(lines, text):
        for line in lines:
            visible = [glyph for glyph in line if not glyph[0].isspace()]
            content = "".join(glyph[0] for glyph in visible)
            start = content.find(text)
            if start >= 0:
                yield from visible[start:start + len(text)]

    before, baseline = frames[0]
    prefix = "기준A12대상" if same_line else "기준A12"
    protection = list(glyphs(baseline, prefix))
    selected = list(glyphs(baseline, "B34"))
    test.assertEqual(len(protection), len(prefix), "fixture lost its reference text")
    test.assertEqual(len(selected), 3, "fixture lost its target text")
    protected_roi = [glyph[1] for glyph in protection]
    target_roi = [glyph[1] for glyph in selected]
    name = f"{unit}-{'same-line' if same_line else 'other-line'}-{operation}"
    for stage, (image, lines) in zip(("rendered", "undo", "redo", "reopened"), frames[1:], strict=True):
        with test.subTest(checkpoint=stage):
            target = list(glyphs(lines, "B34"))
            changed = stage != "undo"
            errors = []
            rendered_protection = list(glyphs(lines, prefix))
            if rendered_protection != protection:
                errors.append(f"protected glyphs changed from {protection!r} to {rendered_protection!r}")
            if len(target) != len(selected):
                errors.append("selected text is missing from the rendered line")
            for old, new in zip(selected, target):
                font, size, color = new[2]
                old_font, old_size, old_color = old[2]
                if operation == "size" and changed:
                    if abs(size - 27) > 0.5 or abs(size - old_size) < 1 or (font, color) != (old_font, old_color):
                        errors.append(f"selected glyph {new[0]!r} has rendered style {new[2]!r}")
                elif operation == "color" and changed:
                    if color != (197, 49, 64) or color == old_color or (font, size) != (old_font, old_size):
                        errors.append(f"selected glyph {new[0]!r} has rendered style {new[2]!r}")
                    if (new[1], new[3]) != (old[1], old[3]):
                        errors.append(f"selected glyph {new[0]!r} moved after recoloring")
                elif new != old:
                    errors.append(f"Undo left glyph {new[0]!r} with rendered geometry or style {new[1:]!r}")
            protected_count, target_count, report = pixel_checkpoint(
                format_name, before, image, protected_roi, target_roi, f"{name}-{stage}",
                target_changed=changed, geometry_error=" | ".join(errors),
            )
            test.assertEqual(errors, [], report)
            test.assertEqual(protected_count, 0, report)
            test.assertEqual(target_count > 0, changed, report)
            if stage in ("redo", "reopened"):
                edit_frame, edit_lines = frames[1]
                edited_target = list(glyphs(edit_lines, "B34"))
                edited_roi = [glyph[1] for glyph in edited_target]
                history_error = None if target == edited_target else "rendered target differs from the original edit"
                protected_count, target_count, report = pixel_checkpoint(
                    format_name, edit_frame, image, protected_roi, edited_roi or target_roi,
                    f"{name}-{stage}-history", target_changed=False, geometry_error=history_error,
                )
                test.assertIsNone(history_error, report)
                test.assertEqual((protected_count, target_count), (0, 0), report)


class CenteredLineTranslationTests(unittest.TestCase):
    def test_whole_line_translation_passes_and_single_glyph_translation_fails(self):
        size = (100, 100)
        style = ("Fixture font", 14, (10, 20, 30))
        original = [("A", (0.20, 0.20, 0.26, 0.27), style, (0.20, 0.27)),
                    ("B", (0.30, 0.20, 0.36, 0.27), style, (0.30, 0.27))]
        moved = [("A", (0.22, 0.20, 0.28, 0.27), style, (0.22, 0.27)),
                 ("B", (0.32, 0.20, 0.38, 0.27), style, (0.32, 0.27))]
        injected = [moved[0], ("B", (0.33, 0.20, 0.39, 0.27), style, (0.33, 0.27))]
        protected = [glyph[1] for glyph in original]
        target = [(0.2, 0.4, 0.4, 0.5)]
        before = Image.new("RGB", size, "white")
        before.paste(style[2], (20, 20, 26, 27))
        before.paste(style[2], (30, 20, 36, 27))
        after = Image.new("RGB", size, "white")
        after.paste(style[2], (22, 20, 28, 27))
        after.paste(style[2], (32, 20, 38, 27))
        after.paste(style[2], (22, 40, 28, 47))

        offset = centered_line_offset(original, moved, size)
        self.assertEqual(offset, (2, 0))
        protected_count, target_count, report = pixel_checkpoint(
            "pptx", before, after, protected, target, "centered-control-typed", protected_offset=offset,
        )
        self.assertEqual((protected_count, target_count), (0, 42), report)
        with self.assertRaisesRegex(ValueError, "changed relative glyph geometry"):
            centered_line_offset(original, injected, size)

        after.paste("white", (32, 20, 38, 27))
        after.paste(style[2], (33, 20, 39, 27))
        with TemporaryDirectory() as temporary:
            folder = Path(os.environ.get("DOCVERS_QA_ARTIFACTS") or temporary)
            with patch.dict(os.environ, {"DOCVERS_QA_ARTIFACTS": str(folder)}):
                protected_count, target_count, report = pixel_checkpoint(
                    "pptx", before, after, protected, target, "centered-control-injected",
                    protected_offset=offset,
                )
            self.assertGreater(protected_count, 0, report)
            self.assertEqual(target_count, 42, report)
            for name in ("before", "after", "diff"):
                self.assertTrue((folder / f"pptx-centered-control-injected-{name}.png").is_file())


class WordRangePreservationTests(unittest.TestCase):
    def test_toggle_selection_and_pending_input_preserve_adjacent_word_marks(self):
        original = blank_bytes("docx")
        part = "word/document.xml"
        w = f"{{{WORD}}}"
        text = "가A나B다"
        with open_package(original) as archive:
            root = parse_part(archive, part)
            paragraph = root.find(f"{w}body/{w}p")
            paragraph[:] = []
            for value, active in [("가", ("i",)), ("A나", ("b", "i", "u", "strike")), ("B다", ())]:
                run = etree.SubElement(paragraph, w + "r")
                props = etree.SubElement(run, w + "rPr")
                for mark in active:
                    etree.SubElement(props, w + mark, {w + "val": "single"} if mark == "u" else {})
                etree.SubElement(run, w + "t").text = value
            original = rewrite_package(archive, {part: root})

        def marks(data, value):
            item = {"id": 1, "text": value}
            attach_word_marks(data, "docx", [[item]])
            return item["text_marks"]

        initial = marks(original, text)
        self.assertEqual(initial, [(0, 2), (1, 15), (3, 0)])
        with closing(PagedEditor("docx", original)) as editor:
            editor.page_objects = [{"id": 1, "text": text, "text_marks": initial}]
            for bit, operation in enumerate(("bold", "italic", "underline", "strike")):
                off = editor.apply(original, operation, None, {"id": 1}, False, [1, 2])
                self.assertEqual(marks(off, text), [(0, 2), (1, 15 ^ (1 << bit)), (2, 15), (3, 0)])
                on = editor.apply(original, operation, None, {"id": 1}, True, [2, 4])
                self.assertEqual(marks(on, text), [(0, 2), (1, 15), (3, 1 << bit), (4, 0)])

            draft = {"target": {"id": 1}, "text": "가AA나B다", "word_replacement": [2, 2],
                     "marks": [[2, 3, 9, 0]]}
            typed = editor.apply(original, None, draft, {"id": 1}, None)
            self.assertEqual(marks(typed, draft["text"]), [(0, 2), (1, 15), (2, 6), (3, 15), (4, 0)])

    def test_line_end_enter_through_canvas_history_and_same_format_save(self):
        for unit in ("body", "table-cell"):
            with self.subTest(unit=unit):
                self.check_line_end_enter(unit)

    @unittest.skipUnless(os.environ.get("DOCVERS_QA_RENDER_WORD") == "1",
                         "requires the scoped Office converter and fixture fonts")
    def test_line_end_enter_rendered_and_reopened(self):
        for unit in ("body", "table-cell"):
            with self.subTest(unit=unit):
                self.check_line_end_enter(unit, render_pixels=True)

    def check_line_end_enter(self, unit, *, render_pixels=False):
        part = "word/document.xml"
        tag = f"{{{WORD}}}"
        preserve_space = {"{http://www.w3.org/XML/1998/namespace}space": "preserve"}
        reference = "기준 A12"
        target = "대상 B34"
        added = "다음 C56"
        with open_package(blank_bytes("docx")) as package:
            source = parse_part(package, part)
            body = source.find(tag + "body")
            paragraph = body.find(tag + "p")
            identity = 1
            if unit == "table-cell":
                table = etree.Element(tag + "tbl")
                paragraph.addprevious(table)
                etree.SubElement(table, tag + "tblPr")
                grid = etree.SubElement(table, tag + "tblGrid")
                for _ in range(2):
                    etree.SubElement(grid, tag + "gridCol", {tag + "w": "4200"})
                row = etree.SubElement(table, tag + "tr")
                neighbor = etree.SubElement(etree.SubElement(row, tag + "tc"), tag + "p")
                neighbor_run = etree.SubElement(neighbor, tag + "r")
                neighbor_style = etree.SubElement(neighbor_run, tag + "rPr")
                etree.SubElement(neighbor_style, tag + "i")
                etree.SubElement(neighbor_run, tag + "t").text = "인접 English D78"
                etree.SubElement(row, tag + "tc").append(paragraph)
                identity = 2
            for value, family, size, color in (
                (reference, "Arial", "28", "225CA0"),
                (target, "Courier New", "38", "452A61"),
            ):
                run = etree.SubElement(paragraph, tag + "r")
                properties = etree.SubElement(run, tag + "rPr")
                etree.SubElement(properties, tag + "rFonts", {tag + "ascii": family})
                etree.SubElement(properties, tag + "sz", {tag + "val": size})
                etree.SubElement(properties, tag + "color", {tag + "val": color})
                etree.SubElement(run, tag + "t", preserve_space).text = value
            initial = rewrite_package(package, {part: source})
            etree.SubElement(run, tag + "br")
            new_text = etree.SubElement(run, tag + "t", preserve_space)
            entered = etree.tostring(source, method="c14n")
            new_text.text = added
            typed = etree.tostring(source, method="c14n")

        def canonical_document(data):
            with open_package(data) as package:
                return etree.tostring(parse_part(package, part), method="c14n")

        # Use the real bridge/history/save and inspect the submitted OOXML at the
        # renderer boundary. The independent layout and pixel checks are separate.
        at_render = []
        frames = []
        render = PagedEditor.render

        def capture(editor, data, number, **options):
            self.assertEqual(number, 1)
            at_render.append(canonical_document(data))
            if not render_pixels:
                return {"page": number}
            result = render(editor, data, number, **options)
            frames.append(word_frame(data, number, result))
            return result

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.object(PagedEditor, "render", autospec=True, side_effect=capture), closing(CanvasSession()) as canvas, document_repository():
            store.set_desktop_review(False)
            path = Path(directory) / "line-end.docx"
            path.write_bytes(initial)
            doc = register(str(path), "Synthetic Word line end")
            base = detail(doc, "main")["branch"]["head_id"]
            canvas.open(doc, "main", base, 1)
            entered_text = f"{reference}{target}\n"
            canvas.page(number=1, text_edit={"target": {"id": identity}, "text": entered_text})
            self.assertEqual(at_render[-1], entered)
            canvas.page(number=1, operation="undo")
            # Typing while the cursor remains in the draft sends one checkpoint,
            # with the Enter-only draft included in the editor's local history.
            canvas.page(number=1, text_edit={
                "target": {"id": identity}, "text": entered_text + added, "undo": [entered_text],
            })
            for operation in ("undo", "undo", "redo", "redo"):
                canvas.page(number=1, operation=operation)
            original = canonical_document(initial)
            self.assertEqual(at_render, [original, entered, original, typed, entered, original, entered, typed])

            saved = canvas.save("Preserve the original Word runs after Enter", 1)
            reopen_canvas_file(canvas, path, doc, saved["id"])
            self.assertEqual(canvas.extension, "docx")
            self.assertEqual(at_render[-1], typed)
            self.assertEqual(path.read_bytes(), initial)
        if render_pixels:
            self.check_line_end_pixels(frames, unit, reference + target, added)

    def check_line_end_pixels(self, frames, unit, original, added):
        def line_for(lines, label):
            label = "".join(label.split())
            # PDFium can group adjacent table cells into one text line. Use
            # the fixture text and glyph origins to identify the actual line.
            visible = [glyph for line in lines for glyph in line if not glyph[0].isspace()]
            content = "".join(glyph[0] for glyph in visible)
            matches = []
            for start in range(len(visible) - len(label) + 1):
                if not content.startswith(label, start):
                    continue
                glyphs = visible[start:start + len(label)]
                origins = [glyph[3] for glyph in glyphs]
                if None in origins:
                    continue
                if all(a[1] == b[1] and a[0] < b[0] for a, b in zip(origins, origins[1:])):
                    matches.append(glyphs)
            return matches[0] if len(matches) == 1 else []

        before, baseline = frames[0]
        original_line = line_for(baseline, original)
        self.assertTrue(original_line, "fixture lost its protected line")
        protected = [glyph[1] for glyph in original_line]
        typed_image, typed_lines = frames[3]
        added_line = line_for(typed_lines, added)
        # Use space below the reference if the renderer omitted the new line.
        left, top, right, bottom = protected[-1]
        target = [glyph[1] for glyph in added_line] or [(left, bottom, right, bottom + bottom - top)]
        stages = ("enter", "undo-enter", "typed", "undo-typing", "undo-both",
                  "redo-enter", "redo-typing", "reopened")
        for stage, (image, lines) in zip(stages, frames[1:], strict=True):
            with self.subTest(stage=stage):
                changed = stage in ("typed", "redo-typing", "reopened")
                new_line = line_for(lines, added)
                error = None
                if changed and (not new_line or new_line[0][1][1] <= original_line[0][1][1]):
                    error = "typed text must appear below the original line"
                elif not changed and new_line:
                    error = "untyped text is visible"
                elif line_for(lines, original) != original_line:
                    error = "protected line glyph geometry or style changed"
                protected_count, target_count, report = pixel_checkpoint(
                    "docx", before, image, protected, target, f"{unit}-line-end-{stage}",
                    target_changed=changed, geometry_error=error,
                )
                self.assertIsNone(error, report)
                self.assertEqual(protected_count, 0, report)
                self.assertEqual(target_count > 0, changed, report)
                if stage in ("redo-typing", "reopened"):
                    protected_count, target_count, report = pixel_checkpoint(
                        "docx", typed_image, image, protected, target,
                        f"{unit}-line-end-{stage}-history", target_changed=False,
                    )
                    self.assertEqual((protected_count, target_count), (0, 0), report)

    def test_size_on_later_part_of_same_line(self):
        self.check_range(same_line=True)

    def test_size_on_other_line(self):
        self.check_range(same_line=False)

    def test_size_ranges_in_table_cell(self):
        for same_line in (False, True):
            with self.subTest(same_line=same_line):
                self.check_range(same_line=same_line, in_table=True)

    @unittest.skipUnless(os.environ.get("DOCVERS_QA_RENDER_WORD") == "1",
                         "requires the scoped Office converter and fixture fonts")
    def test_size_ranges_rendered_and_reopened(self):
        for in_table in (False, True):
            for same_line in (False, True):
                with self.subTest(unit="table-cell" if in_table else "body", same_line=same_line):
                    self.check_range(same_line=same_line, in_table=in_table, render_pixels=True)

    def check_range(self, *, same_line, in_table=False, render_pixels=False):
        part = "word/document.xml"
        tag = f"{{{WORD}}}"
        with open_package(blank_bytes("docx")) as package:
            document = parse_part(package, part)
            body = document.find(tag + "body")
            reference = body.find(tag + "p")
            if in_table:
                table = etree.Element(tag + "tbl")
                reference.addprevious(table)
                etree.SubElement(table, tag + "tblPr")
                grid = etree.SubElement(table, tag + "tblGrid")
                etree.SubElement(grid, tag + "gridCol", {tag + "w": "8400"})
                row = etree.SubElement(table, tag + "tr")
                cell = etree.SubElement(row, tag + "tc")
                etree.SubElement(etree.SubElement(cell, tag + "tcPr"), tag + "tcW",
                                 {tag + "w": "8400", tag + "type": "dxa"})
                cell.append(reference)
            if same_line:
                target = reference
            else:
                target = etree.Element(tag + "p")
                reference.addnext(target)
            # Reserve the line's vertical metrics with an unchanged run in
            # the selected text's face. Otherwise Writer can move the entire
            # baseline simply because the edit creates the largest run.
            reference_runs = [(reference, "기준 A12   ", "Arial", "28", "225CA0")]
            if same_line and render_pixels:
                reference_runs = [
                    (reference, "기준 ", "Arial", "28", "225CA0"),
                    (reference, "A12   ", "Courier New", "72", "225CA0"),
                ]
            for paragraph, value, family, size, color in (
                *reference_runs,
                (target, "대상 B34 / C56", "Courier New", "38", "452A61"),
            ):
                run = etree.SubElement(paragraph, tag + "r")
                props = etree.SubElement(run, tag + "rPr")
                etree.SubElement(props, tag + "rFonts", {tag + "ascii": family})
                etree.SubElement(props, tag + "sz", {tag + "val": size})
                etree.SubElement(props, tag + "color", {tag + "val": color})
                text = etree.SubElement(run, tag + "t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
                text.text = value
            original = rewrite_package(package, {part: document})

        def blocks(data):
            result = {}
            with open_package(data) as package:
                for identity, *_, runs in office_blocks(package, "docx"):
                    characters = []
                    for node in runs:
                        props = node.getparent().find(tag + "rPr")
                        styles = (props.find(tag + "rFonts").get(tag + "ascii"),
                                  props.find(tag + "sz").get(tag + "val"),
                                  props.find(tag + "color").get(tag + "val"))
                        characters.extend((character, *styles) for character in node.text)
                    result[identity] = characters
            return result

        before = blocks(original)
        expected = {key: styles.copy() for key, styles in before.items()}
        identity = 1 if same_line else 2
        text = "".join(character for character, *_ in before[identity])
        start = text.index("B34")
        end = start + len("B34")
        for offset in range(start, end):
            character, family, _, color = expected[identity][offset]
            expected[identity][offset] = (character, family, "54", color)

        rendered = []
        frames = []
        render = PagedEditor.render

        def capture(editor, data, number, **options):
            self.assertEqual(number, 1)
            rendered.append(blocks(data))
            if not render_pixels:
                return {"page": number}
            result = render(editor, data, number, **options)
            frames.append(word_frame(data, number, result))
            return result

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.object(PagedEditor, "render", autospec=True, side_effect=capture), closing(CanvasSession()) as canvas, document_repository():
            store.set_desktop_review(False)
            path = Path(directory) / "mixed-runs.docx"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic Word range")
            base = detail(doc, "main")["branch"]["head_id"]
            canvas.open(doc, "main", base, 1)
            canvas.page(number=1, text_edit={
                "target": {"id": identity}, "text": text, "sizes": [[start, end, 27]],
            })
            canvas.page(number=1, operation="undo")
            canvas.page(number=1, operation="redo")
            saved = canvas.save("Preserve Word runs outside the selected size range", 1)
            reopen_canvas_file(canvas, path, doc, saved["id"])
            self.assertEqual(canvas.extension, "docx")
            self.assertEqual(path.read_bytes(), original)
        self.assertEqual(rendered, [before, expected, before, expected, expected])
        if render_pixels:
            check_range_pixels(self, "docx", frames, "table-cell" if in_table else "body", "size", same_line)


class SlideRangePreservationTests(unittest.TestCase):
    def edit_and_reopen(self, original, *operations, frames=None):
        """Check bridge history and optionally capture each real renderer result."""
        rendered = []
        render = Deck.render

        def capture(deck, presentation, index, data=None):
            self.assertEqual(index, 0)
            rendered.append(etree.tostring(presentation.slides[index]._element, method="c14n"))
            if frames is not None:
                result = render(deck, presentation, index, data)
                pdf, page = deck.source_page(presentation, index, data)
                with Image.open(result["image"]) as image:
                    frames.append((image.convert("RGB"), embedded_text(pdf, page, styled=True, tight=True)))
                return result
            return {"page": index + 1}

        with (
            TemporaryDirectory() as directory,
            patch.object(store, "DATABASE", Path(directory) / "synthetic.sqlite3"),
            patch.object(Deck, "render", autospec=True, side_effect=capture),
            ExitStack() as doubles,
            closing(CanvasSession()) as canvas,
            document_repository(),
        ):
            if frames is None:
                # Opening a deck converts its base preview even though this check does not draw it.
                doubles.enter_context(patch.object(Deck, "prime_preview", autospec=True))
                doubles.enter_context(preview_cache(Path(directory) / "previews"))
                converter = doubles.enter_context(office_converter_double())
            store.set_desktop_review(False)
            path = Path(directory) / "mixed-runs.pptx"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic slide edit")
            base = detail(doc, "main")["branch"]["head_id"]
            canvas.open(doc, "main", base, 1)
            for operation in operations:
                canvas.page(number=1, **operation)
            through_edits = rendered[:]
            for step in ("undo", "redo"):
                for _ in operations:
                    canvas.page(number=1, operation=step)
            saved = canvas.save("Synthetic slide preservation", 1)
            reopen_canvas_file(canvas, path, doc, saved["id"])
            self.assertEqual(canvas.extension, "pptx")
            self.assertEqual(path.read_bytes(), original)
            saved_data = canvas.active().data

        if frames is None:
            self.assertEqual(converter.unsupported, [])
            # One base preview for the original deck and one for the reopened copy.
            self.assertEqual([(call.source, call.target) for call in converter.calls], [("pptx", "pdf")] * 2)
        for before, after in zip(through_edits, through_edits[1:]):
            self.assertNotEqual(after, before)
        self.assertEqual(rendered[len(through_edits):], [
            *reversed(through_edits[:-1]), *through_edits[1:], through_edits[-1],
        ])
        return Presentation(io.BytesIO(saved_data))

    def test_centered_line_end_enter_preserves_alignment_and_original_runs(self):
        for unit in ("frame", "grouped-frame", "table-cell"):
            with self.subTest(unit=unit):
                self.check_centered_enter(unit)

    def centered_enter_fixture(self, unit):
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        bounds = (Inches(1), Inches(1), Inches(8), Inches(3))
        if unit == "table-cell":
            shape = slide.shapes.add_table(2, 1, *bounds)
            address = {"id": shape.shape_id, "cell": [1, 0]}
            shape.table.cell(0, 0).text = "이웃 K89"
        else:
            shapes = slide.shapes
            if unit == "grouped-frame":
                shapes = shapes.add_group_shape().shapes
            shape = shapes.add_textbox(*bounds)
            address = {"id": shape.shape_id}
        paragraph = frame_at(shape, address).paragraphs[0]
        paragraph.alignment = PP_ALIGN.CENTER
        for value, family, size, color in (
            ("기준 A12 ", "Arial", 14, "225CA0"),
            ("대상 B34", "Courier New", 19, "452A61"),
        ):
            run = paragraph.add_run()
            run.text = value
            run.font.name = family
            run.font.size = Pt(size)
            run.font.color.rgb = RGBColor.from_string(color)
        return save(presentation), address

    def check_centered_enter(self, unit):
        initial, address = self.centered_enter_fixture(unit)

        def reopen(data):
            shapes = Presentation(io.BytesIO(data)).slides[0].shapes
            return find_shape(shapes, address["id"])

        def geometry(shape):
            return (shape.left, shape.top, shape.width, shape.height)

        def runs(paragraph):
            return [(run.text, etree.tostring(run._r.rPr)) for run in paragraph.runs]

        original = reopen(initial)
        original_frame = frame_at(original, address)
        original_runs = runs(original_frame.paragraphs[0])
        original_text = original_frame.text
        entered = {"text_edit": {"target": address, "text": original_text + "\n"}}
        typed = {"text_edit": {"target": address, "text": original_text + "\n다음 C56"}}
        for operations, expected in (((entered,), ""), ((entered, typed), "다음 C56")):
            with self.subTest(new_line=expected):
                reopened = self.edit_and_reopen(initial, *operations)
                after = find_shape(reopened.slides[0].shapes, address["id"])
                first, second = frame_at(after, address).paragraphs
                self.assertEqual(geometry(after), geometry(original))
                self.assertEqual(first.alignment, PP_ALIGN.CENTER)
                self.assertEqual(second.alignment, PP_ALIGN.CENTER)
                self.assertEqual(runs(first), original_runs)
                self.assertEqual(second.text, expected)
                if unit == "table-cell":
                    self.assertEqual(after.table.cell(0, 0).text, "이웃 K89")

    @unittest.skipUnless(os.environ.get("DOCVERS_QA_RENDER_PPTX") == "1",
                         "requires the scoped Office converter and fixture fonts")
    def test_centered_line_end_enter_rendered_and_reopened(self):
        for unit in ("frame", "grouped-frame", "table-cell"):
            with self.subTest(unit=unit):
                self.check_centered_render(unit)

    def check_centered_render(self, unit):
        initial, address = self.centered_enter_fixture(unit)
        original = Presentation(io.BytesIO(initial))
        reference = frame_at(find_shape(original.slides[0].shapes, address["id"]), address).text
        added = "다음 C56"

        def capture(canvas, result, expected):
            deck = canvas.active()
            source = Presentation(io.BytesIO(deck.data))
            frame = frame_at(find_shape(source.slides[0].shapes, address["id"]), address)
            errors = []
            if frame.text != expected:
                errors.append(f"source text {frame.text!r}, expected {expected!r}")
            if any(p.alignment != PP_ALIGN.CENTER for p in frame.paragraphs):
                errors.append("source paragraph lost horizontal centering")
            pdf, number = deck.source_page(source, 0, deck.data)
            lines = embedded_text(pdf, number, styled=True, tight=True)
            visible = [[glyph for glyph in line if not glyph[0].isspace()] for line in lines]

            def glyphs_for(value):
                letters = "".join(value.split())
                matches = [line for line in visible if "".join(glyph[0] for glyph in line) == letters]
                if len(matches) == 1:
                    return matches[0]
                errors.append(f"expected a unique rendered line for {value!r}, found {len(matches)}")
                return []

            with Image.open(result["image"]) as image:
                raster = image.convert("RGB")
            protected_line = glyphs_for(reference)
            added_line = glyphs_for(added) if expected.endswith(added) else []
            return raster, protected_line, added_line, errors

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), closing(CanvasSession()) as canvas, document_repository():
            store.set_desktop_review(False)
            path = Path(directory) / "centered.pptx"
            path.write_bytes(initial)
            doc = register(str(path), "Synthetic centered Enter")
            base = detail(doc, "main")["branch"]["head_id"]
            entered_text = reference + "\n"
            typed_text = entered_text + added
            before = capture(canvas, canvas.open(doc, "main", base, 1), reference)
            self.assertEqual(before[3], [], f"{unit}: invalid reference fixture")
            states = {}
            for stage, value in (("enter", entered_text), ("typed", typed_text)):
                result = canvas.page(number=1, text_edit={"target": address, "text": value})
                states[stage] = capture(canvas, result, value)
            for control, stage, value in (
                ("undo", "undo-typing", entered_text), ("undo", "undo-enter", reference),
                ("redo", "redo-enter", entered_text), ("redo", "redo-typing", typed_text),
            ):
                states[stage] = capture(canvas, canvas.page(number=1, operation=control), value)
            saved = canvas.save("Preserve centered line through Enter", 1)
            reopened = reopen_canvas_file(canvas, path, doc, saved["id"])
            states["reopened"] = capture(canvas, reopened, typed_text)

        protected = [glyph[1] for glyph in before[1]]
        target = [glyph[1] for glyph in states["typed"][2]]
        if not target:
            # Keep failure images when the renderer omits the new line.
            target = [(0, max(box[3] for box in protected), 1, 1)]
        for stage, (image, line, _, errors) in states.items():
            with self.subTest(stage=stage):
                offset = (0, 0)
                try:
                    offset = centered_line_offset(before[1], line, image.size)
                except ValueError as failure:
                    errors.append(str(failure))
                changed_expected = stage in ("typed", "redo-typing", "reopened")
                unchanged, changed, report = pixel_checkpoint(
                    "pptx", before[0], image, protected, target, f"{unit}-centered-enter-{stage}",
                    target_changed=changed_expected, protected_offset=offset,
                    geometry_error=" | ".join(errors),
                )
                self.assertEqual(errors, [], report)
                self.assertEqual(unchanged, 0, report)
                self.assertEqual(changed > 0, changed_expected, report)

        for stage, expected in (("undo-typing", "enter"), ("undo-enter", None),
                                ("redo-enter", "enter"), ("redo-typing", "typed"),
                                ("reopened", "typed")):
            reference_state = before if expected is None else states[expected]
            result = states[stage][0]
            unchanged, changed, report = pixel_checkpoint(
                "pptx", reference_state[0], result, [glyph[1] for glyph in reference_state[1]] or protected,
                target, f"{unit}-centered-enter-{stage}-history", target_changed=False,
            )
            self.assertEqual((unchanged, changed), (0, 0), report)

    def test_size_on_later_part_of_same_line(self):
        self.check_range("size", same_line=True)

    def test_color_on_later_part_of_same_line(self):
        self.check_range("color", same_line=True)

    def test_size_on_other_line(self):
        self.check_range("size", same_line=False)

    def test_color_on_other_line(self):
        self.check_range("color", same_line=False)

    def test_grouped_frame_and_table_cell_ranges(self):
        for unit in ("grouped-frame", "table-cell"):
            for operation in ("size", "color"):
                for same_line in (False, True):
                    with self.subTest(unit=unit, operation=operation, same_line=same_line):
                        self.check_range(operation, same_line=same_line, unit=unit)

    @unittest.skipUnless(os.environ.get("DOCVERS_QA_RENDER_PPTX") == "1",
                         "requires the scoped Office converter and fixture fonts")
    def test_style_ranges_rendered_and_reopened(self):
        for unit in ("frame", "grouped-frame", "table-cell"):
            for operation in ("size", "color"):
                for same_line in (False, True):
                    with self.subTest(unit=unit, operation=operation, same_line=same_line):
                        self.check_range(operation, same_line=same_line, unit=unit, render_pixels=True)

    def check_range(self, operation, *, same_line, unit="frame", render_pixels=False):
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        bounds = (Inches(1), Inches(1), Inches(8), Inches(3))
        if unit == "table-cell":
            shape = slide.shapes.add_table(2, 1, *bounds)
            address = {"id": shape.shape_id, "cell": [1, 0]}
            neighbor = {"id": shape.shape_id, "cell": [0, 0]}
        else:
            shapes = slide.shapes
            if unit == "grouped-frame":
                shapes = shapes.add_group_shape().shapes
            other = shapes.add_textbox(Inches(1), Inches(5), Inches(8), Inches(1))
            shape = shapes.add_textbox(*bounds)
            address = {"id": shape.shape_id}
            neighbor = {"id": other.shape_id}
        frame = frame_at(shape, address)
        fixed_box = render_pixels and unit != "table-cell"
        if fixed_box:
            # A no-wrap, auto-growing textbox can be centered on its content by
            # Impress. Pin this range fixture to a fixed box so changing the
            # width of B34 cannot recenter either line.
            frame.auto_size = MSO_AUTO_SIZE.NONE
            frame.word_wrap = True
            frame.vertical_anchor = MSO_ANCHOR.TOP
            frame._txBody.bodyPr.set("anchorCtr", "0")
        neighbor_frame = frame_at(find_shape(slide.shapes, neighbor["id"]), neighbor)
        neighbor_frame.text = "이웃 K89"
        reference = frame.paragraphs[0]
        target = reference if same_line else frame.add_paragraph()
        if fixed_box:
            for paragraph in frame.paragraphs:
                paragraph.alignment = PP_ALIGN.LEFT
        # Keep same-line height governed by an unedited run of the target
        # face, while still forcing the formatter to split the selected run.
        reference_runs = [(reference, "기준 A12   ", "Arial", 14, "225CA0", False)]
        if same_line and render_pixels and operation == "size":
            reference_runs = [
                (reference, "기준 ", "Arial", 14, "225CA0", False),
                (reference, "A12   ", "Courier New", 36, "225CA0", True),
            ]
        seed = (
            *reference_runs,
            (target, "대상 B34 / C56", "Courier New", 19, "452A61", True),
        )
        for paragraph, text, family, size, color, bold in seed:
            run = paragraph.add_run()
            run.text = text
            run.font.name = family
            run.font.size = Pt(size)
            run.font.color.rgb = RGBColor.from_string(color)
            run.font.bold = bold

        initial = save(presentation)
        start = frame.text.index("B34")
        end = start + len("B34")
        frames = [] if render_pixels else None
        if operation == "size":
            reopened = self.edit_and_reopen(initial, {"text_edit": {
                "target": address, "text": frame.text, "sizes": [[start, end, 27]],
            }}, frames=frames)
        else:
            reopened = self.edit_and_reopen(initial, {
                "operation": "color", "target": address, "value": "C53140",
                "selection": [start, end],
            }, frames=frames)
        original = Presentation(io.BytesIO(initial))

        def frame_in(deck, target):
            return frame_at(find_shape(deck.slides[0].shapes, target["id"]), target)

        def layout(deck):
            slide = deck.slides[0]
            return (
                deck.slide_width,
                deck.slide_height,
                [etree.tostring(node, method="c14n") for node in slide._element.xpath(
                    ".//a:xfrm | .//p:xfrm | .//a:bodyPr | .//a:pPr"
                )],
            )

        self.assertEqual(layout(reopened), layout(original))
        old_frame = frame_in(original, address)
        new_frame = frame_in(reopened, address)
        self.assertEqual(frame_in(reopened, neighbor).text, "이웃 K89")
        self.assertEqual(etree.tostring(frame_in(reopened, neighbor)._txBody),
                         etree.tostring(frame_in(original, neighbor)._txBody))
        self.assertEqual(old_frame.text, new_frame.text)
        self.assertEqual(new_frame.text[start:end], "B34")

        def character_styles(frame):
            result = []
            for paragraph in frame.paragraphs:
                if result:
                    result.append(None)
                for run in paragraph.runs:
                    props = (run.font.name, run.font.size.pt, str(run.font.color.rgb), run.font.bold)
                    result.extend([props] * len(run.text))
            return result

        expected = character_styles(old_frame)
        for index in range(start, end):
            family, size, color, bold = expected[index]
            expected[index] = (family, 27 if operation == "size" else size,
                               "C53140" if operation == "color" else color, bold)
        self.assertEqual(character_styles(new_frame), expected)
        if frames is not None:
            check_range_pixels(self, "pptx", frames, unit, operation, same_line)
