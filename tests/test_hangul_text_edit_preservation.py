"""Check Hangul range editing, save/reopen and raster comparisons with synthetic data."""

from contextlib import closing
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from PIL import Image, ImageDraw

from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.hangul_format import (
    HANGUL, HEADER, HH, formatting_catalog, property_signature, set_text_with_breaks, text_with_breaks,
)
from desktop.paged_editor import PagedEditor, hwp_id, hwp_paragraphs
from editing import open_package, parse_part
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.hwpx_ranges import SECTION, characters, hwpx_sample
from qa.engine_contracts.text_pixel_checkpoint import (
    INK_MASK_LIMIT, native_pixels, pixel_differences, wrapped_suffix_differences,
)
import store

UPPER_LINE_RUNS = (
    ("가B1", "#3145A6", ("bold", "italic", "underline")),
    (" 다E2", "#AF2030", ("italic",)),
    ("\n보호 R78", "#225CA0", ()),
)


def effects_sample():
    """Two lines in one paragraph; the upper line mixes bold, italic and underline runs."""
    header = etree.Element(HH + "head")
    references = etree.SubElement(header, HH + "refList")
    styles = etree.SubElement(references, HH + "charProperties", itemCnt=str(len(UPPER_LINE_RUNS)))
    section = etree.Element("{http://www.hancom.co.kr/hwpml/2011/section}sec")
    paragraph = etree.SubElement(section, HANGUL + "p", id="0")
    for index, (value, color, effects) in enumerate(UPPER_LINE_RUNS):
        identity = str(index)
        style = etree.SubElement(styles, HH + "charPr", id=identity, height="1000", textColor=color)
        etree.SubElement(style, HH + "fontRef", hangul="0", latin="0")
        for effect in effects:
            attributes = {"type": "BOTTOM", "shape": "SOLID", "color": "#000000"} if effect == "underline" else {}
            etree.SubElement(style, HH + effect, attributes)
        run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef=identity)
        set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("mimetype", "application/hwp+zip")
        package.writestr("Contents/content.hpf", "<package/>")
        package.writestr(HEADER, etree.tostring(header))
        package.writestr(SECTION, etree.tostring(section))
    return output.getvalue()


def saved_character_properties(data):
    """Every saved character with its complete property node, ignoring property IDs."""
    with open_package(data) as package:
        header = parse_part(package, HEADER)
        section = parse_part(package, SECTION)
    styles = {}
    for style in header.iter(HH + "charPr"):
        tag, attributes, text, children = property_signature(style)
        attributes.pop("id")
        styles[style.get("id")] = tag, attributes, text, children
    return [(char, styles[run.get("charPrIDRef")]) for run in section.iter(HANGUL + "run")
            for node in run.findall(HANGUL + "t") for char in text_with_breaks(node)]


class WrappedSuffixRegistrationTests(unittest.TestCase):
    def test_only_a_shared_baseline_snap_is_corrected(self):
        def raster(glyph_y, underline_y, *, x=4, second_offset=0, color="#AF2030"):
            image = Image.new("RGB", (96, 64), "white")
            draw = ImageDraw.Draw(image)
            for y in (glyph_y, glyph_y + 4, glyph_y + 8):
                draw.rectangle((x, y, x + 9, y + 1), fill=color)
                second_y = y + second_offset
                draw.rectangle((x + 15, second_y, x + 24, second_y + 1), fill=color)
            if underline_y is not None:
                draw.rectangle((x, underline_y, x + 34, underline_y + 1), fill="black")
            return image

        roi = (40, 0, 88, 24)
        dx = -40
        before = raster(4, 19, x=44).crop(roi)
        old_ink = sum(765 - sum(rgb) for rgb in before.get_flattened_data())
        for dy, glyph_y, underline_y in ((19.92, 23, 39), (19.08, 24, 38)):
            with self.subTest(dy=dy):
                after = raster(glyph_y, underline_y)
                offset = round(dy)
                rigid_crop = after.crop((0, offset, 48, offset + 24))
                self.assertGreater(pixel_differences(before, rigid_crop)[0] / old_ink, .20)
                (rgb, mask_delta, mask_union), applied_y = wrapped_suffix_differences(before, after, roi, dx, dy)
                self.assertEqual((rgb, mask_delta, applied_y), (0, 0, glyph_y - 4))
                self.assertGreater(mask_union, 0)

        nominal = raster(24, 39, color="#30AF20")
        self.assertEqual(wrapped_suffix_differences(before, nominal, roi, dx, 19.92),
                         (pixel_differences(before, nominal.crop((0, 20, 48, 44))), 20))

        with self.subTest(case="integer translation keeps the nominal crop"):
            exact = wrapped_suffix_differences(before, raster(24, 39), roi, dx, 20)
            (rgb, mask_delta, mask_union), applied_y = exact
            self.assertEqual((rgb, mask_delta, applied_y), (0, 0, 20))
            self.assertGreater(mask_union, 0)
            shifted = raster(23, 39)
            nominal = pixel_differences(before, shifted.crop((0, 20, 48, 44)))
            self.assertGreater(nominal[0] / old_ink, .20)
            self.assertEqual(wrapped_suffix_differences(before, shifted, roi, dx, 20), (nominal, 20))

        for label, changed in (
            ("one glyph moves independently", raster(23, 39, second_offset=3)),
            ("all glyphs move beyond the snap", raster(22, 39)),
            ("suffix shifts horizontally", raster(23, 39, x=6)),
            ("underline moves with the snapped glyphs", raster(23, 38)),
            ("underline disappears", raster(23, None)),
        ):
            with self.subTest(case=label):
                (rgb, mask_delta, mask_union), _ = wrapped_suffix_differences(before, changed, roi, dx, 19.92)
                self.assertTrue(rgb / old_ink >= .20 or mask_delta / mask_union >= .12)

        (rgb, mask_delta, _), _ = wrapped_suffix_differences(
            before, raster(23, 39, color="#30AF20"), roi, dx, 19.92,
        )
        self.assertGreaterEqual(rgb / old_ink, .20)
        self.assertEqual(mask_delta, 0)

    def test_recoloring_cannot_drive_baseline_registration(self):
        before = Image.new("RGB", (32, 12), "white")
        after = Image.new("RGB", (32, 32), "white")
        old_draw, new_draw = ImageDraw.Draw(before), ImageDraw.Draw(after)
        for y in range(2, 10):
            old_color, new_color = ("red", "blue") if y % 2 else ("blue", "red")
            old_draw.line((2, y, 29, y), fill=old_color)
            new_draw.line((2, y + 20, 29, y + 20), fill=new_color)

        roi = (0, 0, 32, 12)
        nominal = pixel_differences(before, after.crop((0, 20, 32, 32)))
        alternate = pixel_differences(before, after.crop((0, 19, 32, 31)))
        self.assertLess(alternate[0], nominal[0])
        self.assertEqual(nominal[1], 0)
        self.assertEqual(wrapped_suffix_differences(before, after, roi, 0, 19.92), (nominal, 20))

    def test_acceptable_nominal_coverage_keeps_layout_translation(self):
        roi = (0, 0, 32, 24)
        before = Image.new("RGB", (32, 24), "white")
        after = Image.new("RGB", (32, 48), "white")
        ImageDraw.Draw(before).rectangle((3, 3, 28, 18), fill="#AF2030")
        ImageDraw.Draw(after).rectangle((3, 22, 28, 37), fill="#AF2030")

        nominal = pixel_differences(before, after.crop((0, 20, 32, 44)))
        _, mismatch, union = nominal
        self.assertGreater(mismatch, 0)
        self.assertLess(mismatch / union, INK_MASK_LIMIT)
        self.assertEqual(wrapped_suffix_differences(before, after, roi, 0, 19.92), (nominal, 20))


class HangulRangePreservationTests(unittest.TestCase):
    def test_native_pixels_match_the_glyph_geometry_revision_and_page(self):
        with TemporaryDirectory() as directory:
            raw = Path(directory) / "frame.rgba"
            raw.write_bytes(bytes((175, 32, 48, 255)))
            frame = {"path": str(raw), "width": 1, "height": 1, "revision": "edited", "page": 2}
            response = {"native_frame": frame, "edit_digest": "edited", "page": 2}
            self.assertEqual(native_pixels(response).getpixel((0, 0)), (175, 32, 48))

            for metadata in ({"revision": "before"}, {"page": 1}):
                with self.subTest(metadata=metadata):
                    stale = dict(response, native_frame={**frame, **metadata})
                    with self.assertRaisesRegex(AssertionError, "same revision and page"):
                        native_pixels(stale)

    def test_size_on_later_part_of_same_line(self):
        self.check_range("size", "   ")

    def test_size_on_other_line(self):
        self.check_range("size", "\n")

    def test_color_on_later_part_of_same_line(self):
        self.check_range("color", "   ")

    def test_color_on_other_line(self):
        self.check_range("color", "\n")

    def test_upper_line_size_preserves_each_saved_character_property(self):
        # Renderer, HWP conversion and pixel registration are in the isolated
        # hangul_regressions/test_hangul_rendered_text.py case of the same name.
        original = effects_sample()
        before = saved_character_properties(original)
        value = "".join(text for text, *_ in UPPER_LINE_RUNS)
        self.assertEqual("".join(char for char, _ in before), value)
        start, end = value.index("1"), value.index("\n")
        expected = list(before)
        for index in range(start, end):
            char, (tag, attributes, text, children) = before[index]
            expected[index] = char, (tag, dict(attributes, height="3600"), text, children)
        self.assertNotEqual(before, expected)
        # The resized range starts inside the bold/italic/underline run and ends in the italic run.
        effects = [{child[0] for child in before[index][1][3]} for index in (start, end - 1)]
        self.assertLessEqual({HH + "bold", HH + "italic", HH + "underline"}, effects[0])
        self.assertEqual(effects[1] - {HH + "fontRef"}, {HH + "italic"})
        identity = hwp_id(0, 0)
        target = {"id": identity}
        rendered = []

        def capture(editor, data, number, **_):
            self.assertEqual(number, 1)
            rendered.append(saved_character_properties(data))
            address = (0, 0)
            formatting, _, _ = formatting_catalog(data)
            editor.texts = dict(hwp_paragraphs(data))
            editor.page_objects = [dict(target, text=editor.texts[address],
                                        hangul_format=address in formatting)]
            return {"page": number}

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.dict(os.environ, DOCVERS_REQUIRE_NATIVE_HANGUL="0"), patch.object(
            PagedEditor, "render", autospec=True, side_effect=capture
        ), closing(CanvasSession()) as canvas, document_repository():
            store.set_desktop_review(False)
            path = Path(directory) / "mixed-effects.hwpx"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic upper line effects")
            base = detail(doc, "main")["branch"]["head_id"]
            canvas.open(doc, "main", base, 1)
            canvas.page(number=1, text_edit={"target": target, "text": value, "sizes": [[start, end, 36]]})
            canvas.page(number=1, operation="undo")
            canvas.page(number=1, operation="redo")
            saved = canvas.save("Synthetic upper line size", 1)
            exported = Path(directory) / "reopened.hwpx"
            save_file(doc, saved["id"], str(exported), "hwpx", overwrite=False)
            self.assertEqual(saved_character_properties(exported.read_bytes()), expected)
            reopened = register(str(exported), "Reopened synthetic upper line effects")
            head = detail(reopened, "main")["branch"]["head_id"]
            canvas.open(reopened, "main", head, 1)
            self.assertEqual(canvas.extension, "hwpx")
            self.assertEqual(path.read_bytes(), original)

        self.assertEqual(rendered, [before, expected, before, expected, expected])

    def check_range(self, operation, separator):
        original = hwpx_sample(separator)
        before = characters(original)
        expected = before.copy()
        value = f"기준 A12{separator}대상 B34 / C56"
        self.assertEqual("".join(char for char, *_ in before), value)
        start = value.index("B34")
        end = start + len("B34")
        identity = hwp_id(0, 0)
        target = {"id": identity}

        rendered = []

        def capture(editor, data, number, **_):
            self.assertEqual(number, 1)
            rendered.append(characters(data))
            address = (0, 0)
            formatting, _, _ = formatting_catalog(data)
            editor.texts = dict(hwp_paragraphs(data))
            editor.page_objects = [dict(target, text=editor.texts[address],
                                        hangul_format=address in formatting)]
            return {"page": number}

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.dict(os.environ, DOCVERS_REQUIRE_NATIVE_HANGUL="0"), patch.object(
            PagedEditor, "render", autospec=True, side_effect=capture
        ), closing(CanvasSession()) as canvas, document_repository():
            store.set_desktop_review(False)
            path = Path(directory) / "mixed-runs.hwpx"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic Hangul range")
            base = detail(doc, "main")["branch"]["head_id"]
            canvas.open(doc, "main", base, 1)
            if operation == "size":
                draft = {"target": target, "text": value, "sizes": [[start, end, 27]]}
                canvas.page(number=1, text_edit=draft)
            else:
                response = canvas.page(number=1, operation="color", target=target, value="C53140",
                                       selection=[start, end])
                self.assertEqual(response["hangul_selection"], [start, end])
            canvas.page(number=1, operation="undo")
            canvas.page(number=1, operation="redo")
            saved = canvas.save("Synthetic Hangul range preservation", 1)
            exported = Path(directory) / "reopened.hwpx"
            save_file(doc, saved["id"], str(exported), "hwpx", overwrite=False)
            reopened = register(str(exported), "Reopened synthetic Hangul file")
            head = detail(reopened, "main")["branch"]["head_id"]
            canvas.open(reopened, "main", head, 1)
            self.assertEqual(canvas.extension, "hwpx")
            self.assertEqual(path.read_bytes(), original)

        for index in range(start, end):
            char, size, color, fonts, bold = expected[index]
            expected[index] = (char, "2700" if operation == "size" else size,
                               "#C53140" if operation == "color" else color, fonts, bold)
        self.assertEqual(rendered, [before, expected, before, expected, expected])
