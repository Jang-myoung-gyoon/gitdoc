"""Editable embedded pictures in the legacy Word canvas."""

import hashlib
import io
from pathlib import Path, PurePosixPath
import posixpath
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree
from PIL import Image

from desktop.document_objects import DRAWING, DRAWING_WORD, WORD_TAG as W, word
from editing import office_blocks, office_parts, open_package, parse_part, rewrite_package

A = f"{{{DRAWING}}}"
WP = f"{{{DRAWING_WORD}}}"
PIC_NS = DRAWING.removesuffix("main") + "picture"
PIC = f"{{{PIC_NS}}}"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
R = f"{{{R_NS}}}"
PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
BODY = "word/document.xml"
RELS = "word/_rels/document.xml.rels"
CONTENT = "[Content_Types].xml"
UNSAFE = "편집할 DOC 그림 또는 그림 파일을 확인하세요."
ROUND_TRIP = "DOC로 다시 열었을 때 그림 또는 배치가 달라져 저장하지 않았습니다."
EMU = 36000


def image_identity(data):
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 20_000_000 or getattr(image, "n_frames", 1) != 1:
            raise ValueError(UNSAFE)
        rgba = image.convert("RGBA")
        return image.size, hashlib.sha256(rgba.tobytes()).digest()


def read_image(value):
    if not isinstance(value, str):
        raise ValueError(UNSAFE)
    source = Path(value)
    if not source.is_file():
        raise ValueError(UNSAFE)
    with source.open("rb") as stream:
        raw = stream.read(10_000_001)
    if len(raw) > 10_000_000:
        raise ValueError(UNSAFE)
    try:
        with Image.open(io.BytesIO(raw)) as image:
            extension = {"PNG": "png", "JPEG": "jpeg"}.get(image.format)
        if extension is None:
            raise ValueError(UNSAFE)
        size, _ = image_identity(raw)
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError(UNSAFE) from error
    return raw, extension, size


def pictures(root):
    body = root.find(W + "body")
    items = {}
    if body is None:
        return items
    for paragraph_index, paragraph in enumerate(body.findall(W + "p")):
        for index, drawing in enumerate(paragraph.findall(f"{W}r/{W}drawing")):
            if len(drawing) != 1 or drawing[0].tag not in (WP + "inline", WP + "anchor"):
                continue
            frame = drawing[0]
            image = frame.find(f"{A}graphic/{A}graphicData/{PIC}pic")
            if image is None:
                continue
            blip = image.find(f"{PIC}blipFill/{A}blip")
            docpr = frame.find(WP + "docPr")
            outer = frame.find(WP + "extent")
            transform = image.find(f"{PIC}spPr/{A}xfrm")
            inner = None if transform is None else transform.find(A + "ext")
            if (blip is None or not blip.get(R + "embed") or blip.get(R + "link") or docpr is None
                    or outer is None or inner is None or not all(
                        (extent.get(axis) or "").isascii() and (extent.get(axis) or "").isdigit()
                        and len(extent.get(axis)) <= 9 and int(extent.get(axis)) > 0
                        for extent in (outer, inner) for axis in ("cx", "cy"))):
                continue
            items[1, paragraph_index, index] = frame, image, blip, docpr, outer, inner
    return items


CROP_EDGES = ("l", "t", "r", "b")


def crop_rect(image):
    rect = image.find(f"{PIC}blipFill/{A}srcRect")
    return tuple(int(rect.get(edge, "0")) if rect is not None else 0 for edge in CROP_EDGES)


def coordinates(frame):
    return tuple((node.get("relativeFrom"), int(node.findtext(WP + "posOffset") or 0),
                  node.findtext(WP + "align"))
                 for axis in ("H", "V") if (node := frame.find(WP + "position" + axis)) is not None)


def catalog(data):
    with open_package(data) as package:
        entries = []
        for address, (frame, image, _, _, outer, _) in pictures(parse_part(package, BODY)).items():
            xy = coordinates(frame)
            entries.append({
                "address": list(address), "kind": "picture",
                "size": [max(1, round(int(outer.get(axis)) / EMU)) for axis in ("cx", "cy")],
                "move_up": False, "move_down": False, "resize": True,
                "crop": [max(0, round(value / 1000)) for value in crop_rect(image)],
                "xy": [max(0, round(offset / EMU)) for _, offset, _ in xy]
                if len(xy) == 2 and all(base == "page" and align is None for base, _, align in xy) else [25, 25],
            })
        return entries


def crop(blip, amounts):
    if (not isinstance(amounts, list) or len(amounts) != 4
            or any(type(value) is not int or not 0 <= value <= 40 for value in amounts)):
        raise ValueError(UNSAFE)
    rect = blip.getparent().find(A + "srcRect")
    if rect is None:
        rect = etree.Element(A + "srcRect")
        blip.addnext(rect)
    rect.attrib.update({edge: str(amount * 1000) for edge, amount in zip(CROP_EDGES, amounts)})


def picture_frame(identifier, relation, size):
    width = min(75 * EMU, size[0] * 9525, round(100 * EMU * size[0] / size[1]))
    height = max(1, round(width * size[1] / size[0]))
    return etree.fromstring(f'''<wp:inline xmlns:wp="{DRAWING_WORD}" xmlns:a="{DRAWING}"
        xmlns:pic="{PIC_NS}" xmlns:r="{R_NS}">
      <wp:extent cx="{width}" cy="{height}"/>
      <wp:docPr id="{identifier}" name="Picture {identifier}"/>
      <a:graphic><a:graphicData uri="{PIC_NS}"><pic:pic>
        <pic:nvPicPr><pic:cNvPr id="{identifier}" name="Picture {identifier}"/><pic:cNvPicPr/></pic:nvPicPr>
        <pic:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
        <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width}" cy="{height}"/></a:xfrm>
          <a:prstGeom prst="rect"><a:avLst/></a:prstGeom>
        </pic:spPr>
      </pic:pic></a:graphicData></a:graphic>
    </wp:inline>''')


def position(frame, mode, xy):
    position_tags = {WP + name for name in ("simplePos", "positionH", "positionV")}
    for node in list(frame):
        if node.tag in position_tags or node.tag.startswith(WP + "wrap"):
            frame.remove(node)
    frame.attrib.clear()
    if mode == "inline":
        frame.tag = WP + "inline"
        return
    if (mode not in ("square", "behind", "front") or not isinstance(xy, list) or len(xy) != 2
            or not all(type(n) is int and 0 <= n <= maximum for n, maximum in zip(xy, (150, 220)))):
        raise ValueError(UNSAFE)
    frame.tag = WP + "anchor"
    frame.attrib.update({"simplePos": "0", "relativeHeight": "1", "behindDoc": str(int(mode == "behind")),
                         "locked": "0", "layoutInCell": "1", "allowOverlap": "1",
                         "distT": "0", "distB": "0", "distL": "0", "distR": "0"})
    frame.insert(0, etree.Element(WP + "simplePos", x="0", y="0"))
    for index, axis in enumerate(("H", "V"), 1):
        coordinate = etree.Element(WP + "position" + axis, relativeFrom="page")
        etree.SubElement(coordinate, WP + "posOffset").text = str(xy[index - 1] * EMU)
        frame.insert(index, coordinate)
    docpr = frame.find(WP + "docPr")
    wrap = (etree.Element(WP + "wrapSquare", wrapText="bothSides") if mode == "square"
            else etree.Element(WP + "wrapNone"))
    docpr.addprevious(wrap)


def add_media(package, parts, value):
    raw, extension, size = read_image(value)
    relations = parts[RELS]
    used = {node.get("Id") for node in relations}
    index = 1
    while f"rIdGitDoc{index}" in used or f"word/media/gitdoc{index}.{extension}" in package.namelist():
        index += 1
    target = f"media/gitdoc{index}.{extension}"
    relation = f"rIdGitDoc{index}"
    etree.SubElement(relations, PKG + "Relationship", Id=relation, Target=target, Type=R_NS + "/image")
    types = parts[CONTENT]
    if not any(node.get("Extension", "").lower() == extension for node in types):
        etree.SubElement(types, CT + "Default", Extension=extension, ContentType=f"image/{extension}")
    return relation, size, ("word/" + target, raw)


def apply(data, value, target, *, blank=False):
    change = value.get("change")
    media = None
    with open_package(data) as package:
        office_parts(package, "docx")
        root = parse_part(package, BODY)
        parts = {BODY: root}
        if change in ("insert", "replace"):
            parts[RELS] = (parse_part(package, RELS) if RELS in package.namelist()
                           else etree.Element(PKG + "Relationships", nsmap={None: PKG[1:-1]}))
            parts[CONTENT] = parse_part(package, CONTENT)
            relation, size, media = add_media(package, parts, value.get("file"))
        if change == "insert":
            body = root.find(W + "body")
            anchor = next((paragraph for identity, _, part, _, _, paragraph, _ in office_blocks(package, "docx", include_empty=blank)
                           if identity == target and part == BODY and paragraph.getparent().tag == W + "body"), None)
            # Resolve the selected body's paragraph ordinal in the package tree being rewritten.
            if anchor is not None:
                anchor = body[anchor.getparent().index(anchor)]
            else:
                raise ValueError("그림을 삽입할 본문 문단을 선택하세요.")
            identifier = max((int(node.get("id")) for node in root.iter(WP + "docPr")
                              if (node.get("id") or "").isdigit()), default=0) + 1
            drawing = word(word(anchor, "r"), "drawing")
            drawing.append(picture_frame(identifier, relation, size))
        else:
            address = value.get("address")
            if not isinstance(address, list) or any(type(i) is not int for i in address):
                raise ValueError(UNSAFE)
            selected = pictures(root).get(tuple(address))
            if selected is None:
                raise ValueError(UNSAFE)
            frame, _, blip, _, outer, inner = selected
            if change == "replace":
                blip.set(R + "embed", relation)
            elif change == "delete":
                drawing = frame.getparent()
                run = drawing.getparent()
                run.remove(drawing)
                if all(child.tag == W + "rPr" for child in run):
                    run.getparent().remove(run)
            elif change == "size":
                width = value.get("width")
                if type(width) is not int or not 2 <= width <= 180:
                    raise ValueError(UNSAFE)
                height = round(int(outer.get("cy")) * width * EMU / int(outer.get("cx")))
                if height > 250 * EMU or height <= 0:
                    raise ValueError(UNSAFE)
                for extent in (outer, inner):
                    extent.attrib.update({"cx": str(width * EMU), "cy": str(height)})
            elif change == "position":
                position(frame, value.get("mode"), value.get("xy"))
            elif change == "crop":
                crop(blip, value.get("crop"))
            else:
                raise ValueError(UNSAFE)
        saved = rewrite_package(package, parts)
        needs_rels = RELS in parts and RELS not in package.namelist()
    if media:
        output = io.BytesIO(saved)
        with ZipFile(output, "a", ZIP_DEFLATED) as archive:
            archive.writestr(*media)
            if needs_rels:
                archive.writestr(RELS, etree.tostring(parts[RELS], encoding="UTF-8", xml_declaration=True))
        return output.getvalue()
    return saved


def inline_offset(frame):
    drawing = frame.getparent()
    offset = 0
    for node in drawing.getparent().getparent().iter():
        if node is drawing:
            return offset
        if node.tag == W + "t":
            offset += len(node.text or "")
    raise ValueError(ROUND_TRIP)


def signature(data):
    with open_package(data) as package:
        root = parse_part(package, BODY)
        found = pictures(root)
        if not found:
            return []
        paths = {node.get("Id"): node.get("Target", "") for node in parse_part(package, RELS)
                 if node.get("Type") == R_NS + "/image" and node.get("TargetMode") != "External"}
        result = []
        for address, (frame, image, blip, docpr, outer, inner) in found.items():
            target = paths.get(blip.get(R + "embed"), "")
            path = str(PurePosixPath(posixpath.normpath(posixpath.join("word", target))))
            if path.startswith("/word/"):
                path = path[1:]
            if not path.startswith("word/") or path not in package.namelist():
                raise ValueError(ROUND_TRIP)
            try:
                content = image_identity(package.read(path))
            except (OSError, Image.DecompressionBombError) as error:
                raise ValueError(ROUND_TRIP) from error
            layout = frame.tag == WP + "anchor"
            placement = None
            if layout:
                placement = coordinates(frame), frame.get("behindDoc", "0") in ("1", "true"), tuple(
                    node.tag for node in frame if node.tag.startswith(WP + "wrap"))
            transform = inner.getparent()
            geometry = (int(transform.get("rot", "0")), *(transform.get(axis, "0") in ("1", "true")
                                                            for axis in ("flipH", "flipV")), crop_rect(image))
            anchor = (docpr.get("descr", ""), None if layout else inline_offset(frame))
            result.append((address[1], content, anchor, placement, geometry,
                           tuple(int(outer.get(axis)) for axis in ("cx", "cy"))))
        return result


def verify(expected, reopened):
    # Writer serializes objects behind the text before foreground objects.
    # Preserve ordering within each drawing layer and within the inline text.
    def layer(entry):
        placement = entry[3]
        return entry[0], (0 if placement is None else 1 if placement[1] else 2)

    before, after = (sorted(signature(data), key=layer) for data in (expected, reopened))
    if len(before) != len(after):
        raise ValueError(ROUND_TRIP)
    for a, b in zip(before, after):
        rotation, horizontal, vertical, crop = a[4]
        if (a[:3] != b[:3] or (rotation, horizontal, vertical) != b[4][:3]
                or not same_placement(a[3], b[3])
                or any(abs(x - y) > 200 for x, y in zip(crop, b[4][-1]))
                or any(abs(x - y) > 1270 for x, y in zip(a[-1], b[-1]))):
            raise ValueError(ROUND_TRIP)


def same_placement(before, after):
    if before is None or after is None:
        return before == after
    coordinates, behind, wrap = before
    new_coordinates, new_behind, new_wrap = after
    return (behind == new_behind and wrap == new_wrap and len(coordinates) == len(new_coordinates)
            and all(base == new_base and align == new_align and abs(offset - new_offset) <= 1270
                    for (base, offset, align), (new_base, new_offset, new_align)
                    in zip(coordinates, new_coordinates)))
