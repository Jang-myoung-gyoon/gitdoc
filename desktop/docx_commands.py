"""Native DOCX commands for the desktop canvas."""

import io
import re
from copy import deepcopy
from pathlib import Path

from lxml import etree
from PIL import Image, UnidentifiedImageError

from desktop.document_objects import DRAWING, DRAWING_WORD, word, word_body_tables
from desktop.shape_editor import A, WPS, shapes_in
from editing import (
    WORD, XML_SPACE, docx_paragraph_runs, office_blocks, office_parts, office_run_text, open_package,
    parse_part, rewrite_package, split_selected_word_runs,
    tracked_docx_body, valid_text,
)

W = f"{{{WORD}}}"
PART = "word/document.xml"
BREAK_TARGET = "줄바꿈을 적용할 편집 가능한 DOCX 본문 또는 표 셀의 일반 텍스트 문단을 선택하세요."
PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
RELS_PART = "word/_rels/document.xml.rels"
TYPES_PART = "[Content_Types].xml"

P_ORDER = ("pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers "
           "pBdr shd tabs suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE "
           "autoSpaceDN bidi adjustRightInd snapToGrid spacing ind contextualSpacing mirrorIndents "
           "suppressOverlap jc textDirection textAlignment textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange")
R_ORDER = ("rStyle rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint "
           "noProof snapToGrid vanish webHidden color spacing w kern position sz szCs highlight u effect "
           "bdr shd fitText vertAlign rtl cs em lang eastAsianLayout specVanish oMath rPrChange")
SECTION_ORDER = ("headerReference footerReference footnotePr endnotePr type pgSz pgMar paperSrc pgBorders "
                 "lnNumType pgNumType cols formProt vAlign noEndnote titlePg textDirection bidi rtlGutter "
                 "docGrid printerSettings sectPrChange")
ROW_ORDER = ("cnfStyle divId gridBefore gridAfter wBefore wAfter cantSplit trHeight tblHeader "
             "tblCellSpacing jc hidden ins del trPrChange")
CHARACTER = {
    "strike": ("strike", "1"), "no_strike": ("strike", "0"),
    "highlight": ("highlight", "yellow"), "no_highlight": ("highlight", "none"),
    "superscript": ("vertAlign", "superscript"), "subscript": ("vertAlign", "subscript"),
    "baseline": ("vertAlign", "baseline"),
}
FLOW = {
    "keep_next": ("keepNext", "1"), "release_next": ("keepNext", "0"),
    "keep_lines": ("keepLines", "1"), "release_lines": ("keepLines", "0"),
    "widow_control": ("widowControl", "1"), "no_widow_control": ("widowControl", "0"),
}
SPACING = {"single": "240", "one_and_half": "360", "double": "480"}
STYLES = {"normal": "Normal", "heading1": "Heading1", "heading2": "Heading2"}
PARAGRAPH = {"first_line_indent", "no_first_line_indent", "shading", "no_shading", "bottom_border", "no_bottom_border"}
LIST = {"bullet_list", "numbered_list", "restart_numbered_list", "remove_list"}
PAGE = {"portrait", "landscape", "a4", "letter", "normal_margins", "narrow_margins", "one_column", "two_columns"}
INLINE = {"page_break", "column_break", "page_number", "page_count", "merge_field", "image", "footnote", "endnote"}
TABLE = {"append_row", "repeat_header", "no_repeat_header", "allow_row_split", "prevent_row_split", "table_description"}
SHAPE = {"shape_fill", "shape_outline"}


def property_node(parent, name, order=""):
    nodes = parent.findall(W + name)
    if len(nodes) > 1:
        raise ValueError("중복된 DOCX 속성이 있는 위치는 편집할 수 없습니다.")
    if nodes:
        return nodes[0]
    item = etree.Element(W + name)
    if order:
        names = order.split()
        later = {W + key for key in names[names.index(name) + 1:]}
        index = next((i for i, child in enumerate(parent) if child.tag in later), len(parent))
    else:
        index = 0
    parent.insert(index, item)
    return item


def choose_block(archive, identity, blank, *, desktop=False):
    block = next((item for item in office_blocks(archive, "docx", include_empty="stable" if desktop else False)
                  if item[0] == identity), None)
    if block is None and blank:
        block = blank(archive)
    if block is None or block[0] != identity or block[2] != PART:
        raise ValueError("편집할 DOCX 본문을 다시 선택하세요.")
    paragraph = block[-2]
    body = block[3].find(W + "body")
    if body is None or any(node.tag not in {W + name for name in ("body", "tbl", "tr", "tc")}
                           for node in paragraph.iterancestors() if node is not block[3]):
        raise ValueError("이 DOCX 문단의 구조에서는 명령을 적용할 수 없습니다.")
    props = paragraph.find(W + "pPr")
    if props is not None and props.find(W + "pPrChange") is not None:
        raise ValueError("변경 추적이 있는 문단 서식을 먼저 검토하세요.")
    return block[3], paragraph


def paragraph_ordinal(root, paragraph):
    return next(index for index, node in enumerate(root.iter(W + "p")) if node is paragraph)


def break_target(data, ordinal):
    with open_package(data) as archive:
        target = None
        for identity, _, path, root, _, paragraph, _ in office_blocks(archive, "docx", include_empty="stable"):
            if path != PART:
                break
            if target is None:
                target = next(node for index, node in enumerate(root.iter(W + "p")) if index == ordinal)
            if paragraph is target:
                return identity
    raise ValueError(BREAK_TARGET)


def break_ordinal(data, identity):
    with open_package(data) as archive:
        require_docx_formatting(archive, writing=True)
        root, paragraph = choose_block(archive, identity, None, desktop=True)
        if docx_paragraph_runs(paragraph) is None:
            raise ValueError(BREAK_TARGET)
        return paragraph_ordinal(root, paragraph)


def insert_text_break(data, ordinal, selection, *, soft):
    with open_package(data) as archive:
        root, _ = tracked_docx_body(archive)
        paragraph = next(node for index, node in enumerate(root.iter(W + "p")) if index == ordinal)
        nodes = docx_paragraph_runs(paragraph)
        if nodes is None:
            raise ValueError(BREAK_TARGET)
        runs = [node for node in nodes if office_run_text(node)]
        start, end = range_at(selection, runs)
        length = sum(len(office_run_text(node)) for node in runs)
        inherited = paragraph.find(W + "r")
        offset = 0
        for node in runs:
            inherited = node.getparent()
            offset += len(office_run_text(node))
            if offset >= start:
                break
        formatting = inherited.find(W + "rPr") if inherited is not None else None

        if end < length:
            runs, following = split_selected_word_runs(W, runs, (end, length))
            right_run = following[0].getparent()
        else:
            right_run = None
        if start < end:
            _, removed = split_selected_word_runs(W, runs, (start, end))
            for content in removed:
                run = content.getparent()
                run.remove(content)
                if all(child.tag == W + "rPr" for child in run):
                    paragraph.remove(run)
        if soft:
            line = etree.Element(W + "r")
            if formatting is not None:
                line.append(deepcopy(formatting))
            word(line, "br")
            if right_run is None:
                paragraph.append(line)
            else:
                right_run.addprevious(line)
        else:
            trailing = etree.Element(W + "p")
            paragraph.addnext(trailing)
            if (props := paragraph.find(W + "pPr")) is not None:
                copied = deepcopy(props)
                trailing.append(copied)
                if (section := props.find(W + "sectPr")) is not None:
                    props.remove(section)
                if (page_break := copied.find(W + "pageBreakBefore")) is not None:
                    copied.remove(page_break)
            if right_run is not None:
                trailing.extend(list(paragraph[paragraph.index(right_run):]))
            for part in (paragraph, trailing):
                if formatting is not None and not part.findall(W + "r"):
                    run = word(part, "r")
                    run.append(deepcopy(formatting))
                    word(run, "t")
        return rewrite_package(archive, {PART: root})


def related_part(archive, relation):
    if RELS_PART not in archive.namelist():
        return None
    rels = parse_part(archive, RELS_PART)
    targets = [node.get("Target", "") for node in rels.findall(PACKAGE_REL + "Relationship")
               if node.get("Type") == REL[1:-1] + "/" + relation and node.get("TargetMode", "Internal") == "Internal"]
    if len(targets) != 1:
        return None
    target = targets[0]
    if re.fullmatch(r"(?:/word/)?[\w.-]+\.xml", target):
        return target.removeprefix("/") if target.startswith("/") else "word/" + target
    return None


def change_paragraph(archive, paragraph, command):
    props = property_node(paragraph, "pPr")
    if command in FLOW:
        name, value = FLOW[command]
        property_node(props, name, P_ORDER).set(W + "val", value)
    elif command in SPACING:
        spacing = property_node(props, "spacing", P_ORDER)
        spacing.set(W + "line", SPACING[command])
        spacing.set(W + "lineRule", "auto")
    elif command in STYLES:
        style_id = STYLES[command]
        path = related_part(archive, "styles")
        if path not in archive.namelist() or not any(
            item.get(W + "styleId") == style_id and item.get(W + "type") == "paragraph"
            for item in parse_part(archive, path).findall(W + "style")
        ):
            raise ValueError("이 문서에 해당 문단 스타일이 정의되어 있지 않습니다.")
        property_node(props, "pStyle", P_ORDER).set(W + "val", style_id)
    elif command in ("first_line_indent", "no_first_line_indent"):
        indent = property_node(props, "ind", P_ORDER)
        for name in ("hanging", "hangingChars", "firstLineChars"):
            indent.attrib.pop(W + name, None)
        indent.set(W + "firstLine", "360" if command == "first_line_indent" else "0")
    elif command in ("shading", "no_shading"):
        shade = property_node(props, "shd", P_ORDER)
        shade.attrib.clear()
        shade.set(W + "val", "clear" if command == "shading" else "nil")
        if command == "shading":
            shade.set(W + "fill", "E8EFF7")
    else:
        borders = property_node(props, "pBdr", P_ORDER)
        border = property_node(borders, "bottom", "top left bottom right between bar")
        border.attrib.clear()
        border.set(W + "val", "single" if command == "bottom_border" else "nil")
        if command == "bottom_border":
            for key, value in (("sz", "4"), ("space", "2"), ("color", "auto")):
                border.set(W + key, value)


def plain_runs(paragraph):
    runs = []
    for child in paragraph:
        if child.tag == W + "pPr":
            continue
        if child.tag != W + "r" or any(node.tag not in (W + "rPr", W + "t") for node in child):
            raise ValueError("필드, 변경 추적, 링크 또는 개체가 없는 일반 텍스트 문단을 선택하세요.")
        texts = child.findall(W + "t")
        props = child.find(W + "rPr")
        if len(texts) > 1 or props is not None and props.find(W + "rPrChange") is not None:
            raise ValueError("이 DOCX 글자 범위의 구조에서는 명령을 적용할 수 없습니다.")
        if texts and texts[0].text:
            runs.append(texts[0])
    return runs


def range_at(selection, runs):
    if (not isinstance(selection, list) or len(selection) != 2
            or any(type(offset) is not int for offset in selection)
                or not 0 <= selection[0] <= selection[1] <= sum(len(office_run_text(node)) for node in runs)):
        raise ValueError("DOCX 문단의 글자 범위 또는 커서를 다시 선택하세요.")
    return selection


def change_characters(paragraph, selection, command):
    runs = plain_runs(paragraph)
    start, end = range_at(selection, runs)
    if start == end:
        raise ValueError("서식을 적용할 글자를 먼저 선택하세요.")
    name, value = CHARACTER[command]
    _, selected = split_selected_word_runs(W, runs, (start, end))
    for node in selected:
        props = property_node(node.getparent(), "rPr")
        property_node(props, name, R_ORDER).set(W + "val", value)
        if name == "strike" and (double := props.find(W + "dstrike")) is not None:
            double.set(W + "val", "0")


def next_number(nodes, attribute, initial):
    used = {int(value) for node in nodes if (value := node.get(W + attribute, "")).isascii()
            and value.isdecimal() and len(value) <= 10}
    number = initial
    while number in used:
        number += 1
    return str(number)


def relationship_root(archive):
    root = (parse_part(archive, RELS_PART) if RELS_PART in archive.namelist()
            else etree.Element(PACKAGE_REL + "Relationships", nsmap={None: PACKAGE_REL[1:-1]}))
    if root.tag != PACKAGE_REL + "Relationships":
        raise ValueError("DOCX 본문 관계를 확인할 수 없습니다.")
    return root


def related_xml(archive, relation):
    path = related_part(archive, relation)
    if path is not None:
        if path not in archive.namelist():
            raise ValueError("DOCX의 관련 구성 요소를 찾을 수 없습니다.")
        root = parse_part(archive, path)
        if root.tag != W + relation:
            raise ValueError("DOCX의 관련 구성 요소를 읽을 수 없습니다.")
        return root, {path: root}
    path = f"word/{relation}.xml"
    rels = relationship_root(archive)
    types = parse_part(archive, TYPES_PART)
    if (path in {part.casefold() for part in archive.namelist()}
            or any(node.get("Type") == REL[1:-1] + "/" + relation for node in rels)
            or any(node.get("PartName", "").casefold() == "/" + path for node in types)):
        raise ValueError("DOCX의 관련 구성 요소 관계를 확인할 수 없습니다.")
    used = {item.get("Id") for item in rels}
    number = 1
    while f"rIdGitDoc{relation}{number}" in used:
        number += 1
    etree.SubElement(rels, PACKAGE_REL + "Relationship", Id=f"rIdGitDoc{relation}{number}",
                     Type=REL[1:-1] + "/" + relation, Target=f"{relation}.xml")
    etree.SubElement(types, TYPES + "Override", PartName="/" + path,
                     ContentType=f"application/vnd.openxmlformats-officedocument.wordprocessingml.{relation}+xml")
    root = etree.Element(W + relation, nsmap={"w": WORD})
    return root, {path: root, RELS_PART: rels, TYPES_PART: types}


def note_reference(archive, kind, value):
    if not isinstance(value, str) or not (text := valid_text(value.strip(), 500)):
        raise ValueError("각주 또는 미주 내용을 한 줄, 1~500자로 입력하세요.")
    part, parts = related_xml(archive, kind + "s")
    if not len(part):
        for number, separator in ((-1, "separator"), (0, "continuationSeparator")):
            note = word(part, kind, id=number, type=separator)
            word(word(word(note, "p"), "r"), separator)
    identifier = next_number(part.findall(W + kind), "id", 1)
    paragraph = word(word(part, kind, id=identifier), "p")
    reference = word(paragraph, "r")
    word(word(reference, "rPr"), "vertAlign", val="superscript")
    word(reference, kind + "Ref")
    content = word(word(paragraph, "r"), "t")
    content.set(XML_SPACE, "preserve")
    content.text = " " + text
    run = etree.Element(W + "r")
    word(word(run, "rPr"), "vertAlign", val="superscript")
    word(run, kind + "Reference", id=identifier)
    return run, parts


def change_list(archive, paragraph, command):
    props = property_node(paragraph, "pPr")
    num_props = property_node(props, "numPr", P_ORDER)
    if any(child.tag not in (W + "ilvl", W + "numId") for child in num_props):
        raise ValueError("변경 추적이 없는 목록 문단을 선택하세요.")
    num_id = property_node(num_props, "numId", "ilvl numId")
    if command == "remove_list":
        num_id.set(W + "val", "0")
        return {}
    if props.find(W + "ind") is not None and props.find(W + "ind").get(W + "hangingChars") is not None:
        raise ValueError("글자 단위 내어쓰기가 없는 문단을 선택하세요.")
    property_node(num_props, "ilvl", "ilvl numId").set(W + "val", "0")
    numbering, parts = related_xml(archive, "numbering")
    fmt = "bullet" if command == "bullet_list" else "decimal"
    marker = "•" if fmt == "bullet" else "%1."
    name = "GitDoc " + fmt
    abstract_nodes = numbering.findall(W + "abstractNum")
    abstract = next((item for item in abstract_nodes if item.find(f"{W}name[@{W}val='{name}']") is not None
                     and len(item.findall(W + "lvl")) == 1
                     and item.find(f"{W}lvl/{W}numFmt[@{W}val='{fmt}']") is not None
                     and item.find(f"{W}lvl/{W}lvlText[@{W}val='{marker}']") is not None), None)
    if abstract is None:
        identifier = next_number(abstract_nodes, "abstractNumId", 0)
        abstract = etree.Element(W + "abstractNum", {W + "abstractNumId": identifier})
        following = next((node for node in numbering if node.tag in (W + "num", W + "numIdMacAtCleanup")), None)
        numbering.insert(numbering.index(following) if following is not None else len(numbering), abstract)
        word(abstract, "multiLevelType", val="singleLevel")
        word(abstract, "name", val=name)
        level = word(abstract, "lvl", ilvl=0)
        word(level, "start", val=1)
        word(level, "numFmt", val=fmt)
        word(level, "lvlText", val=marker)
        word(level, "lvlJc", val="left")
        layout = word(level, "pPr")
        word(word(layout, "tabs"), "tab", val="num", pos=720)
        word(layout, "ind", left=720, hanging=360)
    identifier = abstract.get(W + "abstractNumId")
    instances = numbering.findall(W + "num")
    adjacent_ids = {num_id.get(W + "val")}
    previous = paragraph.getprevious()
    if previous is not None and previous.tag == W + "p":
        adjacent = previous.find(f"{W}pPr/{W}numPr/{W}numId")
        if adjacent is not None:
            adjacent_ids.add(adjacent.get(W + "val"))
    instance = next((item for item in instances if item.get(W + "numId") in adjacent_ids
                     and (reference := item.find(W + "abstractNumId")) is not None
                     and reference.get(W + "val") == identifier
                     and item.find(W + "lvlOverride") is None), None)
    if command == "restart_numbered_list" or instance is None:
        instance = etree.Element(W + "num", {W + "numId": next_number(instances, "numId", 1)})
        cleanup = numbering.find(W + "numIdMacAtCleanup")
        numbering.insert(numbering.index(cleanup) if cleanup is not None else len(numbering), instance)
        word(instance, "abstractNumId", val=identifier)
    num_id.set(W + "val", instance.get(W + "numId"))
    return parts


def section_properties(root, paragraph):
    body = root.find(W + "body")
    boundaries = [node for node in body if node.tag == W + "p"
                  and node.find(f"{W}pPr/{W}sectPr") is not None]
    for node in body.iter(W + "sectPr"):
        props = node.getparent()
        if props.tag == W + "pPr" and props.getparent() not in boundaries:
            raise ValueError("중첩된 구역이 있는 DOCX의 페이지 설정은 편집할 수 없습니다.")
    if paragraph is None and boundaries:
        raise ValueError("편집할 구역의 본문 문단을 선택하세요.")
    if paragraph is not None:
        anchor = next(node for node in (paragraph, *paragraph.iterancestors()) if node.getparent() is body)
        for boundary in boundaries:
            if body.index(boundary) >= body.index(anchor):
                return boundary.find(f"{W}pPr/{W}sectPr")
    return body.find(W + "sectPr")


def change_page(root, paragraph, command):
    section = section_properties(root, paragraph)
    if section is None or section.find(W + "sectPrChange") is not None:
        raise ValueError("이 DOCX 구역의 페이지 설정을 편집할 수 없습니다.")
    if command in ("one_column", "two_columns"):
        columns = property_node(section, "cols", SECTION_ORDER)
        if len(columns) or columns.get(W + "equalWidth") in ("0", "false", "off"):
            raise ValueError("사용자 지정 단 너비가 있는 구역은 변경할 수 없습니다.")
        columns.set(W + "num", "1" if command == "one_column" else "2")
    elif command in ("normal_margins", "narrow_margins"):
        margins = property_node(section, "pgMar", SECTION_ORDER)
        for side in ("top", "bottom", "left", "right"):
            margins.set(W + side, "1440" if command == "normal_margins" else "720")
        for side, default in (("header", "720"), ("footer", "720"), ("gutter", "0")):
            if margins.get(W + side) is None:
                margins.set(W + side, default)
    else:
        size = property_node(section, "pgSz", SECTION_ORDER)
        try:
            dimensions = sorted(int(size.get(W + axis, default)) for axis, default in (("w", "12240"), ("h", "15840")))
            if not 1 <= dimensions[0] <= dimensions[1] <= 31680:
                raise ValueError
        except ValueError:
            raise ValueError("이 DOCX 구역의 용지 크기를 확인할 수 없습니다.") from None
        landscape = command == "landscape" or command != "portrait" and size.get(W + "orient") == "landscape"
        if command in ("a4", "letter"):
            dimensions = (11906, 16838) if command == "a4" else (12240, 15840)
            size.attrib.pop(W + "code", None)
        width, height = reversed(dimensions) if landscape else dimensions
        size.set(W + "w", str(width))
        size.set(W + "h", str(height))
        size.set(W + "orient", "landscape" if landscape else "portrait")


def change_table(root, address, command, value):
    tables = word_body_tables(root)
    if (not isinstance(address, list) or len(address) != 1 or type(address[0]) is not int
            or not 0 <= address[0] < len(tables)):
        raise ValueError("편집할 DOCX 표를 다시 선택하세요.")
    table = tables[address[0]]
    rows = table.findall(W + "tr")
    if not rows or any(child.tag not in (W + "tr", W + "tblPr", W + "tblGrid") for child in table):
        raise ValueError("이 DOCX 표 구조에서는 명령을 적용할 수 없습니다.")
    if command == "table_description":
        if not isinstance(value, str):
            raise ValueError("표 대체 텍스트를 한 줄, 최대 500자로 입력하세요.")
        description = valid_text(value.strip(), 500)
        props = property_node(table, "tblPr", "tblPr tblGrid tr")
        if props.find(W + "tblPrChange") is not None:
            raise ValueError("표 속성의 변경 추적을 먼저 검토하세요.")
        property_node(props, "tblDescription", "tblCaption tblDescription tblPrChange").set(W + "val", description)
        return
    if command == "append_row":
        widths = [col.get(W + "w", "") for col in table.findall(f"{W}tblGrid/{W}gridCol")]
        if (not widths or len(widths) > 63 or len(rows) >= 1000
                or table.find(f"{W}tblGrid/{W}tblGridChange") is not None) or any(
            len(row.findall(W + "tc")) != len(widths) or
            any(child.tag not in (W + "trPr", W + "tc", W + "tblPrEx") for child in row)
            for row in rows
        ) or any(node.tag in {W + key for key in (
            "gridSpan", "hMerge", "vMerge", "gridBefore", "gridAfter", "ins", "del"
        )} for row in rows for node in row.iter() if node is row or
            next(node.iterancestors(W + "tr"), None) is row):
            raise ValueError("병합 또는 변경 추적이 없는 직사각형 표를 선택하세요.")
        row = word(table, "tr")
        for width in widths:
            cell = word(row, "tc")
            if re.fullmatch(r"[0-9]{1,5}", width) and int(width) > 0:
                word(word(cell, "tcPr"), "tcW", w=width, type="dxa")
            word(cell, "p")
        return
    header = command in ("repeat_header", "no_repeat_header")
    for row in rows[:1] if header else rows:
        props = property_node(row, "trPr", "tblPrEx trPr tc")
        if any(props.find(W + key) is not None for key in ("ins", "del", "trPrChange")):
            raise ValueError("표 행의 변경 추적을 먼저 검토하세요.")
        enabled = command in ("repeat_header", "prevent_row_split")
        property_node(props, "tblHeader" if header else "cantSplit", ROW_ORDER).set(W + "val", str(int(enabled)))


def change_shape(root, address, command, value):
    if (not isinstance(address, list) or len(address) != 2
            or any(type(index) is not int for index in address) or address[0] != 0):
        raise ValueError("편집할 DOCX 도형을 다시 선택하세요.")
    chosen = next((shape for index, shape in shapes_in(root, False) if index == (address[1],)), None)
    if chosen is None or not chosen.drawing or chosen.vml is not None:
        raise ValueError("DrawingML 인라인 도형을 선택하세요.")
    props = next(chosen.drawing[1].iterancestors(WPS + "spPr"))
    paint = props if command == "shape_fill" else props.find(A + "ln")
    fill = None if paint is None else paint.find(A + "solidFill")
    if (fill is None or len(fill) != 1 or fill[0].tag != A + "srgbClr" or len(fill[0])
            or not isinstance(value, str) or not re.fullmatch(r"[A-F0-9]{6}", value)):
        raise ValueError("단색 채우기 또는 윤곽선이 있는 DOCX 도형을 선택하세요.")
    fill[0].set("val", value)


def selected_runs(paragraph, selection):
    runs = plain_runs(paragraph)
    start, end = range_at(selection, runs)
    if start == end:
        raise ValueError("적용할 글자 범위를 선택하세요.")
    _, selected = split_selected_word_runs(W, runs, (start, end))
    return selected[0].getparent(), selected[-1].getparent()


def change_navigation(root, paragraph, selection, command, name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", name):
        raise ValueError("책갈피 이름은 영문자로 시작하고 영문자, 숫자, 밑줄을 40자까지 사용할 수 있습니다.")
    starts = list(root.iter(W + "bookmarkStart"))
    matches = [node for node in starts if node.get(W + "name", "").casefold() == name.casefold()]
    first, last = selected_runs(paragraph, selection)
    if command == "bookmark":
        if matches:
            raise ValueError("이미 사용 중인 책갈피 이름입니다.")
        used = {node.get(W + "id") for node in (*starts, *root.iter(W + "bookmarkEnd"))}
        index = 0
        while str(index) in used:
            index += 1
        first.addprevious(etree.Element(W + "bookmarkStart", {W + "id": str(index), W + "name": name}))
        last.addnext(etree.Element(W + "bookmarkEnd", {W + "id": str(index)}))
    else:
        if len(matches) != 1:
            raise ValueError("이 문서 본문에서 해당 책갈피를 찾을 수 없습니다.")
        hyperlink = etree.Element(W + "hyperlink", {W + "anchor": matches[0].get(W + "name"), W + "history": "1"})
        children = list(paragraph)[paragraph.index(first):paragraph.index(last) + 1]
        first.addprevious(hyperlink)
        hyperlink.extend(children)


def insert_comment(archive, root, paragraph, selection, value):
    if not isinstance(value, str) or not (text := valid_text(value.strip(), 500)):
        raise ValueError("메모 내용을 한 줄, 1~500자로 입력하세요.")
    if RELS_PART in archive.namelist() and any(
        node.get("Type", "").rsplit("/", 1)[-1] in ("commentsExtended", "commentsExtensible", "commentsIds")
        for node in parse_part(archive, RELS_PART)
    ):
        raise ValueError("스레드 메모가 있는 DOCX의 메모는 해당 리더에서 관리하세요.")
    first, last = selected_runs(paragraph, selection)
    comments, parts = related_xml(archive, "comments")
    markers = list(root.iter(W + "commentRangeStart", W + "commentRangeEnd", W + "commentReference"))
    identifier = next_number([*comments.findall(W + "comment"), *markers], "id", 0)
    first.addprevious(etree.Element(W + "commentRangeStart", {W + "id": identifier}))
    end = etree.Element(W + "commentRangeEnd", {W + "id": identifier})
    last.addnext(end)
    reference = etree.Element(W + "r")
    word(reference, "commentReference", id=identifier)
    end.addnext(reference)
    comment = word(comments, "comment", id=identifier, author="GitDoc")
    word(word(word(comment, "p"), "r"), "t").text = text
    return parts


def image_parts(archive, path):
    if not isinstance(path, str) or not Path(path).is_file():
        raise ValueError("삽입할 PNG 또는 JPEG 파일을 선택하세요.")
    with Path(path).open("rb") as file:
        payload = file.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024:
        raise ValueError("16MB 이하의 그림을 선택하세요.")
    try:
        with Image.open(io.BytesIO(payload), formats=("PNG", "JPEG")) as image:
            width, height = image.size
            if width * height > 25_000_000 or image.is_animated:
                raise ValueError("정지 그림의 최대 픽셀 수는 2,500만입니다.")
            extension = "png" if image.format == "PNG" else "jpeg"
            image.verify()
    except (OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise ValueError("PNG 또는 JPEG 그림을 읽을 수 없습니다.") from error

    rels = relationship_root(archive)
    types = parse_part(archive, TYPES_PART)
    names = {name.casefold() for name in archive.namelist()}
    names.update(node.get("PartName", "").lstrip("/").casefold() for node in types)
    ids = {node.get("Id") for node in rels}
    index = 1
    while f"word/media/gitdoc{index}.{extension}" in names or f"rIdGitDocImage{index}" in ids:
        index += 1
    target, relation = f"media/gitdoc{index}.{extension}", f"rIdGitDocImage{index}"
    etree.SubElement(rels, PACKAGE_REL + "Relationship", Id=relation, Target=target, Type=REL[1:-1] + "/image")
    etree.SubElement(types, TYPES + "Override", PartName="/word/" + target, ContentType="image/" + extension)
    wp = f"{{{DRAWING_WORD}}}docPr"
    _, paths = office_parts(archive, "docx")
    used = {node.get("id") for part in paths for node in parse_part(archive, part).iter(wp)}
    identifier = 1
    while str(identifier) in used:
        identifier += 1
    scale = min(9525, 2_743_200 / max(width, height))
    cx, cy = max(1, round(width * scale)), max(1, round(height * scale))
    drawing = etree.fromstring(f"""<wp:inline xmlns:wp="{DRAWING_WORD}" xmlns:a="{DRAWING}"
        xmlns:pic="{PIC}" xmlns:r="{REL[1:-1]}">
      <wp:extent cx="{cx}" cy="{cy}"/>
      <wp:docPr id="{identifier}" name="Picture {identifier}"/>
      <a:graphic><a:graphicData uri="{PIC}"><pic:pic>
        <pic:nvPicPr><pic:cNvPr id="0" name="Picture {identifier}"/><pic:cNvPicPr/></pic:nvPicPr>
        <pic:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
        <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
        <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
      </pic:pic></a:graphicData></a:graphic>
    </wp:inline>""")
    run = etree.Element(W + "r")
    word(run, "drawing").append(drawing)
    return run, {RELS_PART: rels, TYPES_PART: types, "word/" + target: payload}


def insert_inline(archive, paragraph, selection, command, value):
    runs = plain_runs(paragraph)
    start, end = range_at(selection, runs)
    length = sum(len(node.text) for node in runs)
    if start != end:
        raise ValueError("삽입할 위치에 커서를 놓으세요.")
    parts = {}
    if command in ("page_break", "column_break"):
        item = etree.Element(W + "r")
        word(item, "br", type="page" if command == "page_break" else "column")
    elif command == "image":
        item, parts = image_parts(archive, value)
    elif command in ("footnote", "endnote"):
        item, parts = note_reference(archive, command, value)
    else:
        if command == "merge_field":
            if not isinstance(value, str) or not re.fullmatch(r"[\w]{1,64}", value):
                raise ValueError("병합 필드 이름에 글자, 숫자 또는 밑줄을 1~64자 입력하세요.")
            instruction, preview = f' MERGEFIELD "{value}" ', f"«{value}»"
        else:
            instruction, preview = (" PAGE " if command == "page_number" else " NUMPAGES "), ""
        item = etree.Element(W + "fldSimple", {W + "instr": instruction, W + "dirty": "true"})
        if preview:
            word(word(item, "r"), "t").text = valid_text(preview, 70)
    if not runs:
        paragraph.append(item)
    elif end == length:
        runs[-1].getparent().addnext(item)
    else:
        _, following = split_selected_word_runs(W, runs, (start, length))
        following[0].getparent().addprevious(item)
    return parts


def require_docx_formatting(archive, *, writing=False):
    settings_paths = ("word/settings.xml", related_part(archive, "settings"))
    for settings_path in dict.fromkeys(settings_paths):
        if settings_path not in archive.namelist():
            continue
        settings = parse_part(archive, settings_path)
        if writing and settings.find(W + "writeProtection") is not None:
            raise ValueError("쓰기 보호가 설정된 Word 문서입니다.")
        if any(node.get(W + "enforcement") in ("1", "true", "on")
               for node in settings.iter(W + "documentProtection")):
            raise ValueError("편집이 제한된 Word 문서입니다.")
        track = settings.find(W + "trackRevisions")
        if track is not None and track.get(W + "val", "1") not in ("0", "false", "off"):
            raise ValueError("문서의 변경 추적 설정을 해제한 뒤 명령을 실행하세요.")


def apply_docx_command(data, request, identity, selection, blank, *, desktop=False):
    if not isinstance(request, dict) or not isinstance(command := request.get("command"), str):
        raise ValueError("DOCX 편집 명령을 확인하세요.")
    with open_package(data) as archive:
        require_docx_formatting(archive)
        if command in TABLE or command in SHAPE or command in PAGE and identity is None:
            root, _ = tracked_docx_body(archive)
            paragraph = None
        else:
            root, paragraph = choose_block(archive, identity, blank, desktop=desktop)
        parts = {PART: root}
        before = etree.tostring(root)
        if command in CHARACTER:
            change_characters(paragraph, selection, command)
        elif command in FLOW or command in SPACING or command in STYLES or command in PARAGRAPH:
            change_paragraph(archive, paragraph, command)
        elif command in LIST:
            parts.update(change_list(archive, paragraph, command))
        elif command in PAGE:
            change_page(root, paragraph, command)
        elif command in TABLE:
            change_table(root, request.get("address"), command, request.get("value"))
        elif command in SHAPE:
            change_shape(root, request.get("address"), command, request.get("value"))
        elif command in ("bookmark", "bookmark_link"):
            change_navigation(root, paragraph, selection, command, request.get("value"))
        elif command == "comment":
            parts.update(insert_comment(archive, root, paragraph, selection, request.get("value")))
        elif command in INLINE:
            if paragraph.getparent().tag != W + "body":
                raise ValueError("최상위 본문 문단에 삽입할 위치를 선택하세요.")
            parts.update(insert_inline(archive, paragraph, selection, command, request.get("value")))
        else:
            raise ValueError("지원하는 DOCX 편집 명령을 선택하세요.")
        return data if len(parts) == 1 and etree.tostring(root) == before else rewrite_package(
            archive, parts, add_parts=len(parts) > 1)
