"""Check serialized Word and slide runs with the production formatters."""

from contextlib import closing
import io
import unittest

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from blank_documents import blank_bytes
from desktop.paged_editor import PagedEditor
from desktop.presentation import Deck, save
from editing import WORD, office_blocks, open_package, parse_part, rewrite_package


class WordRangePreservationTests(unittest.TestCase):
    def test_size_on_later_part_of_same_line(self):
        self.check_range(same_line=True)

    def test_size_on_other_line(self):
        self.check_range(same_line=False)

    def check_range(self, *, same_line):
        part = "word/document.xml"
        tag = f"{{{WORD}}}"
        with open_package(blank_bytes("docx")) as package:
            document = parse_part(package, part)
            body = document.find(tag + "body")
            reference = body.find(tag + "p")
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

        expected = blocks(original)
        identity = 1 if same_line else 2
        text = "".join(character for character, *_ in expected[identity])
        start = text.index("B34")
        end = start + len("B34")
        with closing(PagedEditor("docx", original)) as editor:
            changed = editor.apply(editor.data, "size", None, {"id": identity}, 27, [start, end])
        for offset in range(start, end):
            character, family, _, color = expected[identity][offset]
            expected[identity][offset] = (character, family, "54", color)
        self.assertEqual(blocks(changed), expected)


class SlideRangePreservationTests(unittest.TestCase):
    def test_size_on_later_part_of_same_line(self):
        self.check_range("size", same_line=True)

    def test_color_on_later_part_of_same_line(self):
        self.check_range("color", same_line=True)

    def test_size_on_other_line(self):
        self.check_range("size", same_line=False)

    def test_color_on_other_line(self):
        self.check_range("color", same_line=False)

    def check_range(self, operation, *, same_line):
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(3))
        reference = box.text_frame.paragraphs[0]
        target = reference if same_line else box.text_frame.add_paragraph()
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
        working = Deck(initial)
        self.addCleanup(working.close)
        start = box.text_frame.text.index("B34")
        end = start + len("B34")
        if operation == "size":
            working.edit_text(presentation, 0, {"id": box.shape_id}, box.text_frame.text,
                              [(start, end, 27)])
        else:
            working.apply(presentation, 0, "color", target={"id": box.shape_id},
                          value="C53140", selection=[start, end])
        reopened = Presentation(io.BytesIO(save(presentation)))
        old_frame = Presentation(io.BytesIO(initial)).slides[0].shapes[0].text_frame
        new_frame = reopened.slides[0].shapes[0].text_frame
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
