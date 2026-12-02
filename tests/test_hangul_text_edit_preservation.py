"""Exercise HWPX character ranges without a renderer-dependent object map."""

from contextlib import closing
import io
import unittest
from zipfile import ZipFile

from lxml import etree

from desktop.hangul_format import HANGUL, HEADER, HH, set_text_with_breaks, text_with_breaks
from desktop.paged_editor import PagedEditor, hwp_id
from editing import open_package, parse_part


SECTION = "Contents/section0.xml"


def hwpx_sample(separator):
    """Build the two XML parts read by the formatter, using synthetic runs."""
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
        expected = characters(original)
        value = f"기준 A12{separator}대상 B34 / C56"
        self.assertEqual("".join(char for char, *_ in expected), value)
        start = value.index("B34")
        end = start + len("B34")
        identity = hwp_id(0, 0)
        target = {"id": identity}

        with closing(PagedEditor("hwpx", original)) as editor:
            # Use the same source object and capability fields that render() populates.
            editor.page_objects = [dict(target, text=value, hangul_format=True)]
            editor.texts = {(0, 0): value}
            if operation == "size":
                draft = {"target": target, "text": value, "sizes": [[start, end, 27]]}
                changed = editor.apply(original, None, draft, None, None)
            else:
                changed = editor.apply(original, "color", None, target, "C53140", [start, end])
        for index in range(start, end):
            char, size, color, fonts, bold = expected[index]
            expected[index] = (char, "2700" if operation == "size" else size,
                               "#C53140" if operation == "color" else color, fonts, bold)
        self.assertEqual(characters(changed), expected)
