"""Source/mock checks for the opt-in LibreOffice-free active slide frame.

These tests run the real Deck entry point with synthetic decks. They do not
replace the macOS/Windows installed-app acceptance, which is recorded
separately in docs/pptx-rust-slide-pilot.ko.md.
"""

import io
import os
import subprocess
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt
from pypdf import PdfWriter

import preview
from desktop import slide_native, slide_rust
from desktop.presentation import Deck, save
from preview import PreviewError

FONT = "NanumMyeongjo"
NATIVE = {slide_native.NATIVE_SLIDE_ENV: "1"}
BODY = "Native 본문 body"


def style(frame, typeface=FONT, size=24, color=(0x20, 0x30, 0x40)):
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            run.font.size = Pt(size)
            run.font.color.rgb = RGBColor(*color)
            run.font.name = typeface
            latin = run._r.get_or_add_rPr().find(qn("a:latin"))
            ea = OxmlElement("a:ea")
            ea.set("typeface", typeface)
            latin.addnext(ea)


def native_deck(layout=6, typeface=FONT):
    """Three slides of explicit text and shapes plus notes on every slide."""
    presentation = Presentation()
    for number in range(1, 4):
        slide = presentation.slides.add_slide(presentation.slide_layouts[layout])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xF4)
        if layout == 5:
            slide.shapes.title.text = "제목"
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(1.2))
        box.text_frame.word_wrap = True
        box.text_frame.text = BODY if number == 1 else f"슬라이드 {number} text"
        style(box.text_frame, typeface)
        shape = slide.shapes.add_shape(MSO_SHAPE.OVAL if number == 2 else MSO_SHAPE.RECTANGLE,
                                       Inches(1), Inches(3.5), Inches(3), Inches(1.5))
        shape._element.remove(shape._element.find(qn("p:style")))
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor(0x26, 0x68, 0xC5)
        shape.line.color.rgb = RGBColor(0x10, 0x20, 0x30)
        shape.line.width = Pt(2)
        shape.text_frame.text = "도형 text"
        style(shape.text_frame, typeface, 18, (0xFF, 0xFF, 0xFF))
        slide.notes_slide.notes_text_frame.text = f"노트 {number}"
    return presentation


def parts(data):
    with ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def canonical(data, name):
    return etree.tostring(etree.fromstring(parts(data)[name]), method="c14n")


def pixels(path):
    with Image.open(path) as image:
        return image.convert("RGB").copy()


def fake_convert(calls):
    def convert(source, destination, extension, *, page_range=None, hidden_slides=False, hangul_editor=False):
        calls.append({"page_range": page_range, "hidden": hidden_slides})
        writer = PdfWriter()
        writer.add_blank_page(720, 540)
        with (source.parent / "slide.pdf").open("wb") as stream:
            writer.write(stream)
    return convert


class NoExternalProcess:
    """Record every converter discovery, conversion and process start attempt."""

    def __init__(self, test):
        self.calls = []
        stack = ExitStack()
        test.addCleanup(stack.close)
        for target in ("preview.executable", "preview.run_converter", "desktop.presentation.convert",
                       "desktop.presentation.preview_path"):
            stack.enter_context(patch(target, side_effect=self.recorder(target)))
        stack.enter_context(patch.object(subprocess, "Popen", side_effect=self.recorder("subprocess.Popen")))

    def recorder(self, name):
        def record(*args, **kwargs):
            self.calls.append(name)
            raise AssertionError(f"{name} called")
        return record


def insertion_index(boxes, x):
    """The canvas rule: insert before the first glyph whose centre is right of the click."""
    for index, box in boxes:
        if (box[0] + box[2]) / 2 > x:
            return index
    return boxes[-1][0] + 1


class NativeSlideTests(unittest.TestCase):
    def setUp(self):
        self.source = save(native_deck())

    def open(self, data, digest=None):
        deck = Deck(data, digest)
        self.addCleanup(deck.close)
        return deck

    def text_item(self, result, text=None):
        return next(item for item in result["objects"] if item.get("text") == (text or BODY))

    def test_disabled_by_default_keeps_libreoffice_frame(self):
        calls = []
        with patch.dict(os.environ, {}), \
                patch("desktop.presentation.render_native_slide", side_effect=AssertionError("native")), \
                patch("desktop.presentation.convert", side_effect=fake_convert(calls)):
            os.environ.pop(slide_native.NATIVE_SLIDE_ENV, None)
            result = self.open(self.source).page(1)
        self.assertEqual(result["slide_backend"], "libreoffice")
        self.assertEqual(len(calls), 1)

    def test_supported_slide_renders_without_converter_discovery(self):
        guard = NoExternalProcess(self)
        with patch.dict(os.environ, NATIVE):
            deck = self.open(self.source, "ab" * 32)
            result = deck.page(1)
            deck.prime_preview("cd" * 32)
        self.assertEqual(guard.calls, [])
        self.assertEqual(result["slide_backend"], "native")
        self.assertNotIn("slide_fallback", result)
        self.assertEqual(deck.render_stats, {"native": 1})
        self.assertEqual(deck.timings[-1]["backend"], "native")
        self.assertEqual(pixels(result["image"]).size[0], slide_native.LONG_SIDE)
        item = self.text_item(result)
        glyphs = [index for index, char in enumerate(BODY) if not char.isspace()]
        self.assertEqual([index for index, _ in item["glyph_boxes"]], glyphs)
        self.assertEqual(item["fonts"], [[0, FONT, 24.0, [0x20, 0x30, 0x40]]])
        self.assertEqual(item["baselines"][0][0], 0)
        left, top, right, bottom = item["box"]
        self.assertTrue(left <= item["ink"][0] < item["ink"][2] <= right)
        self.assertTrue(top <= item["ink"][1] < item["ink"][3] <= bottom)
        self.assertTrue(os.path.isfile(result["fonts"][FONT]["path"]))
        # Left-to-right glyph order on one row.
        lefts = [box[0] for _, box in item["glyph_boxes"]]
        self.assertEqual(lefts, sorted(lefts))

    def test_click_edit_save_and_reopen_preserve_pixels_and_package(self):
        guard = NoExternalProcess(self)
        with patch.dict(os.environ, {**NATIVE, slide_rust.RUST_TEXT_ENV: "1"}):
            deck = self.open(self.source)
            before = deck.page(1)
            before_pixels = pixels(before["image"])
            other_before = pixels(deck.page(2)["image"])
            item = self.text_item(deck.page(1))
            boxes = item["glyph_boxes"]
            # Click exactly on the boundary in front of the fourth glyph.
            target_index, target_box = boxes[3]
            index = insertion_index(boxes, target_box[0])
            self.assertEqual(index, target_index)
            edited_text = BODY[:index] + "X" + BODY[index:]
            after = deck.page(1, text_edit={"target": {"id": item["id"]}, "text": edited_text})
            after_pixels = pixels(after["image"])
            edited = self.text_item(after, edited_text)
            caret = dict(edited["glyph_boxes"])
            # The inserted glyph starts where the caret was drawn; earlier glyphs do not move.
            self.assertAlmostEqual(caret[index][0], target_box[0], delta=1 / slide_native.LONG_SIDE)
            for number, box in boxes[:3]:
                self.assertEqual(caret[number], box)
            other_after = pixels(deck.page(2)["image"])
            reopened = self.open(deck.data)
            reopened_pixels = pixels(reopened.page(1)["image"])
        self.assertEqual(guard.calls, [])
        self.assertEqual(sum(deck.edit_stats.values()), 1)
        self.assertTrue(set(deck.edit_stats) <= {"rust-text", "fallback:not-unique",
                                                  "fallback:mismatch", "fallback:error"})
        self.assertEqual(reopened.render_stats, {"native": 1})
        self.assertEqual(after_pixels.tobytes(), reopened_pixels.tobytes())
        self.assertEqual(other_before.tobytes(), other_after.tobytes())
        # Outside the edited text box the frame is unchanged.
        width, height = before_pixels.size
        left, top, right, bottom = item["box"]
        mask = (int(left * width) - 2, int(top * height) - 2, int(right * width) + 3, int(bottom * height) + 3)
        for image in (before_pixels, after_pixels):
            image.paste((0, 0, 0), mask)
        self.assertEqual(before_pixels.tobytes(), after_pixels.tobytes())
        saved, original = parts(deck.data), parts(self.source)
        self.assertEqual(sorted(saved), sorted(original))
        for name in ("ppt/slides/slide2.xml", "ppt/slides/slide3.xml", "ppt/notesSlides/notesSlide1.xml",
                     "ppt/notesSlides/notesSlide2.xml", "ppt/notesSlides/notesSlide3.xml",
                     "ppt/slides/_rels/slide1.xml.rels", "ppt/_rels/presentation.xml.rels",
                     "ppt/presentation.xml", "ppt/slideMasters/slideMaster1.xml",
                     "ppt/slideLayouts/slideLayout7.xml", "ppt/theme/theme1.xml"):
            self.assertEqual(canonical(deck.data, name), canonical(self.source, name), name)
        self.assertEqual(deck.states[0], self.source)
        self.assertEqual(Presentation(io.BytesIO(deck.data)).slides[0].shapes[0].text_frame.text, edited_text)
        with patch.dict(os.environ, NATIVE):
            undone = deck.page(1, "undo")
            self.assertEqual(pixels(undone["image"]).tobytes(), pixels(self.open(self.source).page(1)["image"]).tobytes())

    def unsupported_cases(self):
        cases = {}
        presentation = native_deck()
        presentation.slides[0]._element.set("show", "0")
        cases["hidden-slide"] = presentation
        presentation = native_deck()
        background = presentation.slides[0]._element.find(f"{qn('p:cSld')}/{qn('p:bg')}")
        background.getparent().remove(background)
        cases["master-background"] = presentation
        cases["placeholder"] = native_deck(layout=5)
        cases["theme-font"] = native_deck(typeface="+mn-lt")
        cases["font-unavailable"] = native_deck(typeface="GitDoc Missing Font 7Q")
        presentation = native_deck()
        presentation.slides[0].shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(5), Inches(5), Inches(1), Inches(1))
        cases["theme-style"] = presentation
        presentation = native_deck()
        image = io.BytesIO()
        Image.new("RGB", (8, 8), (20, 120, 200)).save(image, "PNG")
        image.seek(0)
        presentation.slides[0].shapes.add_picture(image, Inches(6), Inches(5), Inches(1))
        cases["shape:pic"] = presentation
        return cases

    def test_unsupported_slides_fall_back_before_drawing(self):
        for reason, presentation in self.unsupported_cases().items():
            with self.subTest(reason=reason):
                data = save(presentation)
                calls = []
                with patch.dict(os.environ, NATIVE), \
                        patch("desktop.presentation.convert", side_effect=fake_convert(calls)), \
                        patch("desktop.slide_native.Image") as drawing:
                    deck = self.open(data)
                    result = deck.page(1)
                drawing.new.assert_not_called()
                self.assertEqual(result["slide_backend"], "libreoffice")
                self.assertEqual(result["slide_fallback"], reason)
                self.assertEqual(deck.render_stats[f"native-fallback:{reason}"], 1)
                self.assertEqual(len(calls), 1)
                self.assertEqual(deck.data, data)

    def test_fallback_without_converter_reports_error_and_keeps_original(self):
        presentation = native_deck()
        presentation.slides[0]._element.set("show", "0")
        data = save(presentation)
        discovered = []

        def missing(*args, **kwargs):
            discovered.append(args[0])
            raise PreviewError("미리보기 도구 soffice을 찾을 수 없습니다.")

        with patch.dict(os.environ, NATIVE), patch("preview.executable", side_effect=missing), \
                patch("preview.font_environment", return_value=dict(os.environ)), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("process started")):
            deck = self.open(data)
            with self.assertRaises(PreviewError):
                deck.page(1)
        self.assertEqual(discovered, ["soffice"])
        self.assertEqual(deck.render_stats["native-fallback:hidden-slide"], 1)
        self.assertEqual(deck.data, data)
        self.assertEqual(deck.position, 0)


if __name__ == "__main__":
    unittest.main()
