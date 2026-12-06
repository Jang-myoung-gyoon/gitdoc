"""Opt-in in-process raster for plain text and shapes on the active PPTX slide.

The canvas normally gets its slide frame from LibreOffice (the #112 isolated
slide render). For slides whose pixels depend only on explicit values in the
slide part, this module draws the frame directly with Pillow and reports the
glyph boxes, baselines and font spans the native editor uses for caret
mapping. Nothing here starts an external process or looks up ``soffice``.

``native_slide_blocker`` decides support before any drawing. Anything that
needs the layout, master or theme (placeholders, theme styles, theme colors or
fonts, inherited backgrounds, master shapes), hidden slides, fields, pictures,
tables, groups, effects and fonts that are not installed under the exact
family name keep the existing LibreOffice path.
"""

import io
import os
import time
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont, TTLibError
from PIL import Image, ImageDraw, ImageFont
from pptx.oxml.ns import qn

from desktop.editor_fonts import single_face
from font_policy import EDITOR_FONTS, NANUM_WEIGHTS, family_key, face_index, installed_fonts

NATIVE_SLIDE_ENV = "DOCVERS_PPTX_NATIVE_SLIDE"
LONG_SIDE = 1650  # Same raster size as preview.py's PDFium path.
MAX_TEXT = 4000
GEOMETRY = {"rect", "ellipse"}
DEFAULT_LINE = 9525
DEFAULT_INSETS = (91440, 45720, 91440, 45720)
STRUCTURE = {qn("p:nvGrpSpPr"), qn("p:grpSpPr"), qn("p:extLst")}
# bodyPr attributes that do not change pixels at their accepted values. ``None``
# accepts any value; a tuple restricts it.
BODY_ATTRIBUTES = {
    "wrap": ("square", "none"), "anchor": ("t", "ctr", "b"),
    "lIns": None, "tIns": None, "rIns": None, "bIns": None,
    "rtlCol": ("0", "false"), "anchorCtr": ("0", "false"), "vert": ("horz",), "rot": ("0",),
    "numCol": ("1",), "vertOverflow": ("overflow",), "horzOverflow": ("overflow",),
    "upright": None, "forceAA": None, "compatLnSpc": None, "spcFirstLastPara": None,
    "fromWordArt": ("0", "false"),
}
RUN_ATTRIBUTES = {
    "lang": None, "altLang": None, "sz": None, "dirty": None, "err": None, "noProof": None,
    "smtClean": None, "smtId": None, "bmk": None, "kern": None,
    "b": ("0", "false"), "i": ("0", "false"), "u": ("none",), "strike": ("noStrike",),
    "spc": ("0",), "baseline": ("0",), "cap": ("none",), "normalizeH": ("0", "false"),
}
PARAGRAPH_ATTRIBUTES = {"algn": ("l", "ctr", "r"), "lvl": ("0",), "rtl": ("0", "false")}
ALIGN = {None: "left", "l": "left", "ctr": "center", "r": "right"}


class Unsupported(Exception):
    """The slide needs the LibreOffice frame; ``args[0]`` is the reason."""


def native_slide_enabled():
    return os.environ.get(NATIVE_SLIDE_ENV) == "1"


EAST_ASIAN = ((0x1100, 0x11FF), (0x2E80, 0xA4CF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF))


def east_asian(char):
    code = ord(char)
    return any(first <= code <= last for first, last in EAST_ASIAN)


def local(node):
    return node.tag.rsplit("}", 1)[-1]


def check_attributes(node, allowed, reason):
    for key, value in node.attrib.items():
        if key not in allowed or allowed[key] is not None and value not in allowed[key]:
            raise Unsupported(reason)


def rgb(fill, reason):
    """Return an RGB tuple from ``<a:solidFill><a:srgbClr/></a:solidFill>``."""
    colors = list(fill)
    if len(colors) != 1 or colors[0].tag != qn("a:srgbClr"):
        raise Unsupported("theme-color" if colors and colors[0].tag == qn("a:schemeClr") else reason)
    color = colors[0]
    if len(color):
        # alpha, lumMod and the other modifiers depend on blending rules.
        raise Unsupported("color-modifier")
    value = color.get("val", "")
    try:
        if len(value) != 6:
            raise ValueError(value)
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        raise Unsupported(reason) from None


@lru_cache(maxsize=1)
def bundled_faces():
    faces = {}
    for key, weight in NANUM_WEIGHTS.items():
        path = EDITOR_FONTS / f"NanumMyeongjo-{weight}.ttf"
        if path.is_file():
            faces[key] = {"family": "NanumMyeongjo", "path": str(path), "index": 0,
                          "size": path.stat().st_size}
    return faces


def exact_font(typeface):
    """Return the installed face for this exact family, never a substitute."""
    key = family_key(typeface)
    if not key:
        return None
    _, _, manifest = installed_fonts()
    source = face_index(manifest).get(key) or bundled_faces().get(key)
    return dict(source, label=source["family"]) if source else None


@lru_cache(maxsize=32)
def font_cmap(path, index):
    try:
        with TTFont(path, fontNumber=index, lazy=True) as font:
            return frozenset(font.getBestCmap() or ())
    except (OSError, KeyError, TTLibError, ValueError):
        return frozenset()


@lru_cache(maxsize=64)
def pil_font(path, index, size):
    return ImageFont.truetype(path, size, index=index)


def run_style(properties, text, fonts):
    """Validate one ``a:rPr``/``a:endParaRPr`` and return (typeface, points, rgb)."""
    if properties is None:
        raise Unsupported("run-font")
    check_attributes(properties, RUN_ATTRIBUTES, "run-format")
    size = properties.get("sz")
    color = None
    typefaces = {}
    for child in properties:
        name = local(child)
        if child.tag == qn("a:solidFill"):
            color = rgb(child, "run-color")
        elif name in ("latin", "ea", "cs"):
            typefaces[name] = child.get("typeface", "")
        elif child.tag == qn("a:extLst"):
            continue
        else:
            raise Unsupported("run-format")
    latin = typefaces.get("latin")
    if size is None or latin is None or color is None:
        # Missing values come from the master's text styles and the theme.
        raise Unsupported("run-font" if size is None or latin is None else "theme-color")
    if any(value.startswith("+") for value in typefaces.values()):
        raise Unsupported("theme-font")
    # Without a matching east-asian/complex face, PowerPoint picks one from the theme.
    if any(value != latin for value in typefaces.values()):
        raise Unsupported("mixed-typeface")
    if any(east_asian(char) for char in text) and typefaces.get("ea") != latin:
        raise Unsupported("theme-font")
    try:
        points = int(size) / 100
    except ValueError:
        raise Unsupported("run-format") from None
    if not 1 <= points <= 400:
        raise Unsupported("run-format")
    if latin not in fonts:
        source = exact_font(latin)
        if source is None:
            raise Unsupported("font-unavailable")
        fonts[latin] = source
    source = fonts[latin]
    covered = font_cmap(source["path"], source["index"])
    if any(not char.isspace() and ord(char) not in covered for char in text):
        raise Unsupported("font-coverage")
    return latin, points, color


def paragraphs(body, fonts):
    """Return [(align, [(char, style)], row style)] for a txBody; ``a:br`` is ``"\\v"``."""
    result = []
    total = 0
    for paragraph in body.findall(qn("a:p")):
        align = None
        chars = []
        end_style = None
        last_style = None
        for child in paragraph:
            if child.tag == qn("a:pPr"):
                check_attributes(child, PARAGRAPH_ATTRIBUTES, "paragraph-format")
                if any(item.tag not in (qn("a:buNone"), qn("a:extLst")) for item in child):
                    raise Unsupported("paragraph-format")
                align = child.get("algn")
            elif child.tag == qn("a:r"):
                content = child.find(qn("a:t"))
                text = (content.text or "") if content is not None else ""
                if any(item.tag not in (qn("a:rPr"), qn("a:t")) for item in child):
                    raise Unsupported("run-format")
                if any(char in "\t\r\v\n" for char in text):
                    raise Unsupported("run-format")
                last_style = run_style(child.find(qn("a:rPr")), text, fonts)
                chars.extend((char, last_style) for char in text)
            elif child.tag == qn("a:br"):
                last_style = run_style(child.find(qn("a:rPr")), "", fonts)
                chars.append(("\v", last_style))
            elif child.tag == qn("a:endParaRPr"):
                end_style = child
            elif child.tag == qn("a:extLst"):
                continue
            else:
                raise Unsupported("field" if child.tag == qn("a:fld") else "text-content")
        if last_style is not None:
            # The paragraph mark of a non-empty paragraph does not change the row.
            style = last_style
        elif end_style is not None:
            style = run_style(end_style, "", fonts)
        else:
            # An empty row's height comes from the master's text styles.
            raise Unsupported("run-font")
        total += len(chars) + 1
        if total > MAX_TEXT:
            raise Unsupported("text-volume")
        result.append((ALIGN[align], chars, style))
    return result


def text_layout(body):
    """Validate bodyPr and return (wrap, anchor, insets)."""
    properties = body.find(qn("a:bodyPr"))
    if properties is None:
        return True, "t", DEFAULT_INSETS
    check_attributes(properties, BODY_ATTRIBUTES, "text-body")
    for child in properties:
        if child.tag == qn("a:normAutofit"):
            raise Unsupported("autofit")
        if child.tag not in (qn("a:noAutofit"), qn("a:spAutoFit"), qn("a:extLst")):
            raise Unsupported("text-effect")
    styles = body.find(qn("a:lstStyle"))
    if styles is not None and len(styles):
        raise Unsupported("list-style")
    insets = []
    for key, default in zip(("lIns", "tIns", "rIns", "bIns"), DEFAULT_INSETS):
        try:
            insets.append(int(properties.get(key, default)))
        except ValueError:
            raise Unsupported("text-body") from None
    return properties.get("wrap", "square") != "none", properties.get("anchor", "t"), tuple(insets)


def shape_plan(node, fonts):
    """Validate one slide shape and return a drawing plan."""
    if node.tag != qn("p:sp"):
        raise Unsupported(f"shape:{local(node)}")
    properties = node.find(qn("p:nvSpPr"))
    if properties is not None and properties.find(f"{qn('p:nvPr')}/{qn('p:ph')}") is not None:
        raise Unsupported("placeholder")
    if node.find(qn("p:style")) is not None:
        raise Unsupported("theme-style")
    cnv = properties.find(qn("p:cNvPr")) if properties is not None else None
    if cnv is None or cnv.get("hidden") in ("1", "true"):
        raise Unsupported("hidden-shape")
    geometry = node.find(qn("p:spPr"))
    if geometry is None:
        raise Unsupported("transform")
    plan = {"id": int(cnv.get("id", "0")), "fill": None, "line": None, "geometry": "rect", "text": None}
    transform = None
    for child in geometry:
        if child.tag == qn("a:xfrm"):
            if child.get("rot", "0") != "0" or child.get("flipH") in ("1", "true") or \
                    child.get("flipV") in ("1", "true"):
                raise Unsupported("transform")
            offset, extent = child.find(qn("a:off")), child.find(qn("a:ext"))
            if offset is None or extent is None:
                raise Unsupported("transform")
            try:
                transform = (int(offset.get("x")), int(offset.get("y")),
                             int(extent.get("cx")), int(extent.get("cy")))
            except (TypeError, ValueError):
                raise Unsupported("transform") from None
        elif child.tag == qn("a:prstGeom"):
            adjust = child.find(qn("a:avLst"))
            if child.get("prst") not in GEOMETRY or adjust is not None and len(adjust):
                raise Unsupported("geometry")
            plan["geometry"] = child.get("prst")
        elif child.tag == qn("a:solidFill"):
            plan["fill"] = rgb(child, "fill")
        elif child.tag == qn("a:noFill"):
            continue
        elif child.tag == qn("a:ln"):
            plan["line"] = line_plan(child)
        elif child.tag == qn("a:effectLst") and not len(child):
            continue
        elif child.tag == qn("a:extLst"):
            continue
        else:
            raise Unsupported("geometry" if child.tag == qn("a:custGeom") else "fill"
                              if local(child).endswith("Fill") else "effect")
    if transform is None or transform[2] < 0 or transform[3] < 0:
        raise Unsupported("transform")
    if geometry.find(qn("a:prstGeom")) is None:
        raise Unsupported("geometry")
    plan["box"] = transform
    body = node.find(qn("p:txBody"))
    content = (qn("a:r"), qn("a:br"), qn("a:fld"))
    # An empty text body draws nothing, whatever its inherited text style.
    if body is not None and any(item.tag in content for item in body.iter()):
        plan["text"] = (*text_layout(body), paragraphs(body, fonts))
    return plan


def line_plan(line):
    for key in line.attrib:
        if key not in ("w", "cap", "cmpd", "algn") or key == "cmpd" and line.get(key) != "sng" \
                or key == "algn" and line.get(key) != "ctr":
            raise Unsupported("line")
    color = None
    for child in line:
        if child.tag == qn("a:noFill"):
            return None
        if child.tag == qn("a:solidFill"):
            color = rgb(child, "line")
        elif child.tag == qn("a:prstDash") and child.get("val") == "solid":
            continue
        elif child.tag in (qn("a:round"), qn("a:miter"), qn("a:bevel"), qn("a:extLst")):
            continue
        else:
            raise Unsupported("line")
    if color is None:
        raise Unsupported("theme-style")
    try:
        width = int(line.get("w", DEFAULT_LINE))
    except ValueError:
        raise Unsupported("line") from None
    return color, width


def drawable_children(tree):
    return [node for node in tree if node.tag not in STRUCTURE]


def inherited_shapes(part_element):
    """True when a layout/master draws shapes beyond placeholders on its slides."""
    tree = part_element.find(f"{qn('p:cSld')}/{qn('p:spTree')}")
    for node in drawable_children(tree) if tree is not None else ():
        holder = node.find(f"{qn('p:nvSpPr')}/{qn('p:nvPr')}/{qn('p:ph')}")
        if node.tag != qn("p:sp") or holder is None:
            return True
    return False


def background(slide):
    data = slide._element.find(f"{qn('p:cSld')}/{qn('p:bg')}")
    if data is None:
        raise Unsupported("master-background")
    properties = data.find(qn("p:bgPr"))
    if properties is None:
        raise Unsupported("theme-background")
    color = None
    for child in properties:
        if child.tag == qn("a:solidFill"):
            color = rgb(child, "background")
        elif child.tag == qn("a:effectLst") and not len(child):
            continue
        elif child.tag != qn("a:extLst"):
            raise Unsupported("background")
    if color is None:
        raise Unsupported("background")
    return color


def native_slide_plan(presentation, index):
    """Return (background, shape plans, font sources) or raise ``Unsupported``."""
    slide = presentation.slides[index]
    if slide._element.get("show") in ("0", "false"):
        raise Unsupported("hidden-slide")
    color = background(slide)
    if slide._element.get("showMasterSp") not in ("0", "false"):
        layout = slide.slide_layout
        if inherited_shapes(layout._element):
            raise Unsupported("master-shapes")
        if layout._element.get("showMasterSp") not in ("0", "false") and \
                inherited_shapes(layout.slide_master._element):
            raise Unsupported("master-shapes")
    tree = slide._element.find(f"{qn('p:cSld')}/{qn('p:spTree')}")
    group = tree.find(qn("p:grpSpPr"))
    transform = group.find(qn("a:xfrm")) if group is not None else None
    if transform is not None and any(item.get(key, "0") != "0" for item in transform for key in item.attrib):
        raise Unsupported("transform")
    fonts = {}
    plans = [shape_plan(node, fonts) for node in drawable_children(tree)]
    return color, plans, fonts


def line_metrics(style, fonts, scale):
    name, points, _ = style
    source = fonts[name]
    font = pil_font(source["path"], source["index"], points * 12700 * scale)
    ascent, descent = font.getmetrics()
    return font, ascent, descent


def wrap_rows(chars, width, measure, wrap):
    """Greedy line breaking at spaces or between east-asian characters."""
    rows, row, last_break = [], [], None
    for item in chars:
        char = item[1]
        if char == "\v":
            rows.append(row)
            row, last_break = [], None
            continue
        row.append(item)
        if not wrap or char.isspace():
            last_break = len(row) if char.isspace() else last_break
            continue
        if len(row) > 1 and measure(row) > width:
            cut = last_break if last_break and last_break < len(row) else len(row) - 1
            rows.append(row[:cut])
            row = row[cut:]
            last_break = None
        if east_asian(char):
            last_break = len(row)
    rows.append(row)
    return rows


def segments(row):
    groups = []
    for index, char, style in row:
        if groups and groups[-1][0] == style:
            groups[-1][1].append((index, char))
        else:
            groups.append((style, [(index, char)]))
    return groups


def draw_text(draw, plan, fonts, scale, size):
    x, y, cx, cy = plan["box"]
    wrap, anchor, (left, top, right, bottom) = plan["text"][:3]
    inner_left, inner_right = (x + left) * scale, (x + cx - right) * scale
    inner_top, inner_bottom = (y + top) * scale, (y + cy - bottom) * scale
    width = max(1.0, inner_right - inner_left)

    def measure(row):
        total = 0.0
        for style, items in segments(row):
            total += line_metrics(style, fonts, scale)[0].getlength("".join(char for _, char in items))
        return total

    laid_out = []
    offset = 0
    for align, chars, end_style in plan["text"][3]:
        indexed = [(offset + number, char, style) for number, (char, style) in enumerate(chars)]
        offset += len(chars) + 1
        for row in wrap_rows(indexed, width, measure, wrap):
            styles = [style for _, _, style in row] or [end_style]
            metrics = [line_metrics(style, fonts, scale) for style in styles]
            ascent = max(item[1] for item in metrics)
            descent = max(item[2] for item in metrics)
            visible = row
            while visible and visible[-1][1].isspace():
                visible = visible[:-1]
            laid_out.append((align, row, measure(visible) if visible else 0.0, ascent, descent))
    height = sum(ascent + descent for *_, ascent, descent in laid_out)
    top = {"t": inner_top, "ctr": (inner_top + inner_bottom - height) / 2,
           "b": inner_bottom - height}[anchor]
    boxes, baselines, spans = [], [], []
    for align, row, row_width, ascent, descent in laid_out:
        start = {"left": inner_left, "center": (inner_left + inner_right - row_width) / 2,
                 "right": inner_right - row_width}[align]
        baseline = top + ascent
        cursor = start
        first = True
        for style, items in segments(row):
            font = line_metrics(style, fonts, scale)[0]
            text = "".join(char for _, char in items)
            draw.text((cursor, baseline), text, font=font, fill=style[2], anchor="ls")
            name, points, color = style
            if not spans or spans[-1][1:] != [name, points, list(color)]:
                spans.append([items[0][0], name, points, list(color)])
            for number, (index, char) in enumerate(items):
                before = cursor + font.getlength(text[:number])
                after = cursor + font.getlength(text[:number + 1])
                if char.isspace():
                    continue
                if first:
                    baselines.append([index, before / size[0], baseline / size[1]])
                    first = False
                boxes.append([index, [before / size[0], (baseline - ascent) / size[1],
                                      after / size[0], (baseline + descent) / size[1]]])
            cursor += font.getlength(text)
        top += ascent + descent
    if spans:
        spans[0][0] = 0
    return boxes, baselines, spans


def render_native_slide(presentation, index, font_directory):
    """Return (png bytes, {shape id: editor fields}, editor font map, seconds).

    Raises ``Unsupported`` before drawing when any part of the slide is outside
    the supported subset.
    """
    started = time.perf_counter()
    color, plans, fonts = native_slide_plan(presentation, index)
    width, height = presentation.slide_width, presentation.slide_height
    scale = LONG_SIDE / max(width, height)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    fields = {}
    for plan in plans:
        x, y, cx, cy = plan["box"]
        bounds = [x * scale, y * scale, (x + cx) * scale, (y + cy) * scale]
        stroke = None
        if plan["line"] is not None:
            stroke = plan["line"][0], max(1, round(plan["line"][1] * scale))
        if (plan["fill"] or stroke) and bounds[2] > bounds[0] and bounds[3] > bounds[1]:
            shape = draw.ellipse if plan["geometry"] == "ellipse" else draw.rectangle
            shape(bounds, fill=plan["fill"], outline=stroke[0] if stroke else None,
                  width=stroke[1] if stroke else 0)
        if plan["text"] is None:
            continue
        boxes, baselines, spans = draw_text(draw, plan, fonts, scale, size)
        entry = {"fonts": spans, "glyph_boxes": boxes, "baselines": baselines}
        if boxes:
            rects = [box for _, box in boxes]
            entry["ink"] = [min(r[0] for r in rects), min(r[1] for r in rects),
                            max(r[2] for r in rects), max(r[3] for r in rects)]
        fields[plan["id"]] = entry
    output = io.BytesIO()
    image.save(output, "PNG")
    faces = {name: single_face(source, Path(font_directory)) for name, source in fonts.items()}
    return output.getvalue(), fields, faces, time.perf_counter() - started
