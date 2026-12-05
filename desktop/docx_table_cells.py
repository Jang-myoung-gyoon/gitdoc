"""Map top-level Word cells to the paginated renderer and edit plain cell runs."""

from collections import defaultdict
from ctypes import byref, c_int, c_uint
from pathlib import Path

from lxml import etree
from pypdfium2 import PdfDocument, raw

from desktop.document_objects import WORD_TAG as W, word_body_tables
from editing import (
    WORD_PART, XML_SPACE, docm_has_edit_barrier, docx_paragraph_runs, office_blocks, office_parts, office_run_text,
    open_package, parse_part, rewrite_package,
)
from preview import PDFIUM_LOCK, convert, page_dimensions

UNSAFE_CELL = "병합·보호·중첩되었거나 화면에서 위치를 확인할 수 없는 셀입니다."


def editable_paragraphs(cell):
    paragraphs = cell.findall(W + "p")
    if (not paragraphs or any(node.tag not in (W + "tcPr", W + "p") for node in cell)
            or docm_has_edit_barrier(cell)
            or any(node.tag in {W + name for name in ("gridSpan", "vMerge", "hMerge", "textDirection",
                                                     "numPr", "bidi", "rtl", "framePr")}
                   for node in cell.iter())):
        return None
    return paragraphs


def cell_runs(cell):
    paragraphs = editable_paragraphs(cell)
    if paragraphs is None or len(paragraphs) != 1:
        return None
    paragraph = paragraphs[0]
    runs = paragraph.findall(W + "r")
    if (any(node.tag not in (W + "pPr", W + "r") for node in paragraph)
            or any(node.tag not in (W + "rPr", W + "t") for run in runs for node in run)):
        return None
    return paragraph, [node for run in runs for node in run.findall(W + "t")]


def cells(root):
    table_properties = {W + "tblPr", W + "tblGrid"}
    row_properties = {W + "trPr", W + "tblPrEx"}
    for index, table in enumerate(word_body_tables(root)):
        rows = table.findall(W + "tr")
        columns = len(table.findall(f"{W}tblGrid/{W}gridCol"))
        regular = (columns > 0 and table.find(f"{W}tblPr/{W}tblpPr") is None
                   and all(child.tag == W + "tr" or
                           child.tag in table_properties and not docm_has_edit_barrier(child) for child in table)
                   and all(len(row.findall(W + "tc")) == columns
                           and row.find(f"{W}trPr/{W}gridBefore") is None
                           and row.find(f"{W}trPr/{W}gridAfter") is None
                           and all(child.tag == W + "tc" or child.tag in row_properties
                                   and not docm_has_edit_barrier(child) for child in row) for row in rows))
        for r, row in enumerate(rows):
            for c, cell in enumerate(row.findall(W + "tc")):
                yield index, (r, c), cell, regular


def writable(archive):
    office_parts(archive, "docx")
    if any(name.lower().startswith("_xmlsignatures/") for name in archive.namelist()):
        raise ValueError(UNSAFE_CELL)
    if "word/settings.xml" in archive.namelist():
        settings = parse_part(archive, "word/settings.xml")
        if settings.find(W + "writeProtection") is not None:
            raise ValueError(UNSAFE_CELL)


def solid_paths(page):
    channels = [c_uint() for _ in range(4)]
    fill, stroke = c_int(), c_int()
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]):
        if (raw.FPDFPath_GetDrawMode(obj, byref(fill), byref(stroke))
                and fill.value != raw.FPDF_FILLMODE_NONE
                and raw.FPDFPageObj_GetFillColor(obj, *channels) and channels[3].value == 255):
            red, green, blue, _ = (channel.value for channel in channels)
            yield (red << 16 | green << 8 | blue), obj


def probe_boxes(data, folder: Path, rendered):
    """Paint IDs into a throwaway render to resolve even empty and borderless cells."""
    with PDFIUM_LOCK, PdfDocument(rendered) as document:
        used_colors = {color for page in document for color, _ in solid_paths(page)}
    colors = ((0x37a9c3 + index * 0x79e357) & 0xffffff for index in range(1 << 24))
    unused_colors = (color for color in colors if color not in used_colors)
    with open_package(data) as archive:
        root = parse_part(archive, WORD_PART)
        try:
            writable(archive)
            paragraph_ids = {
                part.getroottree().getpath(part): (identity, "".join(map(office_run_text, runs)), order)
                for order, (identity, _, path, _, _, part, runs) in enumerate(
                    office_blocks(archive, "docx", include_empty="stable"))
                if path == WORD_PART and docx_paragraph_runs(part) is not None
            }
        except ValueError:
            paragraph_ids = {}
        markers = {}
        for ordinal, (table, coordinate, cell, regular) in enumerate(cells(root)):
            if ordinal == 4096:
                return {}
            color = next(unused_colors, None)
            if color is None:
                return {}
            paragraphs = (editable_paragraphs(cell) or ()) if regular else ()
            targets = [paragraph_ids.get(root.getroottree().getpath(p)) for p in paragraphs]
            if None in targets:
                targets = []
            word_id, value = targets[0][:2] if len(targets) == 1 and cell_runs(cell) is not None else (None, None)
            if value and (len(value) > 20000 or any(ord(char) < 32 for char in value)):
                value = None
            markers[color] = table, coordinate, value, word_id, targets
            props = cell.find(W + "tcPr")
            if props is None:
                props = etree.Element(W + "tcPr")
                cell.insert(0, props)
            shade = props.find(W + "shd")
            if shade is not None:
                props.remove(shade)
            shade = etree.Element(W + "shd", {W + "val": "clear", W + "fill": f"{color:06X}"})
            later = {W + name for name in ("noWrap", "tcMar", "textDirection", "tcFitText",
                                           "vAlign", "hideMark", "headers", "cellIns",
                                           "cellDel", "cellMerge", "tcPrChange")}
            props.insert(next((i for i, item in enumerate(props) if item.tag in later), len(props)), shade)
        if not markers:
            return {}
        source = folder / "cell-probe.docx"
        source.write_bytes(rewrite_package(archive, {WORD_PART: root}))
    pdf = folder / "cell-probe.pdf"
    convert(source, pdf, "docx")
    sizes = page_dimensions(pdf)
    if sizes != page_dimensions(rendered):
        return {}
    hits = defaultdict(set)
    with PDFIUM_LOCK, PdfDocument(pdf) as document:
        for i, (width, height) in enumerate(sizes):
            page = document[i]
            for key, obj in solid_paths(page):
                if key not in markers:
                    continue
                left, bottom, right, top = obj.get_bounds()
                x1, y1, x2, y2 = c_int(), c_int(), c_int(), c_int()
                if not (raw.FPDF_PageToDevice(page, 0, 0, 10000, 10000, 0, left, top, x1, y1)
                        and raw.FPDF_PageToDevice(page, 0, 0, 10000, 10000, 0, right, bottom, x2, y2)):
                    continue
                if width > 0 and height > 0 and 0 <= x1.value < x2.value <= 10000 and 0 <= y1.value < y2.value <= 10000:
                    hits[key].add((i + 1, tuple(value.value / 10000 for value in (x1, y1, x2, y2))))
    result = defaultdict(list)
    for color, positions in hits.items():
        table, coordinate, value, word_id, targets = markers[color]
        for page, box in sorted(positions):
            result[page].append((table, {"coordinate": list(coordinate), "box": box,
                                         "text": value if len(positions) == 1 else None,
                                         "word_id": word_id,
                                         "paragraphs": targets if len(positions) == 1 else []}))
    return result


def replace(data, table, coordinate, original, edits):
    from desktop.cell_text import apply_run_edits

    with open_package(data) as archive:
        writable(archive)
        root = parse_part(archive, WORD_PART)
        for index, key, cell, regular in cells(root):
            if (index, key) != (table, coordinate):
                continue
            target = cell_runs(cell) if regular else None
            if target is None:
                break
            paragraph, runs = target
            if not runs:
                run = paragraph.find(W + "r")
                if run is None:
                    run = etree.SubElement(paragraph, W + "r")
                runs = [etree.SubElement(run, W + "t")]
            apply_run_edits(runs, original, edits)
            for node in runs:
                if (node.text or "").strip() != (node.text or ""):
                    node.set(XML_SPACE, "preserve")
            return rewrite_package(archive, {WORD_PART: root})
    raise ValueError(UNSAFE_CELL)
