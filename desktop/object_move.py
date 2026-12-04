"""Resolve and move top-level page objects without reconstructing their contents."""

import io
import math
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass

import olefile
from lxml import etree
from pypdfium2 import PdfDocument, raw

from desktop.document_objects import HANGUL, WORD_TAG
from desktop.hangul_cells import ordinary_cell, xml_signature
from desktop.shape_editor import (
    A, HWP_UNITS_PER_MM, WORD_PART, WPS, movable_neighbor, standalone_hangul_shape,
    standalone_word_shape,
)
from editing import docm_field_paragraphs, docm_has_edit_barrier, office_parts, open_package, parse_part, rewrite_package
from preview import PDFIUM_LOCK

UNSAFE = "잠김, 그룹, 중첩 또는 특수 배치가 포함된 개체는 끌어서 이동할 수 없습니다."
BOUNDARY = "현재 쪽의 같은 구역에서 표시된 본문 문단 경계에 놓으세요."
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


class Body:
    def __init__(self, root, section=None):
        self.hangul = section is not None
        self.section = section
        self.prefix = HANGUL if self.hangul else WORD_TAG
        parent = root if self.hangul else root.find(WORD_TAG + "body")
        self.blocks = []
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
            elif not self.hangul and child.tag == WORD_TAG + "tbl":
                self.blocks.append(Block((table_index,), "table", child))
                table_index += 1
            else:
                self.blocks.append(Block((), "barrier", child))

    def allowed(self, block):
        if block.kind == "barrier":
            return False
        node = block.node
        if not self.hangul:
            if (docm_has_edit_barrier(node) or any(p in self.protected for p in node.iter(WORD_TAG + "p"))
                    or next(node.iter(*(WORD_TAG + tag for tag in WORD_RANGE)), None) is not None):
                return False
            if block.kind == "table":
                return (node.find(f"{WORD_TAG}tblPr/{WORD_TAG}tblpPr") is None
                        and next(node.iterdescendants(WORD_TAG + "tbl", WORD_TAG + "drawing",
                                                      WORD_TAG + "pict", WORD_TAG + "object"), None) is None)
            if block.kind == "shape" and block.control.vml is not None:
                if block.control.vml.find("{urn:schemas-microsoft-com:office:office}lock") is not None:
                    return False
        if block.kind == "paragraph":
            return movable_neighbor(node, node, self.hangul)
        if self.hangul and block.kind == "shape":
            return block.control.find(HANGUL + "pos").get("holdAnchorAndSO", "0") == "0"
        return True

    def targets(self, source):
        position = self.blocks.index(source)
        if not self.hangul and 0 < position < len(self.blocks) - 1 and (
                self.blocks[position - 1].kind == self.blocks[position + 1].kind == "table"):
            return
        for step in (-1, 1):
            index = position + step
            while 0 <= index < len(self.blocks) and self.allowed(self.blocks[index]):
                block = self.blocks[index]
                if block.kind == "paragraph" and (not self.hangul or index != 0):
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


def hangul_table(paragraph):
    if any(paragraph.get(flag, "0") != "0" for flag in FLAGS):
        return None
    runs = [node for node in paragraph if node.tag != HANGUL + "linesegarray"]
    if len(runs) != 1 or runs[0].tag != HANGUL + "run" or len(runs[0]) != 1:
        return None
    table = runs[0][0]
    if (table.tag != HANGUL + "tbl" or table.get("lock", "0") != "0"
            or table.get("groupLevel", "0") != "0"):
        return None
    pos, size = table.find(HANGUL + "pos"), table.find(HANGUL + "sz")
    if (pos is None or size is None or size.get("protect", "0") != "0"
            or any(size.get(key) != "ABSOLUTE" for key in ("heightRelTo", "widthRelTo"))
            or pos.get("holdAnchorAndSO", "0") != "0"):
        return None
    inline = pos.get("treatAsChar") == "1"
    anchored = (table.get("textWrap") == "TOP_AND_BOTTOM"
                and pos.get("vertRelTo") == "PARA" and pos.get("vertAlign") == "TOP"
                and pos.get("vertOffset", "0") == "0" and pos.get("allowOverlap", "0") == "0")
    if (not (inline or anchored) or next(table.iterdescendants(HANGUL + "tbl"), None) is not None
            or any(not ordinary_cell(cell) for cell in table.iter(HANGUL + "tc"))):
        return None
    return table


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
    return part, root, Body(root, section)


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
            properties = block.node.find(f".//{WPS}spPr")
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
        if not any(b.kind == "table" or b.kind == "shape" and body.allowed(b) for b in body.blocks):
            return None, {}
        for index, block in enumerate(body.blocks):
            if index >= 4096:
                break
            if block.kind != "table" and not body.allowed(block):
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
    for block in body.blocks:
        if block.kind != "shape":
            continue
        _, pi = block.address
        control = [item for item in items if item["paraIndex"] == pi and item["kind"] == "shape"]
        lines = [node for node in children if node["type"] == "TextLine" and node.get("pi") == pi]
        if (pi not in full or len(control) != 1 or control[0].get("controlIndex") != 0
                or len(lines) != 1 or len(lines[0].get("children", [])) != 1):
            continue
        run = lines[0]["children"][0]
        anchor = run["bbox"]
        if run["type"] != "TextRun" or run.get("pi") != pi or run.get("text") != "" or anchor["w"] != 0:
            continue
        size = block.control.find(HANGUL + "sz")
        w, h = (int(size.get(key)) * 96 / (25.4 * HWP_UNITS_PER_MM) for key in ("width", "height"))
        kind = block.control.tag.removeprefix(HANGUL).capitalize()
        shape_anchors[block.address] = (kind, (anchor["x"] - w, anchor["y"], w, h))

    # The renderer exports shapes without pi/ci. A standalone inline control has a
    # zero-width run at its right edge. Bind only a one-to-one geometric match.
    matches = defaultdict(list)
    for index, node in enumerate(rendered["children"]):
        if node["type"] not in ("Rect", "Ellipse", "Polygon"):
            continue
        coords = tuple(node["bbox"][key] for key in ("x", "y", "w", "h"))
        for address, (_, expected) in shape_anchors.items():
            if all(abs(a - b) <= .21 for a, b in zip(coords, expected)):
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


def page_moves(body, boxes):
    moves = []
    for block in body.blocks:
        if block.kind not in ("shape", "table"):
            continue
        if (box := boxes.get((block.kind, block.address))) is None:
            continue
        targets = []
        move = {"kind": block.kind, "address": list(block.address), "box": box, "targets": targets}
        if body.allowed(block):
            for target, edge in body.targets(block):
                if (rect := boxes.get((target.kind, target.address))) is not None:
                    targets.append({"address": list(target.address), "edge": edge,
                                    "line": [min(rect[0], box[0]), rect[1 if edge == "before" else 3],
                                             max(rect[2], box[2])]})
        else:
            move["reason"] = UNSAFE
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


def reorder(data, kind, address, destination, edge, *, section=None):
    with open_package(data) as archive:
        part, root, body = source_body(archive, section)
        block = next((b for b in body.blocks if b.kind == kind and b.address == tuple(address)), None)
        if block is None or not body.allowed(block):
            raise ValueError(UNSAFE)
        target = next((b for b, side in body.targets(block) if side == edge and b.address == tuple(destination)),
                      None)
        if target is None:
            raise ValueError(BOUNDARY)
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


def write_hwp_section(file, key, before, content):
    if len(content) <= len(before):
        file.write_stream(key, content.ljust(len(before), b"\x00"))
        return
    # OleFileIO's writer uses the existing sector chain. A growing stream can
    # consume the unused bytes in the last sector without reallocating it.
    mini = len(before) < file.minisectorcutoff
    sector_size = file.mini_sector_size if mini else file.sector_size
    capacity = ((len(before) + sector_size - 1) // sector_size) * sector_size
    if len(content) > capacity or (mini and len(content) >= file.minisectorcutoff):
        raise ValueError("이 HWP 구역의 저장 공간에 이동 결과를 보존할 수 없습니다.")
    sid = file._find(key)
    entry = file.direntries[sid]
    entry.size = len(content)
    file.write_stream(key, content)
    # CFB directory entries are 128 bytes and their stream-size field starts
    # at byte 120. Directory sectors are stored in the ordinary FAT chain.
    skip, offset = divmod(sid * 128 + 120, file.sector_size)
    sector = file.first_dir_sector
    for _ in range(skip):
        sector = file.fat[sector]
    block = file.getsect(sector)
    file.write_sect(sector, block[:offset] + len(content).to_bytes(8, "little") + block[offset + 8:])


def hwp_reorder(data, section, order):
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
        if len(records) != len(order) or order[0] != 0:
            raise ValueError(UNVERIFIED)
        # The high bit marks the final paragraph. Preserve the count and every
        # remaining record byte, including control, cell and shape properties.
        parts = []
        if any(bool(record[header + 3] & 0x80) != (index == len(records) - 1)
               for index, (record, header) in enumerate(records)):
            raise ValueError(UNVERIFIED)
        for index, original in enumerate(order):
            record, header = records[original]
            flags = record[header + 3] & 0x7f
            parts.append(record[:header + 3] + bytes([flags | (0x80 if index == len(order) - 1 else 0)])
                         + record[header + 4:])
        content = b"".join(parts)
        if compressed:
            content = zlib.compress(content, level=9, wbits=-15)
        write_hwp_section(file, key, source, content)
    return stream.getvalue()


def verify_hwp_order(expected, reopened, section):
    part = f"Contents/section{section}.xml"
    with open_package(expected) as first, open_package(reopened) as second:
        options = {"skip": frozenset({HANGUL + "linesegarray"}), "synthetic_ids": True}
        if xml_signature(parse_part(first, part), **options) != xml_signature(parse_part(second, part), **options):
            raise ValueError(UNVERIFIED)
