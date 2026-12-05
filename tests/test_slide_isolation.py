import io
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from lxml import etree
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches
from pypdf import PdfWriter

import preview
from desktop.presentation import Deck, isolated_slide, isolation_blocker, save


def synthetic_deck(count=3):
    presentation = Presentation()
    for number in range(1, count + 1):
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = f"합성 제목 {number} Title"
        box = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(6), Inches(1))
        box.text_frame.text = f"본문 {number} body"
    return presentation


def canonical(slide):
    return etree.tostring(slide._element, method="c14n")


def fake_pdf(pages, size=(720, 540)):
    def convert(source, destination, extension, *, page_range=None, hidden_slides=False, hangul_editor=False):
        calls.append({"source": source.read_bytes(), "page_range": page_range, "hidden": hidden_slides})
        writer = PdfWriter()
        for _ in range(pages(page_range)):
            writer.add_blank_page(*size)
        with (source.parent / "slide.pdf").open("wb") as stream:
            writer.write(stream)
    calls = []
    return convert, calls


class IsolatedSlideTests(unittest.TestCase):
    def test_single_slide_copy_keeps_target_slide_layout_and_size(self):
        presentation = synthetic_deck()
        data = save(presentation)
        single, reason = isolated_slide(data, 1)
        self.assertIsNone(reason)
        result = Presentation(io.BytesIO(single))
        self.assertEqual(len(result.slides), 1)
        self.assertEqual(canonical(result.slides[0]), canonical(presentation.slides[1]))
        self.assertEqual(result.slides[0].slide_layout.name, presentation.slides[1].slide_layout.name)
        self.assertEqual((result.slide_width, result.slide_height),
                         (presentation.slide_width, presentation.slide_height))
        self.assertEqual(len(Presentation(io.BytesIO(data)).slides), 3)

    def test_sections_and_custom_shows_are_removed_from_copy(self):
        presentation = synthetic_deck()
        root = presentation.part._element
        custom = OxmlElement("p:custShowLst")
        root.insert(root.index(root.find(qn("p:notesSz"))) + 1, custom)
        ext_list = root.find(qn("p:extLst"))
        if ext_list is None:
            ext_list = OxmlElement("p:extLst")
            root.append(ext_list)
        ext = etree.SubElement(ext_list, qn("p:ext"), uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}")
        etree.SubElement(ext, "{http://schemas.microsoft.com/office/powerpoint/2010/main}sectionLst")
        single, reason = isolated_slide(save(presentation), 0)
        self.assertIsNone(reason)
        result = Presentation(io.BytesIO(single)).part._element
        self.assertIsNone(result.find(qn("p:custShowLst")))
        self.assertFalse([node for node in result.iter() if str(node.tag).endswith("}sectionLst")])

    def test_neighbour_dependent_slides_are_not_isolated(self):
        cases = {}
        presentation = synthetic_deck()
        presentation.slides[1]._element.set("show", "0")
        cases["hidden-slide"] = presentation
        presentation = synthetic_deck()
        paragraph = presentation.slides[1].shapes[1].text_frame.paragraphs[0]
        field = OxmlElement("a:fld")
        field.set("id", "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}")
        field.set("type", "slidenum")
        text = OxmlElement("a:t")
        text.text = "2"
        field.append(text)
        paragraph._p.append(field)
        cases["slide-number-field"] = presentation
        presentation = synthetic_deck()
        presentation.slides[1].part.relate_to(presentation.slides[2].part, RT.SLIDE)
        cases["slide-link"] = presentation
        cases["single-slide"] = synthetic_deck(1)
        for reason, presentation in cases.items():
            with self.subTest(reason=reason):
                index = 0 if reason == "single-slide" else 1
                reread = Presentation(io.BytesIO(save(presentation)))
                self.assertEqual(isolation_blocker(reread, index), reason)
                self.assertEqual(isolated_slide(save(presentation), index), (None, reason))


class SourcePageTests(unittest.TestCase):
    def setUp(self):
        self.data = save(synthetic_deck())
        self.deck = Deck(self.data)
        self.addCleanup(self.deck.close)

    def test_changed_slide_renders_from_one_slide_copy_and_reuses_cache(self):
        convert, calls = fake_pdf(lambda page_range: 1)
        presentation = Presentation(io.BytesIO(self.data))
        with patch("desktop.presentation.convert", side_effect=convert), \
                patch.dict(os.environ, {"DOCVERS_SLIDE_ISOLATION": "1"}):
            pdf, page = self.deck.source_page(presentation, 2, self.data)
            again = self.deck.source_page(presentation, 2, self.data)
        self.assertEqual((page, again), (1, (pdf, 1)))
        self.assertTrue(Path(pdf).is_file())
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0]["page_range"])
        self.assertTrue(calls[0]["hidden"])
        rendered = Presentation(io.BytesIO(calls[0]["source"]))
        self.assertEqual(len(rendered.slides), 1)
        self.assertEqual(canonical(rendered.slides[0]), canonical(presentation.slides[2]))
        self.assertEqual(self.deck.render_stats, {"isolated": 1, "slide-cache": 1})

    def test_unexpected_isolated_output_falls_back_to_full_deck_page(self):
        convert, calls = fake_pdf(lambda page_range: 1 if page_range else 2)
        presentation = Presentation(io.BytesIO(self.data))
        with patch("desktop.presentation.convert", side_effect=convert):
            _, page = self.deck.source_page(presentation, 1, self.data)
        self.assertEqual(page, 1)
        self.assertEqual([call["page_range"] for call in calls], [None, "2"])
        self.assertEqual(calls[1]["source"], self.data)
        self.assertEqual(self.deck.render_stats, {"fallback:isolated-render": 1, "full-deck": 1})

    def test_isolated_converter_failure_falls_back(self):
        attempts = []

        def convert(source, destination, extension, *, page_range=None, **_):
            attempts.append(page_range)
            if page_range is None:
                raise preview.PreviewError("synthetic")
            writer = PdfWriter()
            writer.add_blank_page(720, 540)
            with (source.parent / "slide.pdf").open("wb") as stream:
                writer.write(stream)

        presentation = Presentation(io.BytesIO(self.data))
        with patch("desktop.presentation.convert", side_effect=convert):
            self.deck.source_page(presentation, 0, self.data)
        self.assertEqual(attempts, [None, "1"])
        self.assertEqual(self.deck.render_stats["fallback:isolated-render"], 1)

    def test_full_deck_failure_is_still_reported(self):
        def convert(source, destination, extension, *, page_range=None, **_):
            raise preview.PreviewError("synthetic")

        presentation = Presentation(io.BytesIO(self.data))
        with patch("desktop.presentation.convert", side_effect=convert), self.assertRaises(preview.PreviewError):
            self.deck.source_page(presentation, 0, self.data)

    def test_isolation_can_be_disabled_for_comparison(self):
        convert, calls = fake_pdf(lambda page_range: 1)
        presentation = Presentation(io.BytesIO(self.data))
        with patch("desktop.presentation.convert", side_effect=convert), \
                patch.dict(os.environ, {"DOCVERS_SLIDE_ISOLATION": "0"}):
            self.deck.source_page(presentation, 1, self.data)
        self.assertEqual([call["page_range"] for call in calls], ["2"])
        self.assertEqual(self.deck.render_stats, {"fallback:disabled": 1, "full-deck": 1})

    def test_size_mismatch_against_base_preview_falls_back(self):
        convert, calls = fake_pdf(lambda page_range: 1, size=(960, 540))
        base = Path(self.deck.directory.name) / "base.pdf"
        writer = PdfWriter()
        for _ in range(3):
            writer.add_blank_page(720, 540)
        with base.open("wb") as stream:
            writer.write(stream)
        self.deck.base_preview = base
        presentation = Presentation(io.BytesIO(self.data))
        presentation.slides[0].shapes[1].text_frame.text = "변경 edited"
        data = save(presentation)
        with patch("desktop.presentation.convert", side_effect=convert):
            self.deck.source_page(Presentation(io.BytesIO(data)), 0, data)
        self.assertEqual([call["page_range"] for call in calls], [None, "1"])
        self.assertEqual(self.deck.render_stats["fallback:isolated-render"], 1)


class ConversionLogTests(unittest.TestCase):
    def test_convert_records_range_duration_and_failure(self):
        preview.conversion_log(clear=True)
        with patch("preview.convert_once"):
            preview.convert(Path("a.pptx"), Path("a.pdf"), "pptx", page_range="2")
        with patch("preview.convert_once", side_effect=preview.PreviewError("x")), \
                self.assertRaises(preview.PreviewError):
            preview.convert(Path("b.docx"), Path("b.pdf"), "docx")
        entries = preview.conversion_log(clear=True)
        self.assertEqual([(e["extension"], e["page_range"], e["ok"]) for e in entries],
                         [("pptx", "2", True), ("docx", None, False)])
        self.assertTrue(all(e["seconds"] >= 0 for e in entries))
        self.assertEqual(preview.conversion_log(), [])


if __name__ == "__main__":
    unittest.main()
