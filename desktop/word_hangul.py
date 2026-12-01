"""Project editable text, run properties, and tables between Word and Hangul."""

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from itertools import count

from lxml import etree
from office_oxide import create_from_markdown

from desktop.hangul_format import (
    ALIGNMENTS, HEADER, HH, HANGUL, clone_properties, paragraph_update,
    property_nodes, set_text_with_breaks, text_with_breaks,
)
from editing import WORD, XML_SPACE, open_package, parse_part, rewrite_package

W = f"{{{WORD}}}"
ALIGN_WORD = {"LEFT": "left", "CENTER": "center", "RIGHT": "right", "JUSTIFY": "both",
              "DISTRIBUTE": "distribute"}
BODY = "word/document.xml"


@dataclass(frozen=True)
class Style:
    font: str | None = None
    points: float | None = None
    color: str | None = None
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False


@dataclass
class Paragraph:
    runs: list[tuple[str, Style]]
    align: str | None = None
    heading: int | None = None
    page_break: bool = False

    def text(self):
        return "".join(text for text, _ in self.runs)


@dataclass
class Cell:
    row: int
    column: int
    paragraphs: list[Paragraph]
    row_span: int = 1
    col_span: int = 1


@dataclass
class Table:
    rows: int
    columns: int
    cells: list[Cell]

    def grid(self):
        if not 0 < self.rows * self.columns <= 25000:
            raise ValueError("변환할 표 범위를 초과했습니다.")
        result = {}
        for cell in self.cells:
            if not (0 <= cell.row < cell.row + cell.row_span <= self.rows
                    and 0 <= cell.column < cell.column + cell.col_span <= self.columns):
                raise ValueError("표 셀의 병합 범위를 확인할 수 없습니다.")
            for row in range(cell.row, cell.row + cell.row_span):
                for column in range(cell.column, cell.column + cell.col_span):
                    if (row, column) in result:
                        raise ValueError("변환할 표에 서로 겹치는 셀이 있습니다.")
                    result[row, column] = cell
        return result


def color_code(value):
    return value if value and re.fullmatch(r"[0-9A-Fa-f]{6}", value) else None


def number(value, divisor, ceiling):
    return min(ceiling, int(value) / divisor) if value and re.fullmatch(r"[0-9]{1,9}", value) else None


def word_style(style, text):
    if style is None:
        return Style()

    def value(tag):
        child = style.find(W + tag)
        return child.get(W + "val") if child is not None else None

    def active(tag):
        child = style.find(W + tag)
        return child is not None and child.get(W + "val") not in ("off", "0", "false", "none")

    fonts = style.find(W + "rFonts")
    face = None
    if fonts is not None:
        keys = ("ascii", "hAnsi", "eastAsia") if text.isascii() else ("eastAsia", "hAnsi", "ascii")
        face = next((fonts.get(W + name) for name in keys if fonts.get(W + name)), None)
    return Style(face, number(value("sz"), 2, 160), color_code(value("color")),
                 active("b"), active("i"), active("u"), active("strike"))


def word_paragraph(node):
    props = node.find(W + "pPr")
    align, heading, page_break = None, None, False
    if props is not None:
        alignment = props.find(W + "jc")
        align = alignment.get(W + "val") if alignment is not None else None
        style = props.find(W + "pStyle")
        if style is not None and (match := re.fullmatch(r"Heading([1-7])", style.get(W + "val", ""), re.I)):
            heading = int(match[1])
        page_break_node = props.find(W + "pageBreakBefore")
        page_break = page_break_node is not None and page_break_node.get(W + "val") not in ("off", "0", "false")
    runs = []
    for run in node.iter(W + "r"):
        if next(run.iterancestors(W + "p"), None) is not node or next(run.iterancestors(W + "del"), None) is not None:
            continue
        text = "".join((child.text or "") if child.tag == W + "t" else "\t" if child.tag == W + "tab"
                       else "\n" if child.tag in (W + "br", W + "cr") else "" for child in run)
        if text:
            runs.append((text, word_style(run.find(W + "rPr"), text)))
    return Paragraph(runs, align, heading, page_break)


def word_table(node):
    entries = []
    rows = node.findall(W + "tr")
    columns = len(node.findall(f"{W}tblGrid/{W}gridCol"))
    continuing = {}
    for r, row in enumerate(rows):
        before = row.find(f"{W}trPr/{W}gridBefore")
        column = int(before.get(W + "val", "0")) if before is not None else 0
        following = {}
        for node in row.findall(W + "tc"):
            width = node.find(f"{W}tcPr/{W}gridSpan")
            colspan = max(1, int(width.get(W + "val", "1"))) if width is not None else 1
            merge = node.find(f"{W}tcPr/{W}vMerge")
            if merge is not None and merge.get(W + "val") != "restart" and column in continuing:
                item = continuing[column]
                colspan = item.col_span
                item.row_span += 1
            else:
                item = Cell(r, column, list(map(word_paragraph, node.findall(W + "p"))), col_span=colspan)
                entries.append(item)
            if merge is not None:
                following[column] = item
            column += colspan
        columns = max(columns, column)
        continuing = following
    return Table(len(rows), columns, entries)


def check_editable_body(blocks, visual_only):
    if visual_only and not any(isinstance(block, Table) or block.text().strip() for block in blocks):
        raise ValueError("편집 가능한 본문이나 표를 찾을 수 없습니다. 화면을 보존하려면 PDF로 저장하세요.")
    return blocks


def word_blocks(docx):
    with open_package(docx) as package:
        body = parse_part(package, BODY).find(W + "body")
    if body is None:
        raise ValueError("Word 본문을 찾을 수 없습니다.")
    blocks = []
    for node in body:
        if node.tag == W + "p":
            blocks.append(word_paragraph(node))
        elif node.tag == W + "tbl":
            table = word_table(node)
            if table.cells:
                blocks.append(table)
        elif node.tag == W + "sdt":
            content = node.find(W + "sdtContent")
            if content is not None:
                blocks.extend(map(word_paragraph, content.findall(W + "p")))
    return check_editable_body(blocks, any(node.tag in (W + "drawing", W + "pict", W + "object")
                                          for node in body.iter()))


def hangul_blocks(hwpx):
    with open_package(hwpx) as package:
        header = parse_part(package, HEADER)
        fonts = {group.get("lang", "").lower(): {
            item.get("id"): item.get("face") for item in group.findall(HH + "font")
        } for group in header.findall(f"{HH}refList/{HH}fontfaces/{HH}fontface")}
        _, shapes = property_nodes(header, "char")
        _, paragraphs = property_nodes(header, "para")
        indexes = sorted(int(name[16:-4]) for name in package.namelist()
                         if re.fullmatch(r"Contents/section\d+\.xml", name))
        sections = [parse_part(package, f"Contents/section{i}.xml") for i in indexes]
    blocks = []

    def read_paragraph(node):
        runs = []
        for run in node.findall(HANGUL + "run"):
            text = "".join(text_with_breaks(t) for t in run.findall(HANGUL + "t"))
            if not text:
                continue
            prop = shapes.get(run.get("charPrIDRef"))
            if prop is None:
                runs.append((text, Style()))
                continue
            ref = prop.find(HH + "fontRef")
            lang = "latin" if text.isascii() else "hangul"
            face = fonts.get(lang, {}).get(ref.get(lang)) if ref is not None else None
            underline = prop.find(HH + "underline")
            strike = prop.find(HH + "strikeout")
            runs.append((text, Style(face, number(prop.get("height"), 100, 160),
                                    color_code(prop.get("textColor", "").lstrip("#")),
                                    prop.find(HH + "bold") is not None, prop.find(HH + "italic") is not None,
                                    underline is not None and underline.get("type") not in (None, "NONE"),
                                    strike is not None and strike.get("shape") not in (None, "NONE"))))
        prop = paragraphs.get(node.get("paraPrIDRef"))
        align = prop.find(HH + "align") if prop is not None else None
        heading = prop.find(HH + "heading") if prop is not None else None
        level = None
        if heading is not None and heading.get("type") == "OUTLINE" and heading.get("level") in tuple(map(str, range(7))):
            level = int(heading.get("level")) + 1
        return Paragraph(runs, ALIGN_WORD.get(align.get("horizontal")) if align is not None else None,
                         level, page_break=node.get("pageBreak") == "1")

    for section in sections:
        for node in section.findall(HANGUL + "p"):
            paragraph = read_paragraph(node)
            tables = node.findall(f"{HANGUL}run/{HANGUL}tbl")
            if paragraph.runs or not tables:
                blocks.append(paragraph)
            for table in tables:
                cells = []
                for node in table.findall(f"{HANGUL}tr/{HANGUL}tc"):
                    address = node.find(HANGUL + "cellAddr")
                    span = node.find(HANGUL + "cellSpan")
                    if address is None or span is None:
                        raise ValueError("한글 표의 셀 위치를 읽을 수 없습니다.")
                    cells.append(Cell(int(address.get("rowAddr")), int(address.get("colAddr")),
                                      list(map(read_paragraph, node.findall(f"{HANGUL}subList/{HANGUL}p"))),
                                      int(span.get("rowSpan")), int(span.get("colSpan"))))
                if cells:
                    blocks.append(Table(int(table.get("rowCnt")), int(table.get("colCnt")), cells))
    visuals = {HANGUL + name for name in ("pic", "rect", "ellipse", "chart", "ole", "equation", "line")}
    return check_editable_body(blocks, any(node.tag in visuals for section in sections for node in section.iter()))


def word_output(blocks, folder):
    source = folder / "word-template.docx"
    create_from_markdown("", "docx", str(source))
    data = source.read_bytes()

    def node(parent, name, **attrs):
        return etree.SubElement(parent, W + name, {W + key: str(value) for key, value in attrs.items()})

    def add_paragraph(parent, paragraph):
        p = node(parent, "p")
        props = node(p, "pPr")
        if paragraph.heading:
            node(props, "pStyle", val=f"Heading{paragraph.heading}")
        if paragraph.page_break:
            node(props, "pageBreakBefore")
        if paragraph.align:
            node(props, "jc", val="both" if paragraph.align == "justify" else paragraph.align)
        for value, style in paragraph.runs:
            run = node(p, "r")
            rp = node(run, "rPr")
            if style.font:
                node(rp, "rFonts", ascii=style.font, hAnsi=style.font, eastAsia=style.font, cs=style.font)
            for tag, active in (("b", style.bold), ("i", style.italic), ("strike", style.strike)):
                if active:
                    node(rp, tag)
            if style.color:
                node(rp, "color", val=style.color)
            if style.points:
                node(rp, "sz", val=round(style.points * 2))
            if style.underline:
                node(rp, "u", val="single")
            for part in re.split(r"([\n\t])", value):
                if part in ("\n", "\t"):
                    node(run, "br" if part == "\n" else "tab")
                elif part:
                    item = node(run, "t")
                    item.set(XML_SPACE, "preserve")
                    item.text = part

    with open_package(data) as package:
        root = parse_part(package, BODY)
        body = root.find(W + "body")
        end = body.find(W + "sectPr")
        for element in list(body):
            body.remove(element)
        for block in blocks:
            if isinstance(block, Paragraph):
                add_paragraph(body, block)
            else:
                table = node(body, "tbl")
                props = node(table, "tblPr")
                column_width = round(8600 / block.columns)
                node(props, "tblW", w=column_width * block.columns, type="dxa")
                borders = node(props, "tblBorders")
                for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                    node(borders, edge, val="single", sz="4", color="auto")
                grid = node(table, "tblGrid")
                for _ in range(block.columns):
                    node(grid, "gridCol", w=column_width)
                occupied = block.grid()
                for r in range(block.rows):
                    row = node(table, "tr")
                    for column in range(block.columns):
                        cell = occupied.get((r, column))
                        if cell is not None and cell.column != column:
                            continue
                        element = node(row, "tc")
                        props = node(element, "tcPr")
                        node(props, "tcW", w=column_width * (cell.col_span if cell else 1), type="dxa")
                        if cell is not None:
                            if cell.col_span > 1:
                                node(props, "gridSpan", val=cell.col_span)
                            if cell.row_span > 1:
                                node(props, "vMerge", **({"val": "restart"} if r == cell.row else {}))
                        children = cell.paragraphs if cell is not None and cell.row == r else []
                        for paragraph in children or [Paragraph([])]:
                            add_paragraph(element, paragraph)
        if not len(body):
            add_paragraph(body, Paragraph([]))
        body.append(end if end is not None else etree.Element(W + "sectPr"))
        return rewrite_package(package, {BODY: root})


def hangul_output(blocks, folder, scaffold):
    def block_spec(block):
        if isinstance(block, Paragraph):
            if block.heading:
                return {"type": "heading", "level": block.heading, "text": block.text() or " "}
            return {"type": "paragraph", "text": block.text() or " "}
        occupied = block.grid()
        return {"type": "table", "rows": [
            ["\n".join(p.text() for p in cell.paragraphs)
             if (cell := occupied.get((row, col))) is not None and (cell.row, cell.column) == (row, col)
             else "" for col in range(block.columns)] for row in range(block.rows)]}

    specs = [block_spec(block) for block in blocks]
    output = scaffold(json.dumps({"version": "1", "blocks": specs}, ensure_ascii=False), folder)
    if not blocks:
        return output
    part = "Contents/section0.xml"
    with open_package(output) as package:
        header = parse_part(package, HEADER)
        section = parse_part(package, part)
        char_group, char_nodes = property_nodes(header, "char")
        para_group, para_nodes = property_nodes(header, "para")
        font_groups = header.findall(f"{HH}refList/{HH}fontfaces/{HH}fontface")
        fonts, character_styles, paragraph_styles = {}, {}, {}
        next_id = count(1 + max(int(p.get("id", 0)) for p in section.iter(HANGUL + "p")))

        def font_ids(face):
            if face not in fonts:
                ids = {}
                for group in font_groups:
                    installed = group.findall(HH + "font")
                    font = next((node for node in installed if node.get("face") == face), None)
                    if font is None:
                        index = max((int(node.get("id")) for node in installed), default=-1) + 1
                        font = etree.SubElement(group, HH + "font", id=str(index), face=face, type="TTF", isEmbedded="0")
                        group.set("fontCnt", str(len(installed) + 1))
                    ids[group.get("lang", "").lower()] = font.get("id")
                fonts[face] = ids
            return fonts[face]

        def property_id(target, attribute, group, nodes, cache, key, update):
            origin = target.get(attribute)
            key = origin, key
            if key not in cache:
                clone_properties(group, nodes, [target], attribute, update)
                cache[key] = target.get(attribute)
            return cache[key]

        def char_style(node, style):
            if style.font and (ref := node.find(HH + "fontRef")) is not None:
                for lang, ident in font_ids(style.font).items():
                    ref.set(lang, ident)
            if style.points:
                node.set("height", str(round(style.points * 100)))
            if style.color:
                node.set("textColor", "#" + style.color)
            for key, selected in (("bold", style.bold), ("italic", style.italic)):
                if selected and node.find(HH + key) is None:
                    node.insert(6, etree.Element(HH + key))
            if style.underline and (underline := node.find(HH + "underline")) is not None:
                underline.set("type", "BOTTOM")
            if style.strike and (strike := node.find(HH + "strikeout")) is not None:
                strike.set("shape", "SOLID")

        def apply_paragraph(node, paragraph):
            runs = [r for r in node.findall(HANGUL + "run") if r.find(HANGUL + "t") is not None]
            if runs:
                base = runs[0].get("charPrIDRef")
                for old in runs:
                    node.remove(old)
                for text, style in paragraph.runs or [("", Style())]:
                    run = etree.SubElement(node, HANGUL + "run", charPrIDRef=base)
                    ident = property_id(run, "charPrIDRef", char_group, char_nodes, character_styles,
                                        style, lambda prop: char_style(prop, style))
                    run.set("charPrIDRef", ident)
                    set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), text)
            align = {"both": "justify"}.get(paragraph.align, paragraph.align)
            if align in ALIGNMENTS:
                ident = property_id(node, "paraPrIDRef", para_group, para_nodes, paragraph_styles,
                                    align, lambda prop: paragraph_update(prop, "align", align))
                node.set("paraPrIDRef", ident)
            if paragraph.page_break:
                node.set("pageBreak", "1")
            if (lines := node.find(HANGUL + "linesegarray")) is not None:
                node.remove(lines)

        paragraphs = section.findall(HANGUL + "p")
        # The scaffold emits one visible block per entry and a trailing empty paragraph.
        if len(paragraphs) < len(blocks):
            raise ValueError("변환한 한글 문단의 순서를 확인할 수 없습니다.")
        for node, block in zip(paragraphs, blocks):
            if isinstance(block, Paragraph):
                apply_paragraph(node, block)
                continue
            table = node.find(f"{HANGUL}run/{HANGUL}tbl")
            if table is None:
                raise ValueError("변환한 한글 표의 위치를 확인할 수 없습니다.")
            rows = [row.findall(HANGUL + "tc") for row in table.findall(HANGUL + "tr")]
            grid = block.grid()
            for r, row in enumerate(rows):
                for col, element in enumerate(row):
                    cell = grid.get((r, col))
                    if cell is None:
                        continue
                    if (r, col) != (cell.row, cell.column):
                        element.getparent().remove(element)
                        continue
                    span = element.find(HANGUL + "cellSpan")
                    extent = element.find(HANGUL + "cellSz")
                    span.set("rowSpan", str(cell.row_span))
                    span.set("colSpan", str(cell.col_span))
                    if cell.col_span > 1:
                        width = sum(int(other.find(HANGUL + "cellSz").get("width"))
                                    for other in row[col:col + cell.col_span])
                        extent.set("width", str(width))
                    if cell.row_span > 1:
                        height = sum(int(other[col].find(HANGUL + "cellSz").get("height"))
                                     for other in rows[r:r + cell.row_span])
                        extent.set("height", str(height))
                    sublist = element.find(HANGUL + "subList")
                    template = sublist.find(HANGUL + "p")
                    for old in sublist.findall(HANGUL + "p"):
                        sublist.remove(old)
                    for paragraph in cell.paragraphs or [Paragraph([])]:
                        new = deepcopy(template)
                        new.set("id", str(next(next_id)))
                        apply_paragraph(new, paragraph)
                        sublist.append(new)
        return rewrite_package(package, {HEADER: header, part: section})
