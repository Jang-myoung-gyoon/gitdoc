"""Read native Word paragraphs, DrawingML shapes and spreadsheet cells from local OPC parts."""

import math
import re
from decimal import Decimal, ROUND_HALF_UP, localcontext
from collections import Counter
from itertools import groupby

from delimited import address
from extract import ZIP_MARKERS
from .structure_source import ExtractionLimit, MAX_CELLS, cell, small_int, tag

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def paragraph(node, namespace):
    """Read runs in source order, excluding stored deletions and embedded subdocuments."""
    pieces = []
    pending = [node]
    while pending:
        element = pending.pop()
        if element.tag == namespace + "t":
            pieces.append(element.text or "")
        elif element.tag == namespace + "tab":
            pieces.append("\t")
        elif element.tag in (namespace + "br", namespace + "cr"):
            if element.get(W + "type") not in ("page", "column"):
                pieces.append("\n")
        elif element.tag not in (W + "del", W + "drawing", W + "pict", W + "object",
                                  W + "txbxContent", W + "moveFrom"):
            pending.extend(reversed(element))
    return "".join(pieces)


def word_table(table, source, out):
    cells, merges, headers, objects, active = [], [], [], [], {}
    for row, element in enumerate(table.findall(W + "tr"), 1):
        header = element.find(f"./{W}trPr/{W}tblHeader")
        if header is not None and header.get(W + "val") not in ("false", "0", "off"):
            headers.append(row)
        offset = element.find(f"./{W}trPr/{W}gridBefore")
        col = 1 + (small_int(offset.get(W + "val"), 0) if offset is not None else 0)
        next_active = {}
        for entry in element.findall(W + "tc"):
            properties = entry.find(W + "tcPr")
            span = properties.find(W + "gridSpan") if properties is not None else None
            width = max(1, small_int(span.get(W + "val"))) if span is not None else 1
            vertical = properties.find(W + "vMerge") if properties is not None else None
            if len(cells) >= MAX_CELLS:
                raise ExtractionLimit("Word table exceeds the cell limit.")
            value = "\n".join(paragraph(p, W) for p in entry.findall(W + "p"))
            anchor = address(row - 1, col - 1)
            cells.append(cell(anchor, row, col, value, value, column_span=width))
            objects.append((entry, {**source, "cell": anchor}))
            if vertical is not None and vertical.get(W + "val") == "restart":
                merge = {"anchor": anchor, "row_span": 1, "column_span": width}
                next_active[col, width] = merge
                merges.append(merge)
            elif vertical is not None and (merge := active.get((col, width))) is not None:
                merge["row_span"] += 1
                next_active[col, width] = merge
                cells[-1]["merged_into"] = merge["anchor"]
            elif width > 1:
                merges.append({"anchor": anchor, "row_span": 1, "column_span": width})
            col += width
        active = next_active
    out.emit("table", source, cells=cells, merges=merges, header_rows=headers,
             evidence="native_table", structure_support="partial")
    return objects


def word_objects(node, package, relationships, source, out):
    # Prefer the primary Choice over its fallback drawing, which represents the same object.
    pending = [node]
    while pending:
        current = pending.pop()
        kind = tag(current)
        if current.tag in (W + "del", W + "moveFrom"):
            continue
        if kind == "AlternateContent":
            chosen = current.find("{*}Choice")
            if chosen is None:
                chosen = current.find("{*}Fallback")
            if chosen is not None:
                pending.append(chosen)
            continue
        if current.tag == W + "drawing":
            location = next(iter(current), current)
            properties = location.find("./{*}docPr")
            ext = location.find("./{*}extent")
            origin = {**source, "anchor": {"type": tag(location)}}
            if properties is not None and properties.get("id"):
                origin["anchor"]["object_id"] = properties.get("id")
            if ext is not None:
                origin["anchor"]["extent_emu"] = [ext.get("cx"), ext.get("cy")]
            metadata = ({} if properties is None else
                        {"alt_text": properties.get("descr"), "title": properties.get("title")})
            images = current.findall(f".//{A}blip")
            for image in images:
                identity = origin["anchor"].get("object_id") if len(images) == 1 else None
                package.image(relationships.get(image.get(R + "embed")), out, origin,
                              native=identity, **metadata)
            graphic = current.find(f".//{A}graphicData")
            if graphic is not None:
                data_ref = graphic.find("./{*}relIds")
                path = relationships.get(data_ref.get(R + "dm")) if data_ref is not None else None
                if path in package.names:
                    smartart(package.xml(path), {**origin, "data_part": path}, out)
                elif not images:
                    labels = [paragraph(p, W) for p in graphic.findall(f".//{W}p")]
                    shapes = [shape for shape in graphic.iter() if tag(shape) in ("wsp", "wgp", "cxnSp")]
                    nodes = [{"id": None, "shape_type": tag(shape), "geometry": geometry(shape),
                              "label": ""} for shape in shapes]
                    out.emit("diagram", origin, nodes=nodes, edges=[], confirmed_labels=labels,
                             relationship_support="unsupported", evidence="native_shape" if nodes else "native_anchor")
            continue
        if current.tag == W + "pict":
            for image in current.findall(".//{*}imagedata"):
                package.image(relationships.get(image.get(R + "id")), out, source,
                              alt_text=image.get("{urn:schemas-microsoft-com:office:office}title"))
            shapes = [shape for shape in current if tag(shape) in ("shape", "rect", "roundrect", "oval", "line",
                                                                  "polyline", "group")
                      and shape.find(".//{*}imagedata") is None]
            for shape in shapes:
                labels = [paragraph(p, W) for p in shape.findall(f".//{W}p")]
                out.emit("diagram", source, nodes=[{"id": shape.get("id"), "shape_type": tag(shape),
                                                    "geometry": {"vml_style": shape.get("style")}}],
                         edges=[], confirmed_labels=labels, relationship_support="unsupported", evidence="vml_shape")
            continue
        pending.extend(reversed(current))


def smartart(root, source, out):
    nodes = [{"id": point.get("modelId"), "shape_type": point.get("type", "node"),
              "label": "\n".join(paragraph(p, A) for p in point.findall(f".//{A}p"))}
             for point in root.findall("./{*}ptLst/{*}pt") if point.get("modelId")]
    ids = {node["id"] for node in nodes}
    edges = [{"id": connection.get("modelId"), "from_id": connection.get("srcId"),
              "to_id": connection.get("destId"), "type": connection.get("type", "parOf")}
             for connection in root.findall("./{*}cxnLst/{*}cxn")
             if connection.get("srcId") in ids and connection.get("destId") in ids]
    out.emit("diagram", source, nodes=nodes, edges=edges, confirmed_labels=[],
             relationship_support="partial", evidence="smartart_data_model")


def word(package, extension, out):
    part = ZIP_MARKERS[extension]
    body = package.xml(part).find(W + "body")
    if body is None:
        raise ValueError("Word document body is missing.")
    related = package.relationships(part)
    styles_part = "word/styles.xml"
    styles = {}
    if styles_part in package.names:
        styles = {item.get(W + "styleId"): item for item in package.xml(styles_part).findall(W + "style")}
    section = 1
    pending = list(reversed(body))
    while pending:
        node = pending.pop()
        source = {"part": part, "section": section}
        if node.tag == W + "p":
            native = node.get(W14 + "paraId")
            props = node.find(W + "pPr")
            style = ""
            level = None if props is None else props.find(W + "outlineLvl")
            if props is not None and (named := props.find(W + "pStyle")) is not None:
                style = named.get(W + "val", "") or ""
            style_props = styles[style].find(W + "pPr") if style in styles else None
            if level is None and style_props is not None:
                level = style_props.find(W + "outlineLvl")
            numbering = props.find(W + "numPr") if props is not None else None
            if numbering is None and style_props is not None:
                numbering = style_props.find(W + "numPr")
            kind = "paragraph"
            details = {}
            if style.casefold() in ("title", "subtitle") or re.fullmatch(r"Heading[1-9]", style, re.I):
                kind, details = "heading", {"style": style}
            if level is not None and level.get(W + "val") in tuple(map(str, range(9))):
                kind, details = "heading", {"level": int(level.get(W + "val")) + 1}
            elif numbering is not None:
                kind, details = "list_item", {}
                for name, key in (("numId", "list_id"), ("ilvl", "level")):
                    item = numbering.find(W + name)
                    if item is not None:
                        details[key] = item.get(W + "val")
            text = paragraph(node, W)
            if native:
                source["paragraph_id"] = native
            out.emit(kind, source, native=native, text=text, evidence="native_text", **details)
            word_objects(node, package, related, source, out)
            if props is not None and props.find(W + "sectPr") is not None:
                section += 1
        elif node.tag == W + "tbl":
            for entry, location in word_table(node, source, out):
                word_objects(entry, package, related, location, out)
        elif node.tag == W + "altChunk":
            out.unreadable(source, "text", "embedded_word_chunk_unsupported")
        elif node.tag not in (W + "del", W + "moveFrom", W + "sectPr"):
            pending.extend(reversed(node))


def picture(package, element, related, source, out, native=None):
    properties = element.find("./{*}nvPicPr/{*}cNvPr")
    blip = element.find(f"./{{*}}blipFill/{A}blip")
    anchor = geometry(element)
    if anchor:
        source = {**source, "anchor": anchor}
    package.image(related.get(blip.get(R + "embed")) if blip is not None else None, out, source, native=native,
                  alt_text=properties.get("descr") if properties is not None else None,
                  title=properties.get("title") if properties is not None else None)


def geometry(shape):
    transform = shape.find("./{*}spPr/{*}xfrm")
    if transform is None:
        transform = shape.find("./{*}xfrm")
    if transform is None:
        transform = shape.find("./{*}grpSpPr/{*}xfrm")
    if transform is None:
        return {}
    bounds = {tag(item): dict(item.attrib) for item in transform}
    return {"unit": "emu", "transform": bounds, "attributes": dict(transform.attrib)}


def slide_table(table, source, out, native):
    cells, merges = [], []
    properties = table.find(A + "tblPr")
    headers = [1] if properties is not None and properties.get("firstRow") in ("1", "true") else []
    for row, row_node in enumerate(table.findall(A + "tr"), 1):
        for col, entry in enumerate(row_node.findall(A + "tc"), 1):
            if len(cells) >= MAX_CELLS:
                raise ExtractionLimit("Presentation table exceeds the cell limit.")
            label = "\n".join(paragraph(p, A) for p in entry.findall(f"./{A}txBody/{A}p"))
            addr = address(row - 1, col - 1)
            cells.append(cell(addr, row, col, label, label))
            row_span = small_int(entry.get("rowSpan"))
            col_span = small_int(entry.get("gridSpan"))
            if entry.get("hMerge") in ("1", "true") or entry.get("vMerge") in ("1", "true"):
                cells[-1]["covered"] = True
            elif row_span > 1 or col_span > 1:
                merges.append({"anchor": addr, "row_span": row_span, "column_span": col_span})
    out.emit("table", source, native=native, cells=cells, merges=merges, header_rows=headers,
             evidence="native_table", structure_support="partial")


def drawing_shapes(tree, parents=()):
    for shape in tree:
        kind = tag(shape)
        props = shape.find("./{*}*/{*}cNvPr")
        identity = props.get("id") if props is not None else None
        if kind == "grpSp":
            group = {"id": identity, "geometry": geometry(shape)}
            yield from drawing_shapes(shape, (*parents, group))
        elif kind in ("sp", "cxnSp", "pic", "graphicFrame"):
            yield shape, props, identity, parents


def shape_paragraphs(shape):
    return shape.findall(f"./{{*}}txBody/{A}p")


def shape_role(shape):
    placeholder = shape.find("./{*}nvSpPr/{*}nvPr/{*}ph")
    kind = placeholder.get("type") if placeholder is not None else None
    if kind in ("title", "ctrTitle", "subTitle"):
        return "heading"
    properties = shape.find("./{*}nvSpPr/{*}cNvSpPr")
    if kind or (properties is not None and properties.get("txBox") in ("1", "true")):
        return "paragraph"
    return "diagram"


def shape_evidence(shape, props, identity, parents, shape_ids):
    primitive = shape.find(f"./{{*}}spPr/{A}prstGeom")
    node = {"id": identity, "shape_type": primitive.get("prst") if primitive is not None else tag(shape),
            "label": "\n".join(paragraph(p, A) for p in shape_paragraphs(shape)),
            "name": props.get("name") if props is not None else None,
            "geometry": geometry(shape), "groups": list(parents)}
    connector = shape.find("./{*}nvCxnSpPr/{*}cNvCxnSpPr")
    if connector is None:
        return node, None
    start, end = connector.find(A + "stCxn"), connector.find(A + "endCxn")
    endpoints = [item.get("id") if item is not None else None for item in (start, end)]
    return node, {"id": identity, "from_id": endpoints[0] if endpoints[0] in shape_ids else None,
                  "to_id": endpoints[1] if endpoints[1] in shape_ids else None,
                  "from_site": start.get("idx") if start is not None else None,
                  "to_site": end.get("idx") if end is not None else None}


def unique_shape_ids(items):
    return {identity for identity, count in Counter(item[2] for item in items if item[2]).items() if count == 1}


def slide_diagram(items, shape_ids, source, out, slide_id):
    nodes, edges, member_ids = [], [], []
    for shape, props, identity, parents in items:
        node, edge = shape_evidence(shape, props, identity, parents, shape_ids)
        nodes.append(node)
        member_ids.append(identity)
        if edge is not None:
            edges.append(edge)
    # A collection of stored shapes in slide order, without inferring a semantic diagram.
    native = (f"{slide_id}:shapes:{','.join(sorted(member_ids))}"
              if slide_id and all(identity in shape_ids for identity in member_ids) else None)
    out.emit("diagram", source, native=native, nodes=nodes, edges=edges, confirmed_labels=[],
             relationship_support="partial", evidence="drawingml_shapes")


def slides(package, extension, out):
    part = ZIP_MARKERS[extension]
    related = package.relationships(part)
    root = package.xml(part)
    for number, entry in enumerate(root.findall(f"./{P}sldIdLst/{P}sldId"), 1):
        path = related.get(entry.get(R + "id"))
        source = {"slide": number, "part": path or part, "slide_id": entry.get("id")}
        if path not in package.names:
            out.unreadable(source, "text", "slide_part_unavailable")
            continue
        slide = package.xml(path)
        tree = slide.find(f"./{P}cSld/{P}spTree")
        if tree is None:
            out.unreadable(source, "text", "slide_shape_tree_unavailable")
            continue
        objects = list(drawing_shapes(tree))
        shape_ids = unique_shape_ids(objects)
        links = package.relationships(path)

        def is_diagram(item):
            shape = item[0]
            return tag(shape) == "cxnSp" or (tag(shape) == "sp" and shape_role(shape) == "diagram")

        for combined, items in groupby(objects, key=is_diagram):
            if combined:
                slide_diagram(items, shape_ids, source, out, entry.get("id"))
                continue
            for shape, _, identity, parents in items:
                location = {**source, "shape_id": identity}
                if parents:
                    location["groups"] = list(parents)
                native = f"{entry.get('id')}:{identity}" if identity and entry.get("id") else None
                if tag(shape) == "pic":
                    picture(package, shape, links, location, out, native)
                elif tag(shape) == "sp":
                    location = {**location, "anchor": geometry(shape)}
                    paragraphs = shape_paragraphs(shape)
                    for item in paragraphs:
                        props = item.find(A + "pPr")
                        list_item = props is not None and any(
                            props.find(A + name) is not None for name in ("buChar", "buAutoNum", "buBlip"))
                        out.emit("list_item" if list_item else shape_role(shape), location,
                                 # DrawingML supplies an ID for the shape only.
                                 native=native if len(paragraphs) == 1 else None,
                                 text=paragraph(item, A), evidence="native_text")
                else:
                    graphic = shape.find(f".//{A}graphicData")
                    table = graphic.find(A + "tbl") if graphic is not None else None
                    if table is not None:
                        slide_table(table, {**location, "anchor": geometry(shape)}, out, native)
                    elif graphic is not None:
                        model = graphic.find("{*}relIds")
                        data_path = links.get(model.get(R + "dm")) if model is not None else None
                        if data_path in package.names:
                            smartart(package.xml(data_path), {**location, "data_part": data_path}, out)
                        else:
                            out.emit("diagram", {**location, "anchor": geometry(shape)}, native=native,
                                     nodes=[], edges=[], confirmed_labels=[], relationship_support="unsupported",
                                     evidence="native_anchor")


CELL_ADDRESS = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
SIMPLE_NUMBER_FORMAT = re.compile(r"(0{1,18})(?:\.(0{1,12}))?(%)?")


def coordinates(addr):
    match = CELL_ADDRESS.fullmatch(addr or "")
    if match is None:
        raise ValueError("Invalid spreadsheet cell address.")
    col = 0
    for digit in match[1]:
        col = col * 26 + ord(digit) - ord("A") + 1
    row = int(match[2])
    if row > 1048576 or col > 16384:
        raise ValueError("Invalid spreadsheet cell address.")
    return row, col


def xlsx_string(node):
    if node is None:
        return ""
    return "".join((child.text if tag(child) == "t" else child.findtext("{*}t")) or ""
                   for child in node if tag(child) in ("t", "r"))


def xlsx_value(node, shared, style):
    raw = node.findtext("{*}v")
    kind = node.get("t")
    if kind == "inlineStr":
        raw = xlsx_string(node.find("{*}is"))
    elif kind == "s" and raw is not None:
        index = small_int(raw, -1, limit=450000)
        if not 0 <= index < len(shared):
            raise ValueError("Invalid shared string index.")
        raw = shared[index]
    elif kind == "b" and raw in ("0", "1"):
        return raw == "1", "TRUE" if raw == "1" else "FALSE", "stored"
    if raw is None or (not raw and kind in (None, "n")):
        return None, "", "empty"
    if kind not in (None, "n"):
        return raw, raw, "stored"
    if len(raw) > 100:
        return raw, None, "unavailable"
    number = float(raw)
    if not math.isfinite(number):
        return raw, None, "unavailable"
    # Retain the native lexical value as well as a machine-readable number.
    exact = Decimal(raw)
    value = int(exact) if exact == exact.to_integral_value() and abs(exact) <= 2**53 else number
    if style in ("General", "@"):
        return value, raw, "stored_lexeme"
    match = SIMPLE_NUMBER_FORMAT.fullmatch(style)
    if match is not None and abs(exact.adjusted()) <= 100:
        decimals = len(match[2] or "")
        padding = len(match[1]) + (decimals + 1 if decimals else 0)
        with localcontext() as context:
            context.prec = 120
            magnitude = exact.copy_abs() * (100 if match[3] else 1)
            rounded = magnitude.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
        display = format(rounded, f"0{padding}.{decimals}f")
        return value, ("-" if exact < 0 else "") + display + (match[3] or ""), "formatted"
    return value, None, "unavailable"


def sheet_drawings(root, package, worksheet_links, source, out, sheet_id):
    for entry in root.findall("./{*}drawing"):
        drawing = worksheet_links.get(entry.get(R + "id"))
        if drawing not in package.names:
            out.unreadable(source, "image", "drawing_part_unavailable")
            continue
        drawing_root = package.xml(drawing)
        if tag(drawing_root) != "wsDr":
            out.unreadable({**source, "drawing_part": drawing}, "image", "drawing_part_unsupported")
            continue
        links = package.relationships(drawing)
        anchors = [(anchor, list(drawing_shapes(anchor))) for anchor in drawing_root]
        shape_ids = unique_shape_ids(item for _, items in anchors for item in items)
        for anchor, items in anchors:
            location = {**source, "drawing_part": drawing, "cell_anchor": {
                tag(item): {tag(coord): coord.text for coord in item}
                for item in anchor if tag(item) in ("from", "to")},
                "anchor_type": tag(anchor)}
            extent = {tag(item): dict(item.attrib) for item in anchor if tag(item) in ("pos", "ext")}
            if extent:
                location["drawing_extent_emu"] = extent
            for shape, props, identity, parents in items:
                native = f"{sheet_id}:{drawing}:{identity}" if sheet_id and identity in shape_ids else None
                origin = {**location, "shape_id": identity}
                if parents:
                    origin["groups"] = list(parents)
                if tag(shape) == "pic":
                    picture(package, shape, links, origin, out, native)
                elif tag(shape) in ("sp", "cxnSp"):
                    node, edge = shape_evidence(shape, props, identity, parents, shape_ids)
                    out.emit("diagram", origin, native=native, nodes=[node], edges=[edge] if edge else [],
                             confirmed_labels=[], relationship_support="partial", evidence="drawingml_shapes")
                else:
                    labels = [paragraph(p, A) for p in shape.findall(f".//{A}p")]
                    out.emit("diagram", {**origin, "anchor": geometry(shape)}, native=native,
                             nodes=[], edges=[], confirmed_labels=labels,
                             relationship_support="unsupported", evidence="drawing_anchor")


def sheets(package, extension, out):
    part = ZIP_MARKERS[extension]
    workbook_links = package.relationships(part)
    cells_path, styles_path = "xl/sharedStrings.xml", "xl/styles.xml"
    shared = []
    if cells_path in package.names:
        shared = [xlsx_string(item) for item in package.xml(cells_path).findall("./{*}si")]
    styles = []
    if styles_path in package.names:
        root = package.xml(styles_path)
        custom = {item.get("numFmtId"): item.get("formatCode", "")
                  for item in root.findall("./{*}numFmts/{*}numFmt")}
        builtins = {"1": "0", "2": "0.00", "9": "0%", "10": "0.00%"}
        styles = [custom.get(key, builtins.get(key, "General" if key == "0" else "unsupported"))
                  for item in root.findall("./{*}cellXfs/{*}xf") for key in (item.get("numFmtId", "0"),)]
    for entry in package.xml(part).findall("./{*}sheets/{*}sheet"):
        path = workbook_links.get(entry.get(R + "id"))
        sheet_id = entry.get("sheetId")
        source = {"part": path or part, "sheet": entry.get("name"), "sheet_id": sheet_id}
        if path not in package.names:
            out.unreadable(source, "table", "sheet_part_unavailable")
            continue
        root = package.xml(path)
        if tag(root) != "worksheet":
            out.unreadable(source, "table", "sheet_type_unsupported")
            continue
        # Relation IDs are local to the XML part that declares the reference.
        worksheet_links = package.relationships(path)
        cells = []
        for node in root.findall("./{*}sheetData/{*}row/{*}c"):
            if len(cells) >= MAX_CELLS:
                raise ExtractionLimit("Spreadsheet exceeds the cell limit.")
            addr = node.get("r")
            row, col = coordinates(addr)
            style_index = small_int(node.get("s"), 0)
            style = styles[style_index] if styles else "General"
            value, display, status = xlsx_value(node, shared, style)
            cells.append(cell(addr, row, col, value, display, display_status=status,
                              raw_value=node.findtext("{*}v") if node.get("t") not in ("s", "inlineStr") else None,
                              formula=node.findtext("{*}f"), number_format=style))
        cells.sort(key=lambda entry: (entry["row"], entry["column"]))
        merges = [{"range": item.get("ref")} for item in root.findall("./{*}mergeCells/{*}mergeCell")]
        header_rows, table_headers, seen_tables = set(), [], set()
        total_headers = 0
        for table in root.findall("./{*}tableParts/{*}tablePart"):
            table_path = worksheet_links.get(table.get(R + "id"))
            if table_path not in package.names:
                out.unreadable(source, "table", "table_part_unavailable")
                continue
            if table_path in seen_tables:
                continue
            seen_tables.add(table_path)
            metadata = package.xml(table_path)
            if tag(metadata) != "table":
                out.unreadable({**source, "table_part": table_path}, "table", "table_part_unsupported")
                continue
            region = metadata.get("ref", "")
            bounds = region.split(":", 1)
            row, _ = coordinates(bounds[0])
            last, _ = coordinates(bounds[-1])
            count = small_int(metadata.get("headerRowCount"))
            total_headers += count
            if total_headers > MAX_CELLS or count > last - row + 1:
                raise ExtractionLimit("Spreadsheet table headers exceed the limit or their declared range.")
            if count:
                rows = list(range(row, row + count))
                header_rows.update(rows)
                table_headers.append({"range": region, "rows": rows})
        out.emit("table", source, native=sheet_id, cells=cells, merges=merges,
                 header_rows=sorted(header_rows), table_headers=table_headers,
                 evidence="worksheet_cells", structure_support="partial")
        sheet_drawings(root, package, worksheet_links, source, out, sheet_id)
