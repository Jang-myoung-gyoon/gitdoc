"""Insert native table and drawing elements in paged document formats."""

from lxml import etree

from editing import (
    WORD, docm_field_paragraphs, docm_has_edit_barrier, office_blocks, office_parts,
    open_package, parse_part, rewrite_package,
)

WORD_TAG = f"{{{WORD}}}"
DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
DRAWING_WORD = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
WORD_SHAPE = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
VML = "urn:schemas-microsoft-com:vml"
VML_OFFICE = "urn:schemas-microsoft-com:office:office"
LEGACY_PATHS = {
    "triangle": ("5", "m10800,0l21600,21600,0,21600xe"),
    "arrow": ("13", "m0,5400l12960,5400,12960,0,21600,10800,12960,21600,12960,16200,0,16200xe"),
}
HANGUL = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
WORD_SHAPES = {"rectangle": "rect", "ellipse": "ellipse", "triangle": "triangle", "arrow": "rightArrow"}
HANGUL_SHAPES = {"rectangle": "rectangle", "ellipse": "ellipse", "triangle": "polygon", "arrow": "polygon"}
SHAPE_SIZE = (9200, 4200)


def insertion_value(operation, value, *, word_layout=False):
    if operation == "shape" and isinstance(value, str) and value in WORD_SHAPES:
        return value
    if operation == "table":
        dimensions = value
        if word_layout and isinstance(value, dict):
            dimensions = value.get("dimensions")
            fit = value.get("fit")
            width = value.get("width_mm")
            if (fit not in ("window", "contents", "fixed")
                    or (fit == "fixed" and (type(width) is not int or not 1 <= width <= 100))
                    or (fit != "fixed" and width is not None)):
                raise ValueError("표 너비 방식과 고정 열 너비(1~100mm)를 확인하세요.")
        if (isinstance(dimensions, list) and len(dimensions) == 2
                and all(type(number) is int and 1 <= number <= 12 for number in dimensions)):
            return value
    raise ValueError("도형 종류 또는 표의 행과 열(1~12)을 확인하세요.")


def word(parent, tag, **attributes):
    return etree.SubElement(parent, WORD_TAG + tag, {WORD_TAG + key: str(value) for key, value in attributes.items()})


def word_table(rows, columns, *, fit="window", width_mm=None):
    table = etree.Element(WORD_TAG + "tbl")
    properties = word(table, "tblPr")
    if fit == "fixed":
        width = round(width_mm * 1440 / 25.4)
    elif fit == "contents":
        # Give Word a usable initial width for empty cells; the auto layout can grow it.
        width = 360
    else:
        width = 9000 // columns
    if fit == "fixed":
        word(properties, "tblW", w=width * columns, type="dxa")
    elif fit == "contents":
        word(properties, "tblW", w=0, type="auto")
    else:
        word(properties, "tblW", w=5000, type="pct")
    borders = word(properties, "tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        word(borders, side, val="single", sz=6, color="auto")
    if fit != "window":
        word(properties, "tblLayout", type="fixed" if fit == "fixed" else "autofit")
    grid = word(table, "tblGrid")
    for _ in range(columns):
        word(grid, "gridCol", w=width)
    for _ in range(rows):
        row = word(table, "tr")
        for _ in range(columns):
            cell = word(row, "tc")
            word(word(cell, "tcPr"), "tcW", w=width, type="dxa")
            word(cell, "p")
    return table


def word_shape(kind, identifier, legacy):
    paragraph = etree.Element(WORD_TAG + "p")
    run = word(paragraph, "r")
    if legacy and kind != "rectangle":
        # The DOC filter preserves these VML shape types and outlines through the binary save.
        picture = etree.SubElement(run, WORD_TAG + "pict", nsmap={"v": VML, "o": VML_OFFICE})
        attributes = {"id": f"GitDocShape{identifier}", "style": "width:92pt;height:42pt",
                      "fillcolor": "#DCE8F8", "strokecolor": "#23456A"}
        if kind == "ellipse":
            etree.SubElement(picture, f"{{{VML}}}oval", attributes)
        else:
            shape_type, path = LEGACY_PATHS[kind]
            type_id = f"GitDocShapeType{identifier}"
            etree.SubElement(picture, f"{{{VML}}}shapetype",
                             {"id": type_id, "coordsize": "21600,21600", "path": path,
                              f"{{{VML_OFFICE}}}spt": shape_type})
            etree.SubElement(picture, f"{{{VML}}}shape", {**attributes, "type": f"#{type_id}",
                                                        "coordsize": "21600,21600"})
        return paragraph
    drawing = word(run, "drawing")
    drawing.append(etree.fromstring(f'''<wp:inline xmlns:wp="{DRAWING_WORD}"
        xmlns:a="{DRAWING}" xmlns:wps="{WORD_SHAPE}">
      <wp:extent cx="1168400" cy="533400"/>
      <wp:docPr id="{identifier}" name="GitDoc {kind} {identifier}"/>
      <a:graphic><a:graphicData uri="{WORD_SHAPE}">
        <wps:wsp>
          <wps:cNvSpPr/>
          <wps:spPr>
            <a:xfrm><a:off x="0" y="0"/><a:ext cx="1168400" cy="533400"/></a:xfrm>
            <a:prstGeom prst="{WORD_SHAPES[kind]}"><a:avLst/></a:prstGeom>
            <a:solidFill><a:srgbClr val="DCE8F8"/></a:solidFill>
            <a:ln w="12700"><a:solidFill><a:srgbClr val="23456A"/></a:solidFill></a:ln>
          </wps:spPr>
          <wps:bodyPr/>
        </wps:wsp>
      </a:graphicData></a:graphic>
    </wp:inline>'''))
    return paragraph


def insert_word_object(data, operation, value, candidates, single_page, *, legacy=False, extension="docx"):
    path = "word/document.xml"
    with open_package(data) as archive:
        _, paths = office_parts(archive, extension)
        blocks = {
            identity: paragraph
            for identity, _, part, _, _, paragraph, _ in office_blocks(
                archive, extension, include_empty=extension == "docm"
            )
            if part == path and paragraph.getparent().tag == WORD_TAG + "body"
        }
        anchor = next((blocks[identity] for identity in candidates if identity in blocks), None)
        if anchor is None and (not single_page or extension == "docm"):
            raise ValueError("이 페이지에서 삽입 위치를 확인할 수 없습니다. 본문 문단이 있는 페이지를 선택하세요.")
        root = parse_part(archive, path) if anchor is None else anchor.getroottree().getroot()
        body = root.find(WORD_TAG + "body")
        if body is None:
            raise ValueError("Word 본문을 찾을 수 없습니다.")
        if operation == "table":
            if isinstance(value, dict):
                node = word_table(*value["dimensions"], fit=value["fit"], width_mm=value.get("width_mm"))
            else:
                node = word_table(*value)
        else:
            used = {
                int(item.get("id"))
                for part in paths
                for doc in [root if part == path else parse_part(archive, part)]
                for item in doc.iter(f"{{{DRAWING_WORD}}}docPr")
                if (item.get("id") or "").isdigit()
            }
            vml_ids = {item.get("id") for name in ("oval", "shape", "shapetype")
                       for item in root.iter(f"{{{VML}}}{name}")}
            identifier = 1
            while identifier in used or any(f"{prefix}{identifier}" in vml_ids
                                            for prefix in ("GitDocShape", "GitDocShapeType")):
                identifier += 1
            node = word_shape(value, identifier, legacy)
        insertion = anchor if anchor is not None else body.find(WORD_TAG + "sectPr")
        previous = insertion.getprevious() if insertion is not None else (body[-1] if len(body) else None)
        if operation == "table" and previous is not None and previous.tag == WORD_TAG + "tbl":
            # Word can interpret adjacent tables as one table when converting to DOC.
            previous.addnext(etree.Element(WORD_TAG + "p"))
        if insertion is None:
            body.append(node)
        else:
            insertion.addprevious(node)
        return rewrite_package(archive, {path: root})


def word_body_tables(root):
    body = root.find(WORD_TAG + "body")
    return [] if body is None else body.findall(WORD_TAG + "tbl")


def word_tables(data):
    with open_package(data) as archive:
        root = parse_part(archive, "word/document.xml")
        tables = []
        for index, table in enumerate(word_body_tables(root)):
            rows = table.findall(WORD_TAG + "tr")
            columns = len(table.findall(f"{WORD_TAG}tblGrid/{WORD_TAG}gridCol"))
            if not columns:
                columns = max((len(row.findall(WORD_TAG + "tc")) for row in rows), default=0)
            text = " ".join(node.text for node in table.iter(WORD_TAG + "t") if node.text)
            tables.append({"address": [index], "rows": len(rows), "columns": columns,
                           "label": " ".join(text.split())[:36]})
        return tables


def delete_word_table(data, index, *, extension="docx"):
    path = "word/document.xml"
    with open_package(data) as archive:
        office_parts(archive, extension)
        root = parse_part(archive, path)
        tables = word_body_tables(root)
        if not 0 <= index < len(tables):
            raise ValueError("삭제할 Word 표를 다시 선택하세요.")
        table = tables[index]
        if extension == "docm":
            anchors = (WORD_TAG + name for name in ("bookmarkStart", "bookmarkEnd", "commentRangeStart", "commentRangeEnd"))
            if (docm_has_edit_barrier(table) or next(table.iter(*anchors), None) is not None
                    or docm_field_paragraphs(root).intersection(table.iter(WORD_TAG + "p"))):
                raise ValueError("필드, 범위 표시, 콘텐츠 컨트롤 또는 변경 추적이 포함된 DOCM 표는 삭제할 수 없습니다.")
        table.getparent().remove(table)
        return rewrite_package(archive, {path: root})


def hangul_polygons(root, paragraph):
    paragraphs = root.findall(HANGUL + "p")
    if not 0 <= paragraph < len(paragraphs):
        raise ValueError("한글 도형의 삽입 위치를 확인할 수 없습니다.")
    return paragraphs[paragraph].findall(f"{HANGUL}run/{HANGUL}polygon")


def close_hangul_polygon(before, after, section, paragraph, kind):
    """Change only the native polygon introduced by the rhwp edit."""
    path = f"Contents/section{section}.xml"
    with open_package(before) as archive:
        existing = {node.get("instid") for node in hangul_polygons(parse_part(archive, path), paragraph)}
    with open_package(after) as archive:
        root = parse_part(archive, path)
        created = [node for node in hangul_polygons(root, paragraph) if node.get("instid") not in existing]
        if len(created) != 1:
            raise ValueError("한글 문서에서 새 다각형 도형을 식별할 수 없습니다.")
        polygon = created[0]
        points = polygon.findall(f"{{*}}pt")
        if len(points) != 3:
            raise ValueError("한글 도형의 꼭짓점을 확인할 수 없습니다.")
        if kind == "triangle":
            polygon.insert(polygon.index(points[-1]) + 1, etree.Element(points[0].tag, **points[0].attrib))
        else:
            index = polygon.index(points[0])
            tag = points[0].tag
            for point in points:
                polygon.remove(point)
            width, height = SHAPE_SIZE
            tail = width * 3 // 5
            vertices = ((0, height//4), (tail, height//4), (tail, 0), (width, height//2),
                        (tail, height), (tail, height*3//4), (0, height*3//4))
            for x, y in (*vertices, vertices[0]):
                polygon.insert(index, etree.Element(tag, x=str(x), y=str(y)))
                index += 1
        return rewrite_package(archive, {path: root})
