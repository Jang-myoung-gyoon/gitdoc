"""Check Hangul character ranges and protected glyphs through desktop rendering."""

from contextlib import closing
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from PIL import Image

from blank_documents import blank_hangul
from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.exporting import convert_format
from desktop.hangul_format import HANGUL, HEADER, HH, formatting_catalog, set_text_with_breaks, text_with_breaks
from desktop.paged_editor import PagedEditor, hangul_xml, hwp_id, hwp_paragraphs
from editing import open_package, parse_part, rewrite_package
from page_text import embedded_text
from preview import PreviewError, preview_path, rhwp_command
from text_pixel_checkpoint import pixel_checkpoint
import store


SECTION = "Contents/section0.xml"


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


class HangulRangePreservationTests(unittest.TestCase):
    def test_rendered_later_line_size_and_reopened_version(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        selection_text = "대상 B34"
        blank = blank_hangul("hwpx")
        for wrapped, separator in ((True, " "), (False, "\n")):
            prefix = "윗줄 A12 " * (12 if wrapped else 2)
            body = prefix.rstrip() + separator + selection_text + " / 뒤 C56"
            hwpx = rendered_sample(blank, body)
            for extension in ("hwp", "hwpx"):
                original = convert_format("hwpx", "hwp", hwpx) if extension == "hwp" else hwpx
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

                        def capture(response):
                            pdf = preview_path(extension, response["edit_digest"],
                                               lambda: canvas.working.data, hangul_editor=True)
                            with Image.open(response["image"]) as image:
                                return image.convert("RGB"), embedded_text(pdf, 1, styled=True, tight=True)

                        opened = canvas.open(doc, "main", base, 1)
                        target = next((item for item in opened["objects"] if item["text"] == body), None)
                        self.assertIsNotNone(target, [item["text"] for item in opened["objects"]])
                        before, lines = capture(opened)
                        start = body.index(selection_text)
                        end = start + len(selection_text)

                        def line_text(line):
                            return "".join(glyph[0] for glyph in line)

                        original_chars = characters(hangul_xml(path))
                        absolute = len("보호 R78") + start
                        self.assertEqual("".join(char[0] for char in original_chars[absolute:absolute + end - start]),
                                         selection_text)
                        expected = original_chars.copy()
                        for i in range(absolute, absolute + end - start):
                            char, _, color, fonts, bold = expected[i]
                            expected[i] = char, str(size * 100), color, fonts, bold

                        selected_line = next(i for i, line in enumerate(lines) if selection_text in line_text(line))
                        self.assertEqual(selected_line, 2, list(map(line_text, lines)))
                        protected = [glyph[1] for line in lines[:selected_line] for glyph in line]
                        region = [glyph[1] for glyph in lines[selected_line]]

                        def check(response, stage, changed=True):
                            after, current = capture(response)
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
                            current_file.write_bytes(canvas.working.data)
                            self.assertEqual(characters(hangul_xml(current_file)), expected if changed else original_chars)
                            if changed:
                                rendered = next(line for line in current if selection_text in line_text(line))
                                offset = line_text(rendered).index(selection_text)
                                self.assertEqual({glyph[2][1] for glyph in rendered[offset:offset + len(selection_text)]
                                                  if not glyph[0].isspace()}, {size})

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
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        body = "윗줄 A12\n대상 B34 / 뒤 C56"
        original = convert_format("hwpx", "hwp", rendered_sample(blank_hangul("hwpx"), body, page_height=23500))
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

            def capture(response):
                pdf = preview_path("hwp", response["edit_digest"], lambda: canvas.working.data, hangul_editor=True)
                with Image.open(response["image"]) as image:
                    return image.convert("RGB"), embedded_text(pdf, 1, styled=True, tight=True)

            before, lines = capture(initial)
            result = canvas.page(number=1, text_edit={
                "target": {"id": target["id"]}, "text": body, "sizes": [[7, 13, 30]],
            })
            after, current = capture(result)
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
        ), patch.object(PagedEditor, "render", autospec=True, side_effect=capture), closing(CanvasSession()) as canvas:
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
