"""Check HWPX character ranges at each desktop bridge render checkpoint."""

from contextlib import closing
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.hangul_format import HANGUL, HEADER, HH, formatting_catalog, set_text_with_breaks, text_with_breaks
from desktop.paged_editor import PagedEditor, hwp_id, hwp_paragraphs
from editing import open_package, parse_part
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
        style = styles[run.get("charPrIDRef")]
        props = (style.get("height"), style.get("textColor"), dict(style.find(HH + "fontRef").attrib),
                 style.find(HH + "bold") is not None)
        result.extend((char, *props) for char in text_with_breaks(run.find(HANGUL + "t")))
    return result


class HangulRangePreservationTests(unittest.TestCase):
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
