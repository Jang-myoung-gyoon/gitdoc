"""Check Hangul character ranges and protected glyphs through desktop rendering."""

from bisect import bisect_right
from contextlib import closing
from copy import deepcopy
from itertools import groupby
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from blank_documents import blank_hangul
from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.exporting import convert_format
from desktop.hangul_format import HANGUL, HEADER, HH, property_signature, text_with_breaks
from desktop.paged_editor import hangul_xml
from editing import open_package, parse_part
from page_text import embedded_text
from preview import PreviewError, preview_path, rhwp_command
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.hwpx_ranges import SECTION, characters, mixed_effects_sample, rendered_sample
from qa.engine_contracts.text_pixel_checkpoint import (
    INK_MASK_LIMIT, native_pixels, pixel_checkpoint, pixel_differences, wrapped_suffix_differences,
)
import store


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


class HangulRangePreservationTests(unittest.TestCase):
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
            ), closing(CanvasSession()) as canvas, document_repository():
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
                    ), closing(CanvasSession()) as canvas, document_repository():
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
        ), closing(CanvasSession()) as canvas, document_repository():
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
