"""Synthetic HWPX text and formatting inspection shared by product regressions."""

import io
from zipfile import ZipFile

from lxml import etree

from desktop.hangul_format import HANGUL, HEADER, HH, format_paragraph, set_text_with_breaks, text_with_breaks
from editing import open_package, parse_part, rewrite_package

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
