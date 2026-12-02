"""Check serialized Word and slide runs with the production formatters."""

from contextlib import closing
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from blank_documents import blank_bytes
from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.paged_editor import PagedEditor
from desktop.presentation import Deck, find_shape, frame_at, save
from editing import WORD, office_blocks, open_package, parse_part, rewrite_package
import store


def reopen_canvas_file(canvas, source, doc, version):
    path = source.with_stem("reopened")
    extension = source.suffix[1:]
    save_file(doc, version, str(path), extension, overwrite=False)
    reopened = register(str(path), "Reopened synthetic Office file")
    head = detail(reopened, "main")["branch"]["head_id"]
    canvas.open(reopened, "main", head, 1)


class WordRangePreservationTests(unittest.TestCase):
    def test_line_end_enter_through_canvas_history_and_same_format_save(self):
        for unit in ("body", "table-cell"):
            with self.subTest(unit=unit):
                self.check_line_end_enter(unit)

    def check_line_end_enter(self, unit):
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

        def capture(data, number, **_):
            self.assertEqual(number, 1)
            at_render.append(canonical_document(data))
            return {"page": number}

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.object(PagedEditor, "render", side_effect=capture), closing(CanvasSession()) as canvas:
            store.initialize()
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

    def test_size_on_later_part_of_same_line(self):
        self.check_range(same_line=True)

    def test_size_on_other_line(self):
        self.check_range(same_line=False)

    def test_size_ranges_in_table_cell(self):
        for same_line in (False, True):
            with self.subTest(same_line=same_line):
                self.check_range(same_line=same_line, in_table=True)

    def check_range(self, *, same_line, in_table=False):
        part = "word/document.xml"
        tag = f"{{{WORD}}}"
        with open_package(blank_bytes("docx")) as package:
            document = parse_part(package, part)
            body = document.find(tag + "body")
            reference = body.find(tag + "p")
            if in_table:
                table = etree.Element(tag + "tbl")
                reference.addprevious(table)
                row = etree.SubElement(table, tag + "tr")
                cell = etree.SubElement(row, tag + "tc")
                cell.append(reference)
            if same_line:
                target = reference
            else:
                target = etree.Element(tag + "p")
                reference.addnext(target)
            for paragraph, value, family, size, color in (
                (reference, "기준 A12   ", "Arial", "28", "225CA0"),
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

        def capture(data, number, **_):
            self.assertEqual(number, 1)
            rendered.append(blocks(data))
            return {"page": number}

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.object(PagedEditor, "render", side_effect=capture), closing(CanvasSession()) as canvas:
            store.initialize()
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


class SlideRangePreservationTests(unittest.TestCase):
    def edit_and_reopen(self, original, *operations):
        """Check the file submitted to the renderer at each bridge checkpoint."""
        rendered = []

        def capture(_deck, presentation, index, data=None):
            self.assertEqual(index, 0)
            rendered.append(etree.tostring(presentation.slides[index]._element, method="c14n"))
            return {"page": index + 1}

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.object(Deck, "render", autospec=True, side_effect=capture), patch.object(
            Deck, "prime_preview", autospec=True
        ), closing(CanvasSession()) as canvas:
            store.initialize()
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

    def check_centered_enter(self, unit):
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

        def reopen(data):
            shapes = Presentation(io.BytesIO(data)).slides[0].shapes
            return find_shape(shapes, address["id"])

        def geometry(shape):
            return (shape.left, shape.top, shape.width, shape.height)

        def runs(paragraph):
            return [(run.text, etree.tostring(run._r.rPr)) for run in paragraph.runs]

        initial = save(presentation)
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

    def check_range(self, operation, *, same_line, unit="frame"):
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
        neighbor_frame = frame_at(find_shape(slide.shapes, neighbor["id"]), neighbor)
        neighbor_frame.text = "이웃 K89"
        reference = frame.paragraphs[0]
        target = reference if same_line else frame.add_paragraph()
        seed = (
            (reference, "기준 A12   ", "Arial", 14, "225CA0", False),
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
        if operation == "size":
            reopened = self.edit_and_reopen(initial, {"text_edit": {
                "target": address, "text": frame.text, "sizes": [[start, end, 27]],
            }})
        else:
            reopened = self.edit_and_reopen(initial, {
                "operation": "color", "target": address, "value": "C53140",
                "selection": [start, end],
            })
        original = Presentation(io.BytesIO(initial))

        def frame_in(deck, target):
            return frame_at(find_shape(deck.slides[0].shapes, target["id"]), target)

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
