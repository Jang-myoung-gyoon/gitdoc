"""Check persisted slide run scopes with the production formatter and a synthetic deck."""

import io
import unittest

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from desktop.presentation import Deck, save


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
