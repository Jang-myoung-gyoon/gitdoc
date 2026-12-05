import io
import os
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from desktop import slide_rust
from desktop.presentation import Deck, save

ENABLED = {slide_rust.RUST_TEXT_ENV: "1"}


def synthetic_deck():
    """Three slides with a plain text box on each and preserved neighbours."""
    presentation = Presentation()
    for number in range(1, 4):
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = f"합성 제목 {number}"
        box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1))
        box.text_frame.text = f"본문 {number} body"
        slide.notes_slide.notes_text_frame.text = f"노트 {number}"
    slide = presentation.slides[2]
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(3.2), Inches(4), Inches(1)).table
    table.cell(0, 0).text = "표 셀"
    chart = CategoryChartData()
    chart.categories = ["가", "나"]
    chart.add_series("계열", (1, 2))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5.2), Inches(3.2),
                           Inches(3), Inches(2), chart)
    image = io.BytesIO()
    Image.new("RGB", (8, 8), (20, 120, 200)).save(image, "PNG")
    image.seek(0)
    slide.shapes.add_picture(image, Inches(1), Inches(4.5), Inches(1))
    return presentation


def parts(data):
    with ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def canonical(data, name):
    return etree.tostring(etree.fromstring(parts(data)[name]), method="c14n")


class FakeDocument:
    """Stands in for office_oxide so the plumbing is deterministic."""
    def __init__(self, count=1, output=None, error=None):
        self.count, self.output, self.error = count, output, error
        self.calls = []

    def from_bytes(self, data, extension):
        if self.error:
            raise self.error
        self.calls.append(extension)
        return self

    def replace_text(self, find, replacement):
        self.calls.append((find, replacement))
        return self.count

    def to_bytes(self):
        return self.output

    def close(self):
        pass


class RustTextPilotTests(unittest.TestCase):
    def setUp(self):
        self.source = save(synthetic_deck())
        self.deck = self.open(self.source)
        presentation = Presentation(io.BytesIO(self.source))
        self.box = {"id": presentation.slides[2].shapes[1].shape_id}

    def open(self, data):
        deck = Deck(data)
        self.addCleanup(deck.close)
        render = patch.object(deck, "render", side_effect=lambda pres, index, data=None: {
            "page": index + 1, "count": len(pres.slides)})
        render.start()
        self.addCleanup(render.stop)
        return deck

    def python_reference(self, text):
        deck = self.open(self.source)
        with patch.dict(os.environ, {slide_rust.RUST_TEXT_ENV: "0"}):
            deck.page(3, text_edit={"target": self.box, "text": text})
        return deck.data

    def texts(self, deck=None):
        presentation = Presentation(io.BytesIO((deck or self.deck).data))
        return presentation.slides[2].shapes[1].text_frame.text

    def test_disabled_by_default_keeps_python_output(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(slide_rust.RUST_TEXT_ENV, None)
            self.deck.page(3, text_edit={"target": self.box, "text": "본문 3 edited"})
        self.assertEqual(self.deck.edit_stats, {"fallback:disabled": 1})
        self.assertEqual(self.texts(), "본문 3 edited")
        self.assertEqual([entry["stage"] for entry in self.deck.timings], ["edit"])

    def test_matching_rust_package_is_used_saved_and_undoable(self):
        reference = self.python_reference("본문 3 edited")
        fake = FakeDocument(output=reference)
        with patch.object(slide_rust, "EditableDocument", fake), patch.dict(os.environ, ENABLED):
            result = self.deck.page(3, text_edit={"target": self.box, "text": "본문 3 edited"})
        self.assertEqual(fake.calls, ["pptx", ("본문 3 body", "본문 3 edited")])
        self.assertEqual(self.deck.edit_stats, {"rust-text": 1})
        self.assertEqual(self.deck.timings[-1]["backend"], "rust-text")
        self.assertEqual(self.deck.data, reference)
        self.assertTrue(result["dirty"])
        reopened = self.open(self.deck.data)
        self.assertEqual(self.texts(reopened), "본문 3 edited")
        self.deck.page(3, "undo")
        self.assertEqual(self.texts(), "본문 3 body")
        self.deck.page(3, "redo")
        self.assertEqual(self.texts(), "본문 3 edited")

    def test_ambiguous_mismatched_or_failed_rust_edits_fall_back(self):
        reference = self.python_reference("본문 3 edited")
        wrong = self.python_reference("본문 3 other")
        cases = {"not-unique": FakeDocument(count=2, output=reference),
                 "mismatch": FakeDocument(output=wrong),
                 "error": FakeDocument(error=ValueError("synthetic"))}
        for reason, fake in cases.items():
            with self.subTest(reason=reason):
                deck = self.open(self.source)
                with patch.object(slide_rust, "EditableDocument", fake), patch.dict(os.environ, ENABLED):
                    deck.page(3, text_edit={"target": self.box, "text": "본문 3 edited"})
                self.assertEqual(deck.edit_stats, {f"fallback:{reason}": 1})
                self.assertEqual(self.texts(deck), "본문 3 edited")
                self.assertEqual(canonical(deck.data, "ppt/slides/slide3.xml"),
                                 canonical(reference, "ppt/slides/slide3.xml"))

    def test_unsupported_text_edits_never_call_office_oxide(self):
        fake = FakeDocument(error=AssertionError("office_oxide called"))
        presentation = Presentation(io.BytesIO(self.source))
        paragraph = presentation.slides[0].shapes[1].text_frame.paragraphs[0]
        paragraph.add_run().text = " 둘째"
        styled = save(presentation)
        first = {"id": presentation.slides[0].shapes[1].shape_id}
        cases = [
            ("paragraph-count", self.source, 3, {"target": self.box, "text": "본문 3\nbody"}),
            ("size-runs", self.source, 3, {"target": self.box, "text": "본문 3 body!", "sizes": [[0, 2, 30]]}),
            ("run-structure", styled, 1, {"target": first, "text": "본문 1 body 셋째"}),
            ("table-cell", self.source, 3, {"target": {"id": presentation.slides[2].shapes[2].shape_id,
                                                       "cell": [0, 0]}, "text": "표 셀 편집"}),
        ]
        for reason, data, number, edit in cases:
            with self.subTest(reason=reason):
                deck = self.open(data)
                with patch.object(slide_rust, "EditableDocument", fake), patch.dict(os.environ, ENABLED):
                    deck.page(number, text_edit=edit)
                self.assertEqual(deck.edit_stats, {f"fallback:{reason}": 1})

    def test_real_office_oxide_round_trip_preserves_other_parts(self):
        # Whichever backend wins, the saved package must match the python-pptx edit.
        reference = self.python_reference("본문 3 edited")
        with patch.dict(os.environ, ENABLED):
            self.deck.page(3, text_edit={"target": self.box, "text": "본문 3 edited"})
        self.assertEqual(sum(self.deck.edit_stats.values()), 1)
        self.assertTrue(set(self.deck.edit_stats) <= {"rust-text", "fallback:not-unique",
                                                       "fallback:mismatch", "fallback:error"})
        saved, expected, original = parts(self.deck.data), parts(reference), parts(self.source)
        self.assertEqual(sorted(saved), sorted(original))
        for name in saved:
            if name.endswith((".xml", ".rels")):
                self.assertEqual(canonical(self.deck.data, name), canonical(reference, name), name)
            else:
                self.assertEqual(saved[name], expected[name], name)
        for name in ("ppt/slides/slide1.xml", "ppt/slides/slide2.xml", "ppt/notesSlides/notesSlide3.xml",
                     "ppt/slideMasters/slideMaster1.xml", "ppt/theme/theme1.xml"):
            self.assertEqual(canonical(self.deck.data, name), canonical(self.source, name), name)
        self.assertEqual(self.texts(self.open(self.deck.data)), "본문 3 edited")
        self.deck.page(3, "undo")
        self.assertEqual(self.texts(), "본문 3 body")


if __name__ == "__main__":
    unittest.main()
