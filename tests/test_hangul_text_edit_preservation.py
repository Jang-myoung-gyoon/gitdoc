"""Check Hangul character ranges and protected glyphs through desktop rendering."""

from bisect import bisect_right
from contextlib import closing
from copy import deepcopy
import io
from itertools import groupby
from math import ceil, floor
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from PIL import Image, ImageChops, ImageDraw

from blank_documents import blank_hangul
from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.exporting import convert_format
from desktop.hangul_format import (
    HANGUL, HEADER, HH, format_paragraph, formatting_catalog, property_signature,
    set_text_with_breaks, text_with_breaks,
)
from desktop.paged_editor import PagedEditor, hangul_xml, hwp_id, hwp_paragraphs
from editing import open_package, parse_part, rewrite_package
from page_text import embedded_text
from preview import PreviewError, preview_path, rhwp_command
from text_pixel_checkpoint import pixel_checkpoint
import store


SECTION = "Contents/section0.xml"
INK_MASK_LIMIT = .12


def hwpx_sample(separator):
    """Build a minimal synthetic source package for the formatter."""
    header = etree.Element(HH + "head")
    references = etree.SubElement(header, HH + "refList")
    styles = etree.SubElement(references, HH + "charProperties", itemCnt="2")
    section = etree.Element("{http://www.hancom.co.kr/hwpml/2011/section}sec")
    paragraph = etree.SubElement(section, HANGUL + "p", id="0")
    for index, (value, size, color) in enumerate((
        ("기준 A12" + separator, "1400", "#225CA0"),
        ("대상 B34 / C56", "1900", "#452A61"),
    )):
        identity = str(index)
        style = etree.SubElement(styles, HH + "charPr", id=identity, height=size, textColor=color)
        etree.SubElement(style, HH + "fontRef", hangul=identity, latin=identity)
        if index:
            etree.SubElement(style, HH + "bold")
        run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef=identity)
        set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("mimetype", "application/hwp+zip")
        package.writestr("Contents/content.hpf", "<package/>")
        package.writestr(HEADER, etree.tostring(header))
        package.writestr(SECTION, etree.tostring(section))
    return output.getvalue()


def characters(data):
    with open_package(data) as package:
        header = parse_part(package, HEADER)
        section = parse_part(package, SECTION)
    styles = {style.get("id"): style for style in header.iter(HH + "charPr")}
    result = []
    for run in section.iter(HANGUL + "run"):
        node = run.find(HANGUL + "t")
        if node is None:
            continue
        style = styles[run.get("charPrIDRef")]
        props = (style.get("height"), style.get("textColor"), dict(style.find(HH + "fontRef").attrib),
                 style.find(HH + "bold") is not None)
        result.extend((char, *props) for char in text_with_breaks(node))
    return result


def rendered_sample(blank, body, *, page_height=None):
    with open_package(blank) as package:
        root = parse_part(package, SECTION)
        guard = root.find(HANGUL + "p")
        if page_height is not None:
            guard.find(f".//{HANGUL}pagePr").set("height", str(page_height))
        for index, value in enumerate(("보호 R78", body, "후속 S90")):
            if index:
                paragraph = etree.SubElement(root, HANGUL + "p", **dict(guard.attrib))
            else:
                paragraph = guard
                if (segments := paragraph.find(HANGUL + "linesegarray")) is not None:
                    paragraph.remove(segments)
            paragraph.set("id", str(index))
            run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef="0")
            set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
        return rewrite_package(package, {SECTION: root})


def mixed_effects_sample(blank):
    body = "가B1   다E2 " + "한글 Ab12 " * 4 + "이동 C34\n보호 R78"
    tail = body.index("이동")
    data = rendered_sample(blank, body)
    for operation, value, start, end in (
        ("bold", True, 0, 2), ("italic", True, 1, 3), ("underline", True, 0, 3),
        ("bold", True, 7, 10), ("italic", True, 6, 8), ("underline", True, 7, 8),
        ("bold", True, tail, len(body)), ("italic", True, tail + 1, len(body) - 1),
        ("underline", True, tail + 3, len(body) - 2),
        ("color", "AF2030", tail, len(body) - 1), ("color", "3145A6", 0, 3),
    ):
        data = format_paragraph(data, 0, 1, operation, value, selection=(start, end), original=body)
    return data, body


def character_properties(path, *, read_hwpx=hangul_xml):
    with open_package(read_hwpx(path)) as package:
        header = parse_part(package, HEADER)
        section = parse_part(package, SECTION)
    styles = {style.get("id"): style for style in header.iter(HH + "charPr")}
    for style in styles.values():
        del style.attrib["id"]
    result = []
    for paragraph in section.findall(HANGUL + "p"):
        chars = []
        for run in paragraph.findall(HANGUL + "run"):
            style = styles[run.get("charPrIDRef")]
            chars.extend((letter, style) for node in run.findall(HANGUL + "t")
                         for letter in text_with_breaks(node))
        result.append(chars)
    return result


def native_pixels(response):
    frame = response["native_frame"]
    if (frame["revision"], frame["page"]) != (response["edit_digest"], response["page"]):
        raise AssertionError("Native raster and glyph geometry must share the same revision and page")
    return Image.frombytes("RGBA", (frame["width"], frame["height"]),
                           Path(frame["path"]).read_bytes()).convert("RGB")


def native_lines(response):
    """Read the same glyphs, styles and baselines the canvas receives."""
    lines = []
    for item in response["objects"]:
        boxes = dict(item.get("glyph_boxes", ()))
        if not boxes:
            continue
        rows = item["hangul_rows"]
        baselines = {start: (x, y) for start, x, y in item["baselines"]}
        styles = item["fonts"]
        stops = [span[0] for span in styles]
        ends = [row[0] for row in rows[1:]] + [len(item["text"])]
        for (start, y, _, _), end in zip(rows, ends, strict=True):
            glyphs = [[item["text"][index], boxes[index], tuple(styles[bisect_right(stops, index) - 1][1:]),
                       baselines[start]]
                      for index in range(start, end) if index in boxes]
            if glyphs:
                lines.append((y, glyphs[0][1][0], glyphs))
    return [glyphs for _, _, glyphs in sorted(lines, key=lambda line: line[:2])]


def capture_page(response, working):
    if "native_frame" in response:
        return native_pixels(response), native_lines(response)
    pdf = preview_path(working.extension, response["edit_digest"], working.final_data, hangul_editor=True)
    with Image.open(response["image"]) as image:
        return image.convert("RGB"), embedded_text(pdf, response["page"], styled=True, tight=True)


def character_style(style):
    """Treat the order of adjacent, independent effect markers as immaterial."""
    style = deepcopy(style)
    effects = {HH + name for name in ("bold", "italic", "underline")}
    index = 0
    for is_effect, run in groupby(list(style), key=lambda child: child.tag in effects):
        nodes = list(run)
        end = index + len(nodes)
        if is_effect and len({node.tag for node in nodes}) == len(nodes):
            style[index:end] = sorted(nodes, key=lambda node: node.tag)
        index = end
    return property_signature(style)


def pixel_differences(before, after):
    delta = ImageChops.difference(before, after)
    rgb = sum(map(sum, delta.get_flattened_data()))
    old_mask, new_mask = ([min(pixel) < 185 for pixel in crop.get_flattened_data()]
                          for crop in (before, after))
    return (rgb, sum(a != b for a, b in zip(old_mask, new_mask, strict=True)),
            sum(a or b for a, b in zip(old_mask, new_mask, strict=True)))


def split_colored_ink(crop):
    red, green, blue = crop.split()
    chroma = ImageChops.lighter(ImageChops.difference(red, green), ImageChops.difference(green, blue))
    mask = chroma.point([0] + [255] * 255)
    white = Image.new("RGB", crop.size, "white")
    return Image.composite(crop, white, mask), Image.composite(white, crop, mask)


def wrapped_suffix_differences(before, after, roi, dx, dy):
    """Compare the fixture's colored glyphs and black underline at their raster origins."""
    def crop_at(y):
        left, top, right, bottom = roi
        return after.crop((left + dx, top + y, right + dx, bottom + y))

    old_glyphs, old_underline = split_colored_ink(before)
    nominal_y = round(dy)
    nominal_crop = crop_at(nominal_y)
    new_glyphs, new_underline = split_colored_ink(nominal_crop)
    _, nominal_mismatch, nominal_union = pixel_differences(old_glyphs, new_glyphs)
    alternate_y = floor(dy) if nominal_y == ceil(dy) else ceil(dy)
    if alternate_y == nominal_y or nominal_mismatch <= INK_MASK_LIMIT * nominal_union:
        return pixel_differences(before, nominal_crop), nominal_y

    # Skia samples the glyph baseline and draws the underline separately.
    # Snapping each frame's baseline can produce either adjacent integer
    # displacement. Require the alternate alignment to explain the glyph
    # coverage on its own. The underline stays on the layout-predicted grid.
    alternate_glyphs, _ = split_colored_ink(crop_at(alternate_y))
    glyph_delta = pixel_differences(old_glyphs, alternate_glyphs)
    _, alternate_mismatch, alternate_union = glyph_delta
    if alternate_mismatch >= INK_MASK_LIMIT * alternate_union:
        return pixel_differences(before, nominal_crop), nominal_y
    underline_delta = pixel_differences(old_underline, new_underline)
    return tuple(a + b for a, b in zip(glyph_delta, underline_delta, strict=True)), alternate_y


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

    def require_converter(self, *, current=False):
        if not os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER"):
            try:
                rhwp_command(require_current=current)
            except PreviewError as error:
                self.skipTest(str(error))

    def fixture_command(self, folder, *args):
        # This opt-in is for synthetic fixture creation and independent inspection,
        # as in test_layout_native_entrypoints. Product conversion keeps its sandbox.
        subprocess.run([os.environ["DOCVERS_NATIVE_HANGUL_QA_CONVERTER"], *args], cwd=folder,
                       env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"), check=True, timeout=30,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def blank_fixture(self):
        if not os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER"):
            return blank_hangul("hwpx")
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "blank.json").write_text('{"version":"1","blocks":[]}', encoding="utf-8")
            self.fixture_command(folder, "scaffold", "blank.json", "--format", "hwpx", "-o", "blank.hwpx")
            return (folder / "blank.hwpx").read_bytes()

    def hwp_fixture(self, data):
        if not os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER"):
            return convert_format("hwpx", "hwp", data)
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "source.hwpx").write_bytes(data)
            self.fixture_command(folder, "convert", "source.hwpx", "source.hwp", "--verify", "--verify-pages")
            return (folder / "source.hwp").read_bytes()

    def inspect_hwpx(self, path):
        if path.suffix == ".hwpx" or not os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER"):
            return hangul_xml(path)
        with TemporaryDirectory() as folder:
            output = Path(folder) / "inspection.hwpx"
            self.fixture_command(folder, "export-hwpx", str(path), str(output))
            return output.read_bytes()

    def test_upper_line_size_preserves_each_saved_character_property(self):
        self.require_converter(current=True)
        data, body = mixed_effects_sample(self.blank_fixture())

        def signatures(paragraphs):
            return [[(letter, character_style(style)) for letter, style in chars] for chars in paragraphs]

        for extension in ("hwp", "hwpx"):
            with self.subTest(format=extension), TemporaryDirectory() as directory, patch.object(
                store, "DATABASE", Path(directory) / "synthetic.sqlite3"
            ), closing(CanvasSession()) as canvas:
                store.initialize()
                store.set_desktop_review(False)
                folder = Path(directory)
                source = folder / f"mixed.{extension}"
                original = data if extension == "hwpx" else self.hwp_fixture(data)
                source.write_bytes(original)
                paragraphs = character_properties(source, read_hwpx=self.inspect_hwpx)
                self.assertEqual("".join(letter for letter, _ in paragraphs[1]), body)
                overlap = paragraphs[1][1][1]
                self.assertIsNotNone(overlap.find(HH + "bold"))
                self.assertIsNotNone(overlap.find(HH + "italic"))
                self.assertEqual(overlap.find(HH + "underline").get("type"), "BOTTOM")
                self.assertEqual(property_signature(paragraphs[1][8][1]), property_signature(paragraphs[1][9][1]))
                before = signatures(paragraphs)
                for index in range(6, 9):
                    letter, style = paragraphs[1][index]
                    resized = deepcopy(style)
                    resized.set("height", "7200")
                    paragraphs[1][index] = letter, resized
                expected = signatures(paragraphs)
                self.assertNotEqual(before, expected)

                doc = register(str(source), f"Mixed character effects {extension}")
                base = detail(doc, "main")["branch"]["head_id"]
                opened = canvas.open(doc, "main", base, 1)
                item = next(item for item in opened["objects"] if item["text"] == body)
                target = {"id": item["id"]}
                if os.environ.get("DOCVERS_REQUIRE_NATIVE_HANGUL") == "1":
                    self.assertIn("native_frame", opened, opened.get("native_fallback"))
                before_pixels = native_pixels(opened) if "native_frame" in opened else None

                def verify(target_properties, stage):
                    check = folder / f"{stage}.{extension}"
                    check.write_bytes(canvas.working.final_data())
                    self.assertEqual(signatures(character_properties(check, read_hwpx=self.inspect_hwpx)),
                                     target_properties)
                    print(f"{extension}: {stage} matched all {sum(map(len, target_properties))} character properties")

                result = canvas.page(number=1, operation="size", target=target, value=72, selection=[6, 9])
                self.assertEqual(result["hangul_selection"], [6, 9])
                verify(expected, "resized")
                edited = next(edited for edited in result["objects"] if edited["id"] == item["id"])
                if before_pixels:
                    resized_pixels = native_pixels(result)
                    self.check_moved_effect_pixels(extension, item, edited, before_pixels, resized_pixels)
                    if artifacts := os.environ.get("DOCVERS_QA_ARTIFACTS"):
                        before_pixels.save(Path(artifacts) / f"{extension}-effects-native-before.png")
                        resized_pixels.save(Path(artifacts) / f"{extension}-effects-native-after.png")
                elif not edited.get("glyph_boxes"):
                    self.assertEqual(edited["hangul_character_sizes"], [[0, 10.0], [6, 72.0], [9, 10.0]])

                undone = canvas.page(number=1, operation="undo")
                verify(before, "undo")
                if before_pixels:
                    self.assertEqual(native_pixels(undone).tobytes(), before_pixels.tobytes())
                redone = canvas.page(number=1, operation="redo")
                verify(expected, "redo")
                if before_pixels:
                    self.assertEqual(native_pixels(redone).tobytes(), resized_pixels.tobytes())
                version = canvas.save("Synthetic mixed character effects", 1)
                exported = folder / f"saved.{extension}"
                save_file(doc, version["id"], str(exported), extension, overwrite=False)
                imported = register(str(exported), f"Reopened mixed effects {extension}")
                head = detail(imported, "main")["branch"]["head_id"]
                reopened = canvas.open(imported, "main", head, 1)
                verify(expected, "reopened")
                if before_pixels:
                    self.assertEqual(native_pixels(reopened).tobytes(), resized_pixels.tobytes())
                self.assertEqual(source.read_bytes(), original)

    def check_moved_effect_pixels(self, extension, original, edited, before, after):
        text = original["text"]
        self.assertEqual(edited["text"], text)
        wrapped = text.index("이동") + 1
        newline = text.index("\n")
        old_boxes, new_boxes = (dict(item["glyph_boxes"]) for item in (original, edited))
        old_lines, new_lines = (dict((start, y) for start, _, y in item["baselines"])
                                for item in (original, edited))
        self.assertEqual(list(old_lines), [0, newline + 1])
        self.assertEqual(list(new_lines), [0, wrapped, newline + 1])
        width, height = before.size
        self.assertEqual(before.size, after.size)

        for label, first, last, left_padding, max_rgb_error in (
            ("same-line prefix", 0, 3, 4, .35),
            ("wrapped suffix", wrapped, newline, 0, .20),
            ("following line", newline + 1, len(text), 4, .20),
        ):
            with self.subTest(format=extension, region=label):
                def baseline(lines):
                    starts = list(lines)
                    return lines[starts[bisect_right(starts, first) - 1]]

                indices = [i for i in range(first, last) if not text[i].isspace()]
                for glyph_boxes in (old_boxes, new_boxes):
                    self.assertEqual([i for i in range(first, last) if i in glyph_boxes], indices)
                dx = (new_boxes[first][0] - old_boxes[first][0]) * width
                old_baseline, new_baseline = map(baseline, (old_lines, new_lines))
                dy = (new_baseline - old_baseline) * height
                self.assertGreater(dy, 1)
                boxes = [old_boxes[i] for i in indices]
                for i in indices:
                    for edge in (0, 2):
                        self.assertAlmostEqual((new_boxes[i][edge] - old_boxes[i][edge]) * width,
                                               dx, delta=.2)
                    if first:
                        for edge in (1, 3):
                            self.assertAlmostEqual((new_boxes[i][edge] - old_boxes[i][edge]) * height,
                                                   dy, delta=.2)
                roi = (round(boxes[0][0] * width) - left_padding,
                       round(min(box[1] for box in boxes) * height) - 4,
                       round(boxes[-1][2] * width) + 4,
                       round(max(box[3] for box in boxes) * height) + 4)
                moved = tuple(value + round(dx if edge % 2 == 0 else dy) for edge, value in enumerate(roi))
                old_crop, new_crop = before.crop(roi), after.crop(moved)
                old_ink = sum(765 - sum(rgb) for rgb in old_crop.get_flattened_data())
                rgb, mask_delta, mask_union = pixel_differences(old_crop, new_crop)
                registration = ""
                if label == "wrapped suffix":
                    raw_rgb = rgb
                    (rgb, mask_delta, mask_union), glyph_y = wrapped_suffix_differences(
                        old_crop, after, roi, round(dx), dy,
                    )
                    registration = (f" baseline y={old_baseline * height:.2f}->{new_baseline * height:.2f},"
                                    f" nominal crop={roi} -> {moved}, glyph dy={glyph_y}, underline dy={round(dy)},"
                                    f" nominal RGB/ink={raw_rgb / old_ink:.6f},")
                rgb_error = rgb / old_ink
                mask_error = mask_delta / mask_union
                print(f"{extension}: {label} translation=({dx:.2f},{dy:.2f}){registration}"
                      f" RGB/ink difference={rgb_error:.6f}, mask difference={mask_error:.6f}")
                self.assertLess(rgb_error, max_rgb_error)
                self.assertLess(mask_error, INK_MASK_LIMIT)
                # The continuous underline must survive independently of the letter pixels.
                def underline(crop):
                    pixels = crop.load()
                    return max(
                        (sum(1 for _ in run), y)
                        for y in range(crop.height)
                        for ink, run in groupby(min(pixels[x, y]) < 160 for x in range(crop.width))
                        if ink
                    )

                old_underline, old_row = underline(old_crop)
                new_underline, new_row = underline(new_crop)
                self.assertGreater(old_underline, 30)
                self.assertAlmostEqual(old_underline, new_underline, delta=1)
                self.assertAlmostEqual(old_row, new_row, delta=1)

    def test_rendered_later_line_size_and_reopened_version(self):
        self.require_converter()
        selection_text = "대상 B34"
        blank = self.blank_fixture()
        for wrapped, separator in ((True, " "), (False, "\n")):
            prefix = "윗줄 A12 " * (12 if wrapped else 2)
            body = prefix.rstrip() + separator + selection_text + " / 뒤 C56"
            hwpx = rendered_sample(blank, body)
            for extension in ("hwp", "hwpx"):
                original = self.hwp_fixture(hwpx) if extension == "hwp" else hwpx
                for size in (30, 7):
                    label = f"{extension}-{'wrap' if wrapped else 'break'}-{size}"
                    with self.subTest(case=label), TemporaryDirectory() as directory, patch.object(
                        store, "DATABASE", Path(directory) / "synthetic.sqlite3"
                    ), closing(CanvasSession()) as canvas:
                        store.initialize()
                        store.set_desktop_review(False)
                        folder = Path(directory)
                        path = folder / f"source.{extension}"
                        path.write_bytes(original)
                        doc = register(str(path), label)
                        base = detail(doc, "main")["branch"]["head_id"]

                        opened = canvas.open(doc, "main", base, 1)
                        target = next((item for item in opened["objects"] if item["text"] == body), None)
                        self.assertIsNotNone(target, [item["text"] for item in opened["objects"]])
                        before, lines = capture_page(opened, canvas.working)
                        start = body.index(selection_text)
                        end = start + len(selection_text)

                        def line_text(line):
                            return "".join(glyph[0] for glyph in line if not glyph[0].isspace())

                        visible_selection = selection_text.replace(" ", "")

                        original_chars = characters(self.inspect_hwpx(path))
                        absolute = len("보호 R78") + start
                        self.assertEqual("".join(char[0] for char in original_chars[absolute:absolute + end - start]),
                                         selection_text)
                        expected = original_chars.copy()
                        for i in range(absolute, absolute + end - start):
                            char, _, color, fonts, bold = expected[i]
                            expected[i] = char, str(size * 100), color, fonts, bold

                        selected_lines = [i for i, line in enumerate(lines) if visible_selection in line_text(line)]
                        self.assertEqual(selected_lines, [2], list(map(line_text, lines)))
                        selected_line, = selected_lines
                        protected = [glyph[1] for line in lines[:selected_line] for glyph in line]
                        region = [glyph[1] for glyph in lines[selected_line]]

                        def check(response, stage, changed=True):
                            after, current = capture_page(response, canvas.working)
                            if (artifacts := os.environ.get("DOCVERS_QA_ARTIFACTS")) and stage in ("bridge", "reopened"):
                                before.save(Path(artifacts) / f"{label}-before.png")
                                after.save(Path(artifacts) / f"{label}-{stage}.png")
                            geometry_error = None if current[:selected_line] == lines[:selected_line] else (
                                "Protected text, page coordinates or baselines changed"
                            )
                            count, target_count, report = pixel_checkpoint(
                                label, before, after, protected, region, stage,
                                target_changed=changed, geometry_error=geometry_error,
                            )
                            self.assertEqual(count, 0, report)
                            self.assertIsNone(geometry_error, report)
                            self.assertEqual(target_count > 0, changed, report)
                            current_file = folder / f"verification.{extension}"
                            current_file.write_bytes(canvas.working.final_data())
                            self.assertEqual(characters(self.inspect_hwpx(current_file)), expected if changed else original_chars)
                            if changed:
                                rendered = next(line for line in current if visible_selection in line_text(line))
                                offset = line_text(rendered).index(visible_selection)
                                visible = [glyph for glyph in rendered if not glyph[0].isspace()]
                                self.assertEqual({glyph[2][1] for glyph in
                                                  visible[offset:offset + len(visible_selection)]}, {size})

                        response = canvas.page(number=1, text_edit={"target": {"id": target["id"]},
                                               "text": body, "sizes": [[start, end, size]]})
                        check(response, "bridge")
                        check(canvas.page(number=1, operation="undo"), "undo", False)
                        check(canvas.page(number=1, operation="redo"), "redo")
                        saved = canvas.save(label, 1)
                        reopened = folder / f"reopened.{extension}"
                        save_file(doc, saved["id"], str(reopened), extension, overwrite=False)
                        imported = register(str(reopened), f"Reopened {label}")
                        head = detail(imported, "main")["branch"]["head_id"]
                        check(canvas.open(imported, "main", head, 1), "reopened")
                        self.assertEqual(canvas.extension, extension)
                        base_export = folder / f"base.{extension}"
                        save_file(doc, base, str(base_export), extension, overwrite=False)
                        self.assertEqual(base_export.read_bytes(), original)

    def test_hwp_later_line_growth_can_reflow_following_pages(self):
        self.require_converter()
        body = "윗줄 A12\n대상 B34 / 뒤 C56"
        original = self.hwp_fixture(rendered_sample(self.blank_fixture(), body, page_height=23500))
        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), closing(CanvasSession()) as canvas:
            store.initialize()
            path = Path(directory) / "boundary.hwp"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic Hangul page boundary")
            base = detail(doc, "main")["branch"]["head_id"]
            initial = canvas.open(doc, "main", base, 1)
            target = next(item for item in initial["objects"] if item["text"] == body)

            before, lines = capture_page(initial, canvas.working)
            result = canvas.page(number=1, text_edit={
                "target": {"id": target["id"]}, "text": body, "sizes": [[7, 13, 30]],
            })
            after, current = capture_page(result, canvas.working)
            self.assertEqual((initial["count"], result["count"]), (2, 3))
            self.assertEqual(current, lines[:2])
            protected = [glyph[1] for line in lines[:2] for glyph in line]
            affected = [glyph[1] for glyph in lines[2]]
            count, moved, report = pixel_checkpoint("hwp", before, after, protected, affected, "page-reflow")
            self.assertEqual(count, 0, report)
            self.assertGreater(moved, 0, report)
            suffix = canvas.page(number=3)
            self.assertTrue(any(item["text"] == "후속 S90" for item in suffix["objects"]))

    def test_size_on_later_part_of_same_line(self):
        self.check_range("size", "   ")

    def test_size_on_other_line(self):
        self.check_range("size", "\n")

    def test_color_on_later_part_of_same_line(self):
        self.check_range("color", "   ")

    def test_color_on_other_line(self):
        self.check_range("color", "\n")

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
        ), closing(CanvasSession()) as canvas:
            store.initialize()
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
