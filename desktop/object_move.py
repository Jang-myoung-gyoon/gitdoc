"""Resolve and move top-level page objects without reconstructing their contents."""

import io
import math
import zlib
import unicodedata
from copy import deepcopy
from collections import Counter, defaultdict
from dataclasses import dataclass

import olefile
from lxml import etree
from pypdfium2 import PdfDocument, raw

from desktop.document_objects import HANGUL, WORD_TAG
from desktop.docx_commands import ROW_ORDER, property_node
from desktop.hangul_cells import ordinary_cell, xml_signature
from desktop.hangul_format import HEADER, HH
from desktop.shape_editor import (
    A, HWP_UNITS_PER_MM, WORD_PART, WPS, movable_neighbor, standalone_hangul_shape,
    standalone_word_shape, word_shape, hangul_shape, isolate_run_node, remove_line_segments,
    can_resize, resize_word, resize_hangul,
)
from editing import docm_field_paragraphs, docm_has_edit_barrier, office_parts, open_package, parse_part, rewrite_package
from preview import PDFIUM_LOCK

UNSAFE = "잠김, 그룹, 중첩 또는 특수 배치가 포함된 개체는 끌어서 이동할 수 없습니다."
BOUNDARY = "현재 쪽의 같은 구역에서 표시된 본문 글자 또는 문단 경계에 놓으세요."
SIZE = "개체 크기는 본문 영역과 표 셀의 최소 크기를 지켜야 합니다."
UNSAFE_RESIZE = "보호, 병합 또는 특수 레이아웃이 있는 표나 도형의 크기를 조절할 수 없습니다."
STALE = "쪽이나 레이아웃이 바뀌었습니다. 이동할 개체를 다시 선택하세요."
UNVERIFIED = "개체와 주변 내용을 보존한 채 이동할 수 없어 변경을 취소했습니다."
FLAGS = ("pageBreak", "columnBreak", "merged")
WORD_RANGE = ("bookmarkStart", "bookmarkEnd", "commentRangeStart", "commentRangeEnd", "commentReference",
              "footnoteReference", "endnoteReference")


@dataclass(frozen=True)
class Block:
    address: tuple
    kind: str
    node: object
    control: object = None
    inline: object = None


class Body:
    def __init__(self, root, section=None, split_styles=()):
        self.hangul = section is not None
        self.section = section
        self.prefix = HANGUL if self.hangul else WORD_TAG
        parent = root if self.hangul else root.find(WORD_TAG + "body")
        self.blocks = []
        self.inline = []
        self.split_styles = split_styles
        self.parent = parent
        self.protected = set() if self.hangul else docm_field_paragraphs(root)
        if parent is None:
            return
        paragraph_index = table_index = 0
        for child in parent:
            if child.tag == self.prefix + "p":
                index = paragraph_index
                paragraph_index += 1
                shape = (standalone_hangul_shape(child) if self.hangul else standalone_word_shape(child))
                if shape is not None:
                    address = (section, index) if self.hangul else (0, index)
                    self.blocks.append(Block(address, "shape", child, shape.hangul if self.hangul else shape))
                elif self.hangul and (table := hangul_table(child)) is not None:
                    self.blocks.append(Block((section, index, 0), "table", child, table))
                else:
                    address = (section, index) if self.hangul else (index,)
                    self.blocks.append(Block(address, "paragraph", child))
                    tag = self.prefix
                    control_index = 0
                    for run in child.findall(tag + ("run" if self.hangul else "r")):
                        for element in run:
                            if element.tag in (tag + "t", tag + "rPr"):
                                continue
                            # rhwp omits empty HWPX control wrappers from layout indices.
                            if self.hangul and element.tag == HANGUL + "ctrl" and not len(element):
                                continue
                            shape = hangul_shape(child, element) if self.hangul else word_shape(child, element)
                            table = self.hangul and safe_hangul_table(element)
                            if shape is not None or table:
                                kind = "shape" if shape is not None else "table"
                                control = shape if not self.hangul else element
                                self.inline.append(Block((section or 0, index, control_index),
                                                         kind, child, control, element))
                            control_index += 1
            elif not self.hangul and child.tag == WORD_TAG + "tbl":
                self.blocks.append(Block((table_index,), "table", child))
                table_index += 1
            else:
                self.blocks.append(Block((), "barrier", child))

    def allowed(self, block):
        if block.kind == "barrier":
            return False
        node = block.node
        # An inline object leaves its host paragraph and that paragraph's page break in place,
        # so a page break only blocks whole-paragraph blocks.
        flags = FLAGS[1:] if block.inline is not None else FLAGS
        if self.hangul and any(node.get(flag, "0") != "0" for flag in flags):
            return False
        if not self.hangul:
            if (docm_has_edit_barrier(node) or any(p in self.protected for p in node.iter(WORD_TAG + "p"))
                    or next(node.iter(*(WORD_TAG + tag for tag in WORD_RANGE)), None) is not None):
                return False
            if block.kind == "table":
                return (node.find(f"{WORD_TAG}tblPr/{WORD_TAG}tblpPr") is None
                        and next(node.iterdescendants(WORD_TAG + "tbl", WORD_TAG + "drawing",
                                                      WORD_TAG + "pict", WORD_TAG + "object"), None) is None)
            if block.inline is not None and any(node.find(f"{WORD_TAG}pPr/{WORD_TAG}{flag}") is not None
                                                for flag in ("sectPr", "pageBreakBefore", "framePr", "keepNext")):
                return False
            if block.kind == "shape" and block.control.vml is not None:
                if block.control.vml.find("{urn:schemas-microsoft-com:office:office}lock") is not None:
                    return False
        if block.inline is not None and not text_nodes(
                block.node, self.hangul, skip=block.inline, section_start=self.section_start(block)):
            return False
        if block.kind == "paragraph":
            return (movable_neighbor(node, node, self.hangul) or
                    self.section_start(block) and bool(text_nodes(node, True, section_start=True))
                    or self.hangul and soft_break_paragraph(node))
        if self.hangul and block.kind == "shape":
            return block.control.find(HANGUL + "pos").get("holdAnchorAndSO", "0") == "0"
        return True

    def can_split(self, node):
        if self.hangul:
            return node.get("paraPrIDRef") not in self.split_styles
        props = node.find(WORD_TAG + "pPr")
        if props is None:
            return None not in self.split_styles
        if any(props.find(WORD_TAG + tag) is not None for tag in ("numPr", "framePr")):
            return False
        style = props.find(WORD_TAG + "pStyle")
        return (style.get(WORD_TAG + "val") if style is not None else None) not in self.split_styles

    def section_start(self, block):
        return self.hangul and block.node is self.parent[0]

    def targets(self, source):
        position = next(index for index, block in enumerate(self.blocks) if block.node is source.node)
        if source.kind == "shape" and source.inline is not None:
            yield self.blocks[position], "text"
        if not self.hangul and source.inline is None and 0 < position < len(self.blocks) - 1 and (
                self.blocks[position - 1].kind == self.blocks[position + 1].kind == "table"):
            return
        for step in (-1, 1):
            index = position + step
            while 0 <= index < len(self.blocks) and self.allowed(self.blocks[index]):
                block = self.blocks[index]
                if block.kind == "paragraph":
                    if (source.kind != "table" or self.can_split(block.node)) and text_nodes(
                            block.node, self.hangul, section_start=self.section_start(block)):
                        yield block, "text"
                    if self.hangul and index == 0:
                        if index != position + step:
                            yield block, "after"
                        break
                    edge = "before" if step < 0 else "after"
                    if self.keeps_tables_separate(source, block, edge):
                        yield block, edge
                    if index != position + step:
                        edge = "after" if step < 0 else "before"
                        if self.keeps_tables_separate(source, block, edge):
                            yield block, edge
                index += step

    def keeps_tables_separate(self, source, target, edge):
        neighbor = target.node.getprevious() if edge == "before" else target.node.getnext()
        return (self.hangul or source.kind != "table" or neighbor is None
                or neighbor.tag != WORD_TAG + "tbl")


XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
SOFT_BREAKS = (HANGUL + "lineBreak", HANGUL + "tab")


def soft_break_paragraph(paragraph):
    """Accept plain Hangul text whose only inline controls are line breaks or tabs.

    HWP/HWPX Enter in the editor is stored as ``hp:lineBreak`` inside one
    paragraph. Such a paragraph is left intact by an object placed before or
    after it, so it must not end the search for neighboring paragraph boundaries.
    """
    if any(paragraph.get(flag, "0") != "0" for flag in FLAGS):
        return False
    for run in paragraph:
        if run.tag == HANGUL + "linesegarray":
            continue
        if run.tag != HANGUL + "run":
            return False
        for node in run:
            if node.tag != HANGUL + "t" or any(
                    child.tag not in SOFT_BREAKS or len(child) for child in node):
                return False
    return True


def text_nodes(paragraph, hangul, *, skip=None, section_start=False):
    """Return direct source text in order, or reject a paragraph with other controls."""
    tag = HANGUL if hangul else WORD_TAG
    run_tag = tag + ("run" if hangul else "r")
    properties = tag + ("linesegarray" if hangul else "pPr")
    texts = []
    for run in paragraph:
        if run.tag == properties:
            continue
        if run.tag != run_tag:
            return []
        for node in run:
            if (node is skip or node.tag == tag + "rPr" and not hangul
                    or section_start and not texts and (
                        node.tag == tag + "secPr" or node.tag == tag + "ctrl" and
                        [child.tag for child in node] == [tag + "colPr"])):
                continue
            # rhwp writes an empty HWPX control wrapper in page-break paragraphs. It has no
            # content or layout index and stays in place when text around it is split.
            if hangul and node.tag == tag + "ctrl" and not len(node):
                continue
            if node.tag != tag + "t" or len(node):
                return []
            if node.text:
                texts.append(node)
    return texts


def character_boundary(text, offset):
    if not 0 <= offset <= len(text):
        return False
    if offset in (0, len(text)):
        return True
    left, right = text[offset - 1:offset + 1]
    # Only expose boundaries that can be resolved unambiguously by left-to-right glyphs.
    return all((unicodedata.category(char)[0] in "LNP" or char == " ")
               and unicodedata.bidirectional(char) not in ("R", "AL", "AN")
               and not (0x1100 <= ord(char) <= 0x11ff or 0xa960 <= ord(char) <= 0xa97f
                        or 0xd7b0 <= ord(char) <= 0xd7ff) for char in (left, right))


def text_anchor(paragraph, nodes, offset, hangul):
    """Return the first run after the offset, splitting a text node and its run if needed."""
    tag = HANGUL if hangul else WORD_TAG
    for node in nodes:
        length = len(node.text)
        if offset >= length:
            offset -= length
            continue
        if offset:
            right = deepcopy(node)
            node.text, right.text = node.text[:offset], node.text[offset:]
            node.addnext(right)
            if not hangul:
                for fragment in (node, right):
                    if fragment.text != fragment.text.strip():
                        fragment.set(XML_SPACE, "preserve")
            node = right
        if hangul:
            return isolate_run_node(node)
        run = node.getparent()
        start = run.index(node)
        preceding = [child for child in run[:start] if child.tag != tag + "rPr"]
        if not preceding:
            return run
        first = run.makeelement(run.tag, attrib=dict(run.attrib))
        if (props := run.find(tag + "rPr")) is not None:
            first.append(deepcopy(props))
        first.extend(preceding)
        run.addprevious(first)
        return run
    return None


def hangul_table(paragraph):
    if any(paragraph.get(flag, "0") != "0" for flag in FLAGS):
        return None
    runs = [node for node in paragraph if node.tag != HANGUL + "linesegarray"]
    if len(runs) != 1 or runs[0].tag != HANGUL + "run" or len(runs[0]) != 1:
        return None
    table = runs[0][0]
    return table if safe_hangul_table(table) else None


def safe_hangul_table(table):
    if (table.tag != HANGUL + "tbl" or table.get("lock", "0") != "0"
            or table.get("groupLevel", "0") != "0"):
        return False
    pos, size = table.find(HANGUL + "pos"), table.find(HANGUL + "sz")
    if (pos is None or size is None or size.get("protect", "0") != "0"
            or any(size.get(key) != "ABSOLUTE" for key in ("heightRelTo", "widthRelTo"))
            or pos.get("holdAnchorAndSO", "0") != "0"):
        return False
    inline = pos.get("treatAsChar") == "1"
    anchored = (table.get("textWrap") == "TOP_AND_BOTTOM"
                and pos.get("vertRelTo") == "PARA" and pos.get("vertAlign") == "TOP"
                and pos.get("vertOffset", "0") == "0" and pos.get("allowOverlap", "0") == "0")
    if (not (inline or anchored) or next(table.iterdescendants(HANGUL + "tbl"), None) is not None
            or any(not ordinary_cell(cell) for cell in table.iter(HANGUL + "tc"))):
        return False
    return True


def unsplittable_styles(archive, hangul):
    if hangul:
        header = parse_part(archive, HEADER)
        return {node.get("id") for node in header.iter(HH + "paraPr")
                if any(heading.get("type") != "NONE" for heading in node.iter(HH + "heading"))}
    if "word/styles.xml" not in archive.namelist():
        return set()
    tag = WORD_TAG
    root = parse_part(archive, "word/styles.xml")
    defaults = root.find(f"{tag}docDefaults/{tag}pPrDefault/{tag}pPr")
    styles = root.findall(tag + "style")
    blocked = {node.get(tag + "styleId") for node in styles
               if any(node.find(f"{tag}pPr/{tag}{kind}") is not None for kind in ("numPr", "framePr"))}
    inherited = {node.get(tag + "styleId"): parent.get(tag + "val")
                 for node in styles if (parent := node.find(tag + "basedOn")) is not None}
    while new := {style for style, parent in inherited.items() if parent in blocked} - blocked:
        blocked.update(new)
    if defaults is not None and any(defaults.find(tag + kind) is not None for kind in ("numPr", "framePr")):
        blocked.update(node.get(tag + "styleId") for node in styles)
        blocked.add(None)
    elif any(node.get(tag + "default") in ("1", "true", "on") and
             node.get(tag + "type") == "paragraph" and node.get(tag + "styleId") in blocked
             for node in styles):
        blocked.add(None)
    return blocked


def source_body(archive, section=None):
    if any("signature" in name.lower() and name.lower().startswith(("meta-inf/", "_xmlsignatures/"))
           for name in archive.namelist()):
        raise ValueError(UNSAFE)
    if section is None:
        office_parts(archive, "docx")
        if "word/settings.xml" in archive.namelist():
            settings = parse_part(archive, "word/settings.xml")
            track = settings.find(WORD_TAG + "trackRevisions")
            if (settings.find(WORD_TAG + "writeProtection") is not None or
                    track is not None and track.get(WORD_TAG + "val") not in ("0", "false", "off")):
                raise ValueError(UNSAFE)
    part = WORD_PART if section is None else f"Contents/section{section}.xml"
    root = parse_part(archive, part)
    return part, root, Body(root, section, unsplittable_styles(archive, section is not None))


def word_marker(block, color):
    if block.kind == "table":
        for cell in block.node.iter(WORD_TAG + "tc"):
            properties = cell.find(WORD_TAG + "tcPr")
            if properties is None:
                properties = etree.Element(WORD_TAG + "tcPr")
                cell.insert(0, properties)
            shade = properties.find(WORD_TAG + "shd")
            if shade is None:
                shade = etree.SubElement(properties, WORD_TAG + "shd")
            shade.attrib.clear()
            shade.set(WORD_TAG + "val", "clear")
            shade.set(WORD_TAG + "fill", color)
        return True
    if block.kind == "shape":
        shape = block.control
        if shape.drawing:
            properties = (block.inline if block.inline is not None else block.node).find(f".//{WPS}spPr")
            if properties is None:
                return False
            fill_types = {A + key for key in ("noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill")}
            for node in list(properties):
                if node.tag in fill_types:
                    properties.remove(node)
            geometry = properties.find(A + "prstGeom")
            fill = etree.Element(A + "solidFill")
            etree.SubElement(fill, A + "srgbClr", val=color)
            geometry.addnext(fill)
        if shape.vml is not None:
            shape.vml.set("filled", "t")
            shape.vml.set("fillcolor", "#" + color)
        return True
    marked = False
    for run in block.node.findall(WORD_TAG + "r"):
        if not any(node.text and node.text.strip() for node in run.findall(WORD_TAG + "t")):
            continue
        properties = run.find(WORD_TAG + "rPr")
        if properties is None:
            properties = etree.Element(WORD_TAG + "rPr")
            run.insert(0, properties)
        paint = properties.find(WORD_TAG + "color")
        if paint is None:
            paint = etree.SubElement(properties, WORD_TAG + "color")
        paint.attrib.clear()
        paint.set(WORD_TAG + "val", color)
        marked = True
    return marked


def marker_package(data):
    markers = {}
    with open_package(data) as archive:
        part, root, body = source_body(archive)
        blocks = body.blocks + body.inline
        if not any(b.kind == "table" or b.kind == "shape" and body.allowed(b) for b in blocks):
            return None, {}
        for index, block in enumerate(blocks):
            if index >= 4096:
                break
            if (block.kind != "table" and not body.allowed(block)
                    and not (block.kind == "paragraph" and any(
                        inline.node is block.node and body.allowed(inline) for inline in body.inline))):
                continue
            # A dedicated RGB value identifies the exact XML node in the diagnostic render.
            color = 0x732000 + index
            if word_marker(block, f"{color:06X}"):
                markers[color] = block.kind, block.address
        return rewrite_package(archive, {part: root}) if markers else None, markers


def pdf_marker_boxes(path, markers):
    result = defaultdict(list)
    with PDFIUM_LOCK, PdfDocument(path) as document:
        for number, page in enumerate(document, 1):
            x0, y0, x1, y1 = page.get_bbox()
            width, height = x1 - x0, y1 - y0
            if page.get_rotation() or min(width, height) <= 0:
                continue
            bounds = defaultdict(list)
            for item in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_TEXT], max_depth=1):
                rgba = tuple(raw.c_uint() for _ in range(4))
                if not raw.FPDFPageObj_GetFillColor(item, *rgba) or rgba[3].value != 255:
                    continue
                r, g, b = [value.value for value in rgba[:3]]
                color = (r << 16) | (g << 8) | b
                marker = markers.get(color)
                if marker is None or (marker[0] == "paragraph") != (item.type == raw.FPDF_PAGEOBJ_TEXT):
                    continue
                left, bottom, right, top = item.get_bounds()
                box = ((left - x0) / width, (y1 - top) / height,
                       (right - x0) / width, (y1 - bottom) / height)
                if valid_box(box):
                    bounds[marker].append(box)
            for marker, boxes in bounds.items():
                result[marker].append((number, union(boxes)))
    return result


def valid_box(box):
    return (len(box) == 4 and all(math.isfinite(n) and 0 <= n <= 1 for n in box)
            and box[0] < box[2] and box[1] < box[3])


def union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def word_move_layout(data, pdf, render_markers, dimensions, text_layout):
    marked, markers = marker_package(data)
    if not markers:
        return {}
    diagnostic = render_markers(marked)
    pages = dimensions(pdf)
    if dimensions(diagnostic) != pages or any(
            text_layout(pdf, page) != text_layout(diagnostic, page) for page in range(1, len(pages) + 1)):
        return {}
    # A color that occurs in the original cannot identify a source address.
    collisions = pdf_marker_boxes(pdf, markers)
    return {key: matches[0] for key, matches in pdf_marker_boxes(diagnostic, markers).items()
            if len(matches) == 1 and key not in collisions}


def hangul_move_layout(body, rendered, placement):
    columns = placement["columns"]
    if len(columns) != 1:
        return {}
    width, height = (rendered["bbox"][key] for key in ("w", "h"))
    main = next((node for node in rendered["children"] if node["type"] == "Body"), {})
    main_columns = main.get("children", [])
    if len(main_columns) != 1 or min(width, height) <= 0:
        return {}
    items = [item for item in columns[0]["items"] if not item.get("isEndnote")]
    children = main_columns[0].get("children", [])
    boxes = defaultdict(list)
    shape_anchors = {}
    section = body.section

    def bounds(node):
        x, y, w, h = (node["bbox"][key] for key in ("x", "y", "w", "h"))
        return [x / width, y / height, (x + w) / width, (y + h) / height]

    for item in children:
        pi = item.get("pi")
        if item["type"] == "TextLine" and pi is not None:
            boxes["paragraph", (section, pi)].append(bounds(item))
        elif item["type"] == "Table":
            boxes["table", (section, pi, item.get("ci"))].append(bounds(item))
    full = {item["paraIndex"] for item in items if item["kind"] == "fullParagraph"}
    whole_tables = {(section, item["paraIndex"], item["controlIndex"])
                    for item in items if item["kind"] == "table"}
    for block in body.blocks + body.inline:
        if block.kind != "shape":
            continue
        pi = block.address[1]
        control_index = block.address[2] if block.inline is not None else 0
        if pi not in full or not any(item["paraIndex"] == pi and item["kind"] == "shape"
                                    and item.get("controlIndex") == control_index for item in items):
            continue
        lines = [node for node in children if node["type"] == "TextLine" and node.get("pi") == pi]
        size = block.control.find(HANGUL + "sz")
        w, h = (int(size.get(key)) * 96 / (25.4 * HWP_UNITS_PER_MM) for key in ("width", "height"))
        kind = block.control.tag.removeprefix(HANGUL).capitalize()
        remaining = inline_offset(block, True) if block.inline is not None else 0
        anchors = []
        for line in lines:
            for run in line.get("children", []):
                if run["type"] != "TextRun" or run.get("pi") != pi:
                    continue
                anchor = run["bbox"]
                length = len(run.get("text", ""))
                if remaining == 0:
                    anchors.append((anchor["x"] - w, anchor["y"], anchor["h"]))
                if length and remaining == length:
                    anchors.append((anchor["x"] + anchor["w"], anchor["y"], anchor["h"]))
                remaining -= length
        shape_anchors[block.address] = (kind, w, h, anchors)

    # Shape nodes lack source addresses. Require a one-to-one size and anchor match.
    matches = defaultdict(list)
    for index, node in enumerate(rendered["children"]):
        if node["type"] not in ("Rect", "Ellipse", "Polygon"):
            continue
        x, y, w, h = (node["bbox"][key] for key in ("x", "y", "w", "h"))
        for address, (kind, width_expected, height_expected, anchors) in shape_anchors.items():
            if (node["type"] == kind and abs(w - width_expected) <= .21 and abs(h - height_expected) <= .21
                    and any(abs(x - left) <= .21 and top - h - .21 <= y <= top + line_height + .21
                            for left, top, line_height in anchors)):
                matches[address].append(index)
    used = Counter(index for indices in matches.values() for index in indices)
    for address, indices in matches.items():
        if len(indices) == 1 and used[indices[0]] == 1:
            shape = rendered["children"][indices[0]]
            if shape["type"] == shape_anchors[address][0]:
                boxes["shape", address].append(bounds(shape))

    result = {}
    for (kind, address), rects in boxes.items():
        if (kind == "paragraph" and address[1] not in full or
                kind == "table" and (address not in whole_tables or len(rects) != 1)):
            continue
        box = union(rects)
        if valid_box(box):
            result[kind, address] = box
    return result



def rendered_text_rows(body, boxes, lines, normalize):
    """Resolve only paragraphs whose rendered glyphs match their complete source text."""
    table_boxes = [rect for (kind, _), rect in boxes.items() if kind == "table"]
    glyphs = []
    for line in lines:
        for value, rect in line:
            x, y = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
            if not any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in table_boxes):
                glyphs.extend((char, rect, x, y) for char in normalize(value))
    rows = {}
    for block in body.blocks:
        if block.kind != "paragraph" or (box := boxes.get(("paragraph", block.address))) is None:
            continue
        inline = [item.inline for item in body.inline if item.node is block.node]
        if len(inline) > 1:
            continue
        nodes = text_nodes(block.node, body.hangul, skip=inline[0] if inline else None,
                           section_start=body.section_start(block))
        value = "".join(node.text for node in nodes)
        if not value.strip() or len(value) > 20000:
            continue
        if any(unicodedata.bidirectional(char) in ("R", "AL", "AN") for char in value):
            continue
        left, top, right, bottom = box
        match = [(char, rect) for char, rect, x, y in glyphs
                 if left - .001 <= x <= right + .001 and top - .001 <= y <= bottom + .001]
        if "".join(char for char, _ in match) != "".join(normalize(char) for char in value):
            continue
        visual = []
        cursor = 0
        for offset, char in enumerate(value):
            size = len(normalize(char))
            if not size:
                continue
            bounds = union([rect for _, rect in match[cursor:cursor + size]])
            cursor += size
            center = (bounds[1] + bounds[3]) / 2
            if not visual or not visual[-1][0][1][1] <= center <= visual[-1][0][1][3]:
                visual.append([])
            visual[-1].append((offset, bounds))
        if any(any(a[1][0] > b[1][0] for a, b in zip(row, row[1:])) for row in visual):
            continue
        result = []
        for index, row in enumerate(visual):
            start = row[0][0]
            end = visual[index + 1][0][0] if index + 1 < len(visual) else len(value)
            _, top, _, bottom = union([rect for _, rect in row])
            positions = [None] * (end - start + 1)
            for offset, (left, _, right, _) in row:
                slot = offset - start
                if positions[slot] is None:
                    positions[slot] = left
                elif left - positions[slot] < .008:
                    positions[slot] = (positions[slot] + left) / 2
                else:
                    # There is a visible control or a large tab between these glyphs.
                    positions[slot] = None
                positions[slot + 1] = right
            # Whitespace at a visual wrap belongs to the source paragraph.
            positions[-1] = row[-1][1][2]
            result.append((start, top, bottom, positions))
        rows[block.address] = result
    return rows

def word_grid(table):
    tag = WORD_TAG
    columns = table.findall(f"{tag}tblGrid/{tag}gridCol")
    rows = table.findall(tag + "tr")
    forbidden = {"gridSpan", "hMerge", "vMerge", "gridBefore", "gridAfter", "tblPrEx",
                 "tblCellSpacing", "tblGridChange", "tblPrChange", "tcPrChange", "trPrChange",
                 "noWrap", "tcFitText"}
    if (not rows or not columns
            or any(node.tag in {tag + name for name in forbidden} for node in table.iter())
            or any(len(row.findall(tag + "tc")) != len(columns) for row in rows)):
        return None
    try:
        widths = [int(node.get(tag + "w")) for node in columns]
    except (TypeError, ValueError):
        return None
    return (columns, widths, rows) if min(widths) > 0 else None


def word_table_resize(table, deltas, old_height):
    grid = word_grid(table)
    if grid is None:
        raise ValueError(UNSAFE_RESIZE)
    tag = WORD_TAG
    columns, widths, rows = grid
    dx, dy = (round(delta * 20) for delta in deltas)
    if dx:
        widths[-1] += dx
        if min(widths) < 114:
            raise ValueError(SIZE)
        props = property_node(table, "tblPr", "tblPr tblGrid tr")
        layout = property_node(props, "tblLayout", "tblW jc tblCellSpacing tblInd tblBorders shd tblLayout tblCellMar tblLook")
        layout.set(tag + "type", "fixed")
        size = property_node(props, "tblW", "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc tblBorders")
        size.set(tag + "type", "dxa")
        size.set(tag + "w", str(sum(widths)))
        for col, width in zip(columns, widths):
            col.set(tag + "w", str(width))
        for row in rows:
            for cell, width in zip(row.findall(tag + "tc"), widths):
                tc = property_node(cell, "tcPr", "tcPr p")
                cell_width = property_node(tc, "tcW", "cnfStyle tcW gridSpan tcBorders shd tcMar vAlign")
                cell_width.set(tag + "type", "dxa")
                cell_width.set(tag + "w", str(width))
    if dy:
        row = rows[-1]
        props = property_node(row, "trPr", "tblPrEx trPr tc")
        height = property_node(props, "trHeight", ROW_ORDER)
        previous = height.get(tag + "val")
        minimum = int(previous) if previous is not None else round(old_height * 20 / len(rows))
        target = minimum + dy
        if target < 114:
            raise ValueError(SIZE)
        height.set(tag + "val", str(target))
        height.set(tag + "hRule", "atLeast")


def resizable_shape(body, block):
    return (hangul_shape(block.node, block.control) if body.hangul else block.control)


def page_resize(data, kind, address, deltas, old_height, *, section=None):
    with open_package(data) as archive:
        part, root, body = source_body(archive, section)
        block = next((block for block in body.blocks + body.inline
                      if block.kind == kind and block.address == tuple(address)), None)
        if block is None or not body.allowed(block):
            raise ValueError(UNSAFE_RESIZE)
        if kind == "shape":
            shape = resizable_shape(body, block)
            if not can_resize(shape):
                raise ValueError(UNSAFE_RESIZE)
            size = [old + delta * 25.4 / 72 for old, delta in
                    zip((shape.width, shape.height), deltas)]
            if any(not 2 <= dimension <= limit for dimension, limit in zip(size, (180, 250))):
                raise ValueError(SIZE)
            if body.hangul:
                resize_hangul(block.control, size)
            else:
                resize_word(shape, size)
        else:
            word_table_resize(block.node, deltas, old_height)
        order = [None if item.node is block.node else index for index, item in enumerate(body.blocks)]
        return rewrite_package(archive, {part: root}), order


def boundary_pair(body, positions, target, edge):
    """Return the adjacent source blocks separated by a before/after target."""
    index = positions[target.node]
    other = index - 1 if edge == "before" else index + 1
    neighbor = body.blocks[other].node if 0 <= other < len(body.blocks) else None
    return (neighbor, target.node) if edge == "before" else (target.node, neighbor)


def boundary_band(body, boxes, positions, target, edge):
    """Return the rendered whitespace between a target block and its source neighbor."""
    rect = boxes.get((target.kind, target.address))
    other = positions[target.node] + (-1 if edge == "before" else 1)
    if rect is None or not 0 <= other < len(body.blocks):
        return None
    neighbor = body.blocks[other]
    near = boxes.get((neighbor.kind, neighbor.address))
    if near is None or near[2] <= rect[0] or rect[2] <= near[0]:
        return None
    top, bottom = (near[3], rect[1]) if edge == "before" else (rect[3], near[1])
    return [top, bottom] if top < bottom else None


def page_moves(body, boxes, text_rows=None):
    moves = []
    order = {block.node: index for index, block in enumerate(body.blocks)}
    for block in body.blocks + body.inline:
        if block.kind not in ("shape", "table"):
            continue
        if (box := boxes.get((block.kind, block.address))) is None:
            continue
        targets = []
        move = {"kind": block.kind, "address": list(block.address), "box": box, "targets": targets}
        if body.allowed(block):
            if block.kind == "shape":
                move["resize"] = can_resize(resizable_shape(body, block))
            elif not body.hangul:
                move["resize"] = word_grid(block.node) is not None
            boundaries = set()
            for target, edge in body.targets(block):
                if edge == "text":
                    nodes = text_nodes(target.node, body.hangul,
                                       skip=block.inline if target.node is block.node else None,
                                       section_start=body.section_start(target))
                    text = "".join(node.text for node in nodes)
                    rows = (text_rows or {}).get(target.address, [])
                    previous = inline_offset(block, body.hangul) if target.node is block.node else None
                    for row in rows:
                        start, top, bottom, positions = row
                        offsets = [start + i for i, x in enumerate(positions)
                                   if x is not None and character_boundary(text, start + i)
                                   and (block.kind != "table" or 0 < start + i < len(text))
                                   and start + i != previous]
                        if offsets:
                            targets.append({"address": list(target.address), "edge": edge,
                                            "row": [top, bottom],
                                            "stops": [[offset, positions[offset-start]] for offset in offsets]})
                    for row, following in zip(rows, rows[1:]):
                        start, _, bottom, positions = row
                        offset, top, _, next_positions = following
                        if top > bottom and offset != previous and character_boundary(text, offset):
                            xs = [x for x in positions + next_positions if x is not None]
                            if xs:
                                targets.append({"address": list(target.address), "edge": edge,
                                                "offset": offset,
                                                "line": [min(xs), (bottom + top) / 2, max(xs)]})
                    continue
                # "After A" and "before B" are the same place in the body flow.
                # Offer it once so a drop in the gap between them is not ambiguous.
                pair = boundary_pair(body, order, target, edge)
                if pair in boundaries:
                    continue
                if (rect := boxes.get((target.kind, target.address))) is not None:
                    boundaries.add(pair)
                    band = boundary_band(body, boxes, order, target, edge)
                    y = (band[0] + band[1]) / 2 if band else rect[1 if edge == "before" else 3]
                    destination = {"address": list(target.address), "edge": edge,
                                   "line": [min(rect[0], box[0]), y, max(rect[2], box[2])]}
                    if band:
                        # The whole rendered gap between both source blocks resolves here.
                        destination["band"] = band
                    targets.append(destination)
        else:
            move["reason"] = UNSAFE
        # Keep existing paragraph targets ahead of the extra section-start and text targets.
        targets.sort(key=lambda target: (target["edge"] == "text",
                                         body.hangul and target["address"][1] == 0))
        moves.append(move)
    if body.hangul:
        mapped = {(move["kind"], tuple(move["address"])) for move in moves}
        # The Hangul renderer provides source addresses for top-level tables even
        # when their anchor or contents make them ineligible for a move.
        moves.extend({"kind": kind, "address": list(address), "box": box, "targets": [],
                      "reason": UNSAFE}
                     for (kind, address), box in boxes.items()
                     if kind == "table" and (kind, address) not in mapped)
    return moves


def reorder(data, kind, address, destination, edge, *, section=None, offset=None):
    with open_package(data) as archive:
        part, root, body = source_body(archive, section)
        block = next((b for b in body.blocks + body.inline if b.kind == kind and b.address == tuple(address)), None)
        if block is None or not body.allowed(block):
            raise ValueError(UNSAFE)
        target = next((b for b, side in body.targets(block) if side == edge and b.address == tuple(destination)),
                      None)
        if target is None:
            raise ValueError(BOUNDARY)
        if edge == "text" or block.inline is not None:
            return relocate(archive, part, root, body, block, target, edge, offset)
        previous = {b.node: index for index, b in enumerate(body.blocks)}
        if edge == "before":
            target.node.addprevious(block.node)
        else:
            target.node.addnext(block.node)
        order = [previous[node] for node in block.node.getparent()]
        if order == list(range(len(previous))):
            raise ValueError(BOUNDARY)
        after = Body(root, section)
        addresses = {b.node: b.address for b in after.blocks}
        return rewrite_package(archive, {part: root}), addresses[block.node], addresses[target.node], order



def inline_offset(block, hangul):
    offset = 0
    for node in block.node.iter():
        if node is block.inline:
            return offset
        if node.tag == (HANGUL if hangul else WORD_TAG) + "t":
            offset += len(node.text or "")
    raise ValueError(UNVERIFIED)


def relocate(archive, part, root, body, source, target, edge, offset):
    node, paragraph = source.node, target.node
    modified = {paragraph}
    if source.inline is not None:
        modified.add(node)
    original = {block.node: index for index, block in enumerate(body.blocks)}
    anchor = None
    if edge == "text":
        nodes = text_nodes(paragraph, body.hangul, skip=source.inline if node is paragraph else None,
                           section_start=body.section_start(target))
        text = "".join(node.text for node in nodes)
        if type(offset) is not int or not nodes or not character_boundary(text, offset):
            raise ValueError(BOUNDARY)
        if node is paragraph and offset == inline_offset(source, body.hangul):
            raise ValueError(BOUNDARY)
        if source.kind == "table" and not 0 < offset < len(text):
            raise ValueError(BOUNDARY)
    if body.hangul:
        for changed in modified:
            remove_line_segments(changed)
    if source.inline is not None:
        if body.hangul:
            run = isolate_run_node(source.inline)
            node.remove(run)
        else:
            original_run = source.inline.getparent()
            run = original_run.makeelement(original_run.tag, attrib=dict(original_run.attrib))
            props = original_run.find(WORD_TAG + "rPr")
            if props is not None:
                run.append(deepcopy(props))
            run.append(source.inline)
            if not any(child.tag != WORD_TAG + "rPr" for child in original_run):
                node.remove(original_run)
        if edge != "text" or source.kind == "table":
            node = source.node.makeelement(source.node.tag, attrib=dict(source.node.attrib))
            if body.hangul:
                node.set("id", str(max(int(p.get("id", "0")) for p in body.parent) + 1))
                # The page break stays with the host paragraph and is not duplicated.
                if node.get("pageBreak", "0") != "0":
                    node.set("pageBreak", "0")
            else:
                for key in list(node.attrib):
                    if key.endswith(("}paraId", "}textId")):
                        del node.attrib[key]
            node.append(run)
    elif source.kind == "shape" and edge == "text":
        run = node.find(body.prefix + ("run" if body.hangul else "r"))
        node.getparent().remove(node)

    if edge == "text":
        anchor = text_anchor(paragraph, nodes, offset, body.hangul)
    if edge == "text" and source.kind == "shape":
        if anchor is None:
            paragraph.append(run)
        else:
            anchor.addprevious(run)
    elif edge == "text":
        right = paragraph.makeelement(paragraph.tag, attrib=dict(paragraph.attrib))
        if body.hangul:
            right.set("id", str(max(int(p.get("id", "0")) for p in body.parent) + 1))
            # Only the first half of a split paragraph starts the page.
            if right.get("pageBreak", "0") != "0":
                right.set("pageBreak", "0")
        if not body.hangul:
            for key in list(right.attrib):
                if key.endswith(("}paraId", "}textId")):
                    del right.attrib[key]
            if (props := paragraph.find(WORD_TAG + "pPr")) is not None:
                right.append(deepcopy(props))
        right.extend(paragraph[paragraph.index(anchor):])
        paragraph.addnext(right)
        right.addprevious(node)
    elif edge == "before":
        paragraph.addprevious(node)
    else:
        paragraph.addnext(node)
    result = Body(root, body.section)
    if source.kind == "shape" and edge == "text":
        moved = next((block for block in result.inline if block.inline is run[-1]), None)
    else:
        moved = next((block for block in result.blocks if block.node is node), None)
    if moved is None:
        raise ValueError(UNVERIFIED)
    new_target = next((block.address for block in result.blocks if block.node is paragraph), None)
    order = [original.get(child) if child not in modified else None for child in body.parent]
    return rewrite_package(archive, {part: root}), moved.address, new_target, order

def hwp_paragraph_records(content):
    """Group raw HWP records by level-zero paragraph headers, retaining nested records."""
    offset = 0
    starts = []
    while offset + 4 <= len(content):
        word = int.from_bytes(content[offset:offset + 4], "little")
        tag, level, size = word & 1023, (word >> 10) & 1023, word >> 20
        header = 4
        if size == 4095:
            if offset + 8 > len(content):
                break
            header = 8
            size = int.from_bytes(content[offset + 4:offset + 8], "little")
        if level == 0:
            if tag != 66 or size < 22:
                raise ValueError(UNVERIFIED)
            starts.append((offset, header))
        offset += header + size
    if offset != len(content) or not starts or starts[0][0] != 0:
        raise ValueError(UNVERIFIED)
    ends = [start for start, _ in starts[1:]] + [len(content)]
    return [(content[start:end], header) for (start, header), end in zip(starts, ends)]


def cfb_chain(fat, first):
    chain = []
    seen = set()
    while first != olefile.ENDOFCHAIN:
        if not 0 <= first < len(fat) or first in seen:
            raise ValueError(UNVERIFIED)
        chain.append(first)
        seen.add(first)
        first = fat[first]
    return chain


def cfb_set(file, sectors, index, value, width=4):
    sector, offset = divmod(index * width, file.sector_size)
    file.fp.seek((sectors[sector] + 1) * file.sector_size + offset)
    file.fp.write(value.to_bytes(width, "little"))


def cfb_link(file, fat_sectors, chain, new_sectors):
    links = chain[-1:] + new_sectors
    for current, following in zip(links, links[1:] + [olefile.ENDOFCHAIN]):
        cfb_set(file, fat_sectors, current, following)


def cfb_grow(file, chain, additional):
    """Extend a regular chain within the existing FAT's capacity."""
    if additional <= 0:
        return chain
    size = file.sector_size
    file.fp.seek(76)
    fat_sectors = list(file.sect2array(file.fp.read(436)))
    difat = file.first_difat_sector
    for _ in range(file.num_difat_sectors):
        *indices, difat = file.sect2array(file.getsect(difat))
        fat_sectors.extend(indices)
    fat_sectors = fat_sectors[:file.num_fat_sectors]
    if len(fat_sectors) != file.num_fat_sectors or any(
            sector >= len(file.fat) or file.fat[sector] != olefile.FATSECT for sector in fat_sectors):
        raise ValueError(UNVERIFIED)
    capacity = len(fat_sectors) * (size // 4)
    allocated = [sector for sector, entry in enumerate(file.fat) if entry == olefile.FREESECT][:additional]
    missing = additional - len(allocated)
    allocated.extend(range(len(file.fat), len(file.fat) + missing))
    if max(allocated) >= capacity:
        raise ValueError("HWP 구역을 확장할 저장 공간이 부족합니다.")
    for sector in allocated:
        file.write_sect(sector, b"")
    cfb_link(file, fat_sectors, chain, allocated)
    return chain + allocated


def write_hwp_section(file, key, before, content):
    if len(content) <= len(before):
        file.write_stream(key, content.ljust(len(before), b"\x00"))
        return
    sid = file._find(key)
    entry = file.direntries[sid]
    directory = cfb_chain(file.fat, file.first_dir_sector)
    size = file.sector_size
    if len(before) < file.minisectorcutoff:
        if len(content) >= file.minisectorcutoff:
            raise ValueError("HWP 구역의 저장 방식이 바뀌어 변경을 적용할 수 없습니다.")
        mini = file.mini_sector_size
        if file.minifat is None:
            file.loadminifat()
        mini_fat = cfb_chain(file.fat, file.minifatsect)
        stream = cfb_chain(file.minifat, entry.isectStart)
        required = (len(content) + mini - 1) // mini
        additional = required - len(stream)
        if additional > 0:
            start = (file.root.size + mini - 1) // mini
            end = start + additional
            if end > len(mini_fat) * (size // 4):
                raise ValueError("HWP 구역을 확장할 저장 공간이 부족합니다.")
            root = cfb_chain(file.fat, file.root.isectStart)
            root = cfb_grow(file, root, (end * mini + size - 1) // size - len(root))
            allocated = list(range(start, end))
            cfb_link(file, mini_fat, stream, allocated)
            stream += allocated
            cfb_set(file, directory, file.root.sid * 16 + 15, end * mini, width=8)
        else:
            root = cfb_chain(file.fat, file.root.isectStart)
        for index, sector in enumerate(stream):
            regular, offset = divmod(sector * mini, size)
            file.fp.seek((root[regular] + 1) * size + offset)
            file.fp.write(content[index * mini:(index + 1) * mini].ljust(mini, b"\x00"))
    else:
        stream = cfb_chain(file.fat, entry.isectStart)
        stream = cfb_grow(file, stream, (len(content) + size - 1) // size - len(stream))
        for index, sector in enumerate(stream):
            file.write_sect(sector, content[index * size:(index + 1) * size])
    # Each directory entry is 128 bytes; its 64-bit stream length is at byte 120.
    cfb_set(file, directory, sid * 16 + 15, len(content), width=8)


def hwp_reorder(data, section, order, converted=None):
    stream = io.BytesIO(data)
    key = ["BodyText", f"Section{section}"]
    with olefile.OleFileIO(stream, write_mode=True) as file:
        flags = int.from_bytes(file.openstream("FileHeader").read()[36:40], "little")
        compressed = flags & 1
        source = file.openstream(key).read()
        try:
            records = hwp_paragraph_records(zlib.decompress(source, -15) if compressed else source)
        except zlib.error as error:
            raise ValueError(UNVERIFIED) from error
        if converted is None:
            if len(records) != len(order) or order[0] != 0:
                raise ValueError(UNVERIFIED)
            replacements = ()
        else:
            with olefile.OleFileIO(io.BytesIO(converted)) as candidate:
                packed = candidate.openstream(key).read()
                flags = int.from_bytes(candidate.openstream("FileHeader").read()[36:40], "little")
                replacements = hwp_paragraph_records(zlib.decompress(packed, -15) if flags & 1 else packed)
            if len(replacements) != len(order) or order[0] not in (0, None):
                raise ValueError(UNVERIFIED)
        # The high bit marks the final paragraph. Preserve the count and every
        # remaining record byte, including control, cell and shape properties.
        parts = []
        if any(bool(record[header + 3] & 0x80) != (index == len(records) - 1)
               for index, (record, header) in enumerate(records)):
            raise ValueError(UNVERIFIED)
        for index, original in enumerate(order):
            record, header = replacements[index] if original is None else records[original]
            flags = record[header + 3] & 0x7f
            parts.append(record[:header + 3] + bytes([flags | (0x80 if index == len(order) - 1 else 0)])
                         + record[header + 4:])
        content = b"".join(parts)
        if compressed:
            content = zlib.compress(content, level=9, wbits=-15)
        elif len(content) < len(source):
            raise ValueError(UNVERIFIED)
        write_hwp_section(file, key, source, content)
    return stream.getvalue()


def hwp_section_patch(data, converted, section, message=UNVERIFIED, *, doc_info=False):
    """Copy the selected section, optionally including its changed style catalog."""
    keys = [["BodyText", f"Section{section}"]]
    if doc_info:
        keys.append(["DocInfo"])
    try:
        with olefile.OleFileIO(io.BytesIO(converted)) as candidate:
            flags = int.from_bytes(candidate.openstream("FileHeader").read()[36:40], "little")
            packed = [candidate.openstream(key).read() for key in keys]
        contents = [zlib.decompress(part, -15) if flags & 1 else part for part in packed]
    except (OSError, zlib.error) as error:
        raise ValueError(message) from error
    stream = io.BytesIO(data)
    for key, content in zip(keys, contents):
        # Reopen between writes because growing one stream may move the mini-stream.
        with olefile.OleFileIO(stream, write_mode=True) as file:
            if not file.exists("/".join(key)):
                raise ValueError(message)
            compressed = int.from_bytes(file.openstream("FileHeader").read()[36:40], "little") & 1
            source = file.openstream(key).read()
            if compressed:
                content = zlib.compress(content, level=9, wbits=-15)
            elif len(content) < len(source):
                raise ValueError(message)
            write_hwp_section(file, key, source, content)
    return stream.getvalue()


def verify_hwp_order(expected, reopened, section):
    part = f"Contents/section{section}.xml"
    with open_package(expected) as first, open_package(reopened) as second:
        options = {"skip": frozenset({HANGUL + "linesegarray"}), "synthetic_ids": True}
        if xml_signature(parse_part(first, part), **options) != xml_signature(parse_part(second, part), **options):
            raise ValueError(UNVERIFIED)
