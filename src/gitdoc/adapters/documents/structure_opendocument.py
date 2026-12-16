"""Limited native evidence for OpenDocument and HWPX packages."""

import re
from collections import Counter

from delimited import address
from extract import ODF, ODF_DRAW, ODF_OFFICE, ODF_TABLE, ODF_TEXT, odt_paragraph_text
from .structure_source import ExtractionLimit, MAX_CELLS, cell, embedded_path, small_int, tag

XLINK = "{http://www.w3.org/1999/xlink}"
SVG = ODF.format("svg-compatible")
PRESENTATION = ODF.format("presentation")
HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def odf_text(node):
    parts, length = [], 0
    for text in odt_paragraph_text(node):
        length += len(text)
        if length > 200000:
            raise ExtractionLimit("OpenDocument paragraph exceeds the text limit.")
        parts.append(text)
    return "".join(parts)


def odf_labels(paragraphs):
    lines, length = [], 0
    for paragraph in paragraphs:
        label = odf_text(paragraph)
        length += len(label) + 1
        if length > 200000:
            raise ExtractionLimit("OpenDocument label or cell exceeds the text limit.")
        lines.append(label)
    return "\n".join(lines)


def odf_table(table, source, out, *, worksheet=False):
    # Preserve the order of stored direct rows, header rows and row groups.
    rows = []
    pending = [(node, False) for node in reversed(table)]
    while pending:
        node, header = pending.pop()
        kind = tag(node)
        if kind == "table-row":
            rows.append((node, header))
        elif kind in ("table-header-rows", "table-rows", "table-row-group"):
            pending.extend((child, header or kind == "table-header-rows") for child in reversed(node))
    cells, merges, headers = [], [], []
    row = 1
    for row_node, header in rows:
        row_count = small_int(row_node.get(ODF_TABLE + "number-rows-repeated"), limit=1048576)
        entries = []
        col = 1
        for node in row_node:
            if node.tag not in (ODF_TABLE + "table-cell", ODF_TABLE + "covered-table-cell"):
                continue
            repeated = small_int(node.get(ODF_TABLE + "number-columns-repeated"))
            paras = node.findall(ODF_TEXT + "p")
            label = odf_labels(paras)
            value_type = node.get(ODF_OFFICE + "value-type")
            value = next((node.get(ODF_OFFICE + name) for name in ("value", "date-value", "time-value",
                         "boolean-value", "string-value") if node.get(ODF_OFFICE + name) is not None), None)
            formula = node.get(ODF_TABLE + "formula")
            covered = node.tag == ODF_TABLE + "covered-table-cell"
            row_span = small_int(node.get(ODF_TABLE + "number-rows-spanned"))
            col_span = small_int(node.get(ODF_TABLE + "number-columns-spanned"))
            if paras or value is not None or covered or formula or row_span > 1 or col_span > 1 or not worksheet:
                entries.append((col, repeated, {
                    "value": label if value is None and paras else value,
                    "display": label if paras or value is None else None,
                    "formula": formula, "value_type": value_type, "covered": covered,
                    "row_span": row_span, "column_span": col_span}))
            col += repeated
        if entries or header:
            count = row_count * (sum(entry[1] for entry in entries) + int(header))
            if count + len(cells) + len(headers) > MAX_CELLS:
                raise ExtractionLimit("OpenDocument table exceeds the repeated cell limit.")
            for r in range(row, row + row_count):
                if header:
                    headers.append(r)
                for column, repeated, metadata in entries:
                    for c in range(column, column + repeated):
                        addr = address(r - 1, c - 1)
                        cells.append({"address": addr, "row": r, "column": c, **metadata})
                        if metadata["row_span"] > 1 or metadata["column_span"] > 1:
                            merges.append({"anchor": addr, "row_span": metadata["row_span"],
                                           "column_span": metadata["column_span"]})
        row += row_count
        if row > 1048577:
            raise ExtractionLimit("OpenDocument table exceeds the row limit.")
    out.emit("table", source, native=table.get(XML_ID) or (source.get("sheet") if worksheet else None),
             cells=cells, merges=merges, header_rows=headers, evidence="native_table", structure_support="partial")


ODF_SHAPES = {ODF_DRAW + name for name in ("custom-shape", "rect", "ellipse", "circle", "line",
                                          "connector", "path", "polygon", "polyline")}


def odf_objects(root, package, source, out, *, visuals_only=False, section_counter=None):
    identities = Counter(node.get(ODF_DRAW + "id") or node.get(XML_ID)
                         for node in root.iter() if node.tag in ODF_SHAPES)
    shape_ids = {identity for identity, count in identities.items() if identity and count == 1}
    pending = [(node, None, source) for node in reversed(root)]
    while pending:
        node, depth, location = pending.pop()
        if node.tag in (ODF_TEXT + "tracked-changes", ODF_OFFICE + "annotation", ODF_TEXT + "note",
                        PRESENTATION + "notes"):
            continue
        if node.tag in (ODF_TEXT + "p", ODF_TEXT + "h") and not visuals_only:
            text = odf_text(node)
            kind = "heading" if node.tag == ODF_TEXT + "h" else ("list_item" if depth is not None else "paragraph")
            fields = {}
            if kind == "heading":
                fields["level"] = small_int(node.get(ODF_TEXT + "outline-level"))
            elif kind == "list_item":
                fields["level"] = depth
            identity = node.get(XML_ID)
            origin = {**location, "paragraph_id": identity} if identity else location
            out.emit(kind, origin, native=identity, text=text, evidence="native_text", **fields)
        if node.tag == ODF_TABLE + "table" and not visuals_only:
            odf_table(node, location, out)
            odf_objects(node, package, location, out, visuals_only=True)
            continue
        if node.tag in ODF_SHAPES:
            identity = node.get(ODF_DRAW + "id") or node.get(XML_ID)
            nodes = [{"id": identity, "shape_type": tag(node), "label": odf_labels(
                node.findall(f".//{ODF_TEXT}p"))}]
            native = (f"{location.get('sheet') or location.get('slide_id') or 'body'}:{identity}"
                      if identity in shape_ids else None)
            endpoints = [node.get(ODF_DRAW + name) for name in ("start-shape", "end-shape")]
            edges = []
            if node.tag == ODF_DRAW + "connector":
                edges.append({"id": identity, "from_id": endpoints[0] if endpoints[0] in shape_ids else None,
                              "to_id": endpoints[1] if endpoints[1] in shape_ids else None})
            out.emit("diagram", {**location, "anchor": odf_anchor(node)}, native=native, nodes=nodes, edges=edges,
                     confirmed_labels=[], relationship_support="partial", evidence="opendocument_shapes")
            continue
        if node.tag == ODF_DRAW + "frame":
            image = node.find(ODF_DRAW + "image")
            if image is not None:
                from_part = location["part"]
                path = embedded_path(from_part, image.get(XLINK + "href"))
                identity = node.get(ODF_DRAW + "id") or node.get(XML_ID)
                package.image(path, out, {**location, "shape_id": identity, "anchor": odf_anchor(node)},
                              native=identity,
                              alt_text=node.findtext(SVG + "desc"), title=node.findtext(SVG + "title"))
                continue
        if node.tag == ODF_TEXT + "list":
            depth = 0 if depth is None else depth + 1
        if node.tag == ODF_TEXT + "section" and section_counter is not None:
            location = {**location, "section": next(section_counter), "section_name": node.get(ODF_TEXT + "name")}
        pending.extend((child, depth, location) for child in reversed(node))


def odf_anchor(node):
    return {tag_number: node.get(SVG + tag_number) for tag_number in ("x", "y", "width", "height")
            if node.get(SVG + tag_number) is not None}


def opendocument(package, extension, out):
    part = "content.xml"
    content = package.xml(part)
    kind = {"odt": "text", "odp": "presentation", "ods": "spreadsheet"}[extension]
    root = content.find(f"./{ODF_OFFICE}body/{ODF_OFFICE}{kind}")
    if root is None:
        raise ValueError("OpenDocument body is missing.")
    source = {"part": part}
    if extension == "ods":
        for table in root.findall(ODF_TABLE + "table"):
            location = {**source, "sheet": table.get(ODF_TABLE + "name")}
            odf_table(table, location, out, worksheet=True)
            odf_objects(table, package, location, out, visuals_only=True)
    elif extension == "odp":
        for number, slide in enumerate(root.findall(ODF_DRAW + "page"), 1):
            odf_objects(slide, package, {**source, "slide": number,
                                       "slide_id": slide.get(ODF_DRAW + "id") or slide.get(XML_ID)}, out)
    else:
        # Reserve section 1 for the body outside named sections.
        odf_objects(root, package, {**source, "section": 1}, out, section_counter=iter(range(2, 450002)))


def hwp_text(node):
    pieces = []
    for item in node.findall(f"./{HP}run/{HP}t"):
        pieces.append(item.text or "")
        for token in item:
            pieces.append({"lineBreak": "\n", "tab": "\t", "hyphen": "-", "nbSpace": "\xa0",
                           "fwSpace": "\u3000"}.get(tag(token), ""))
            pieces.append(token.tail or "")
    return "".join(pieces)


def hangul_table(node, source, out, native):
    cells, merges, headers = [], [], set()
    for entry in node.findall(f"./{HP}tr/{HP}tc"):
        if len(cells) >= MAX_CELLS:
            raise ExtractionLimit("HWPX table exceeds the cell limit.")
        coordinates, span = entry.find(HP + "cellAddr"), entry.find(HP + "cellSpan")
        if coordinates is None:
            out.unreadable(source, "table", "cell_coordinates_unavailable")
            continue
        row = small_int(coordinates.get("rowAddr"), 0) + 1
        col = small_int(coordinates.get("colAddr"), 0) + 1
        addr = address(row - 1, col - 1)
        value = "\n".join(hwp_text(p) for p in entry.findall(f"./{HP}subList/{HP}p"))
        cells.append(cell(addr, row, col, value, value))
        if entry.get("header") in ("1", "true"):
            headers.add(row)
        if span is not None:
            row_span, col_span = small_int(span.get("rowSpan")), small_int(span.get("colSpan"))
            if row_span > 1 or col_span > 1:
                merges.append({"anchor": addr, "row_span": row_span, "column_span": col_span})
    cells.sort(key=lambda item: (item["row"], item["column"]))
    out.emit("table", source, native=native, cells=cells, merges=merges, header_rows=sorted(headers),
             evidence="native_table", structure_support="partial")


def hangul(package, out):
    package_part = "Contents/content.hpf"
    manifest = package.xml(package_part)
    paths = {}
    for item in manifest.findall(".//{*}manifest/{*}item"):
        href = item.get("href", "")
        path = embedded_path("", href)
        paths[item.get("id")] = path if path in package.names else embedded_path(package_part, href)
    sections = sorted((path for path in package.names if re.fullmatch(r"Contents/section\d+\.xml", path)),
                      key=lambda path: int(re.search(r"\d+", path)[0]))
    if not sections:
        raise ValueError("HWPX section parts are missing.")
    for index, part in enumerate(sections, 1):
        root = package.xml(part)
        source = {"part": part, "section": index}
        for node in root.findall(HP + "p"):
            paragraph_id = node.get("id")
            text = hwp_text(node)
            objects = [child for child in node.findall(f"./{HP}run/*")
                       if tag(child) in ("tbl", "pic", "rect", "line", "ellipse", "polygon", "container",
                                         "connectLine", "drawingObject", "textbox")]
            if text or not objects:
                out.emit("paragraph", {**source, "paragraph_id": paragraph_id},
                         native=f"{part}:{paragraph_id}" if paragraph_id else None,
                         text=text, evidence="native_text")
            for item in objects:
                identity = item.get("id")
                native = f"{part}:{identity}" if identity else None
                location = {**source, "paragraph_id": paragraph_id, "object_id": identity}
                if tag(item) == "tbl":
                    hangul_table(item, location, out, native)
                elif tag(item) == "pic":
                    image = item.find(".//{*}img")
                    path = paths.get(image.get("binaryItemIDRef")) if image is not None else None
                    package.image(path, out, {**location, "image_part": path}, native=native,
                                  alt_text=item.findtext("./{*}shapeComment"))
                else:
                    labels = [hwp_text(p) for p in item.findall(f".//{HP}p")]
                    anchor = item.find(f"./{HP}pos")
                    if anchor is not None:
                        location["anchor"] = dict(anchor.attrib)
                    out.emit("diagram", location, native=native, nodes=[{
                        "id": identity, "shape_type": tag(item), "label": "\n".join(labels)}], edges=[],
                        confirmed_labels=[], relationship_support="unsupported", evidence="native_shape")
