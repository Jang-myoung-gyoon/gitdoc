"""Built-in reader pages for a strict subset of ODT Writer documents.

The desktop reader shows a version as PDF pages. For ODT documents limited to
headings and paragraphs with character spans, hyperlinks, bookmarks and inline
PNG/JPEG pictures, this module lays out the text with the bundled Nanum Myeongjo
faces and writes the pages with PDFium and pypdf in the current process. No
converter or child process is started. Any element, attribute or style outside
the subset returns ``None`` so the caller keeps its existing preview path.
"""

import ctypes
import io
import json
import re
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from fontTools import subset
from fontTools.ttLib import TTFont, TTLibError
from lxml import etree
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.errors import PyPdfError
from pypdf.generic import Fit
from pypdfium2 import PdfDocument, PdfiumError, raw

import render_trace
from font_policy import EDITOR_FONTS
from formats import ODF_MIMETYPES
from gitdoc.adapters.documents.external_tools import MAX_PREVIEW, PreviewError
from gitdoc.adapters.documents.odt import CONTENT, MANIFEST, STYLES, q
from gitdoc.adapters.documents.preview import CACHE, PDFIUM_LOCK, read_page_dimensions

RENDERER = "odt-native-1"
FOLDER = "odt-native"
FONT_FILES = {False: EDITOR_FONTS / "NanumMyeongjo-Regular.ttf", True: EDITOR_FONTS / "NanumMyeongjo-Bold.ttf"}
DEFAULT_SIZE = 12.0
LINK_COLOR = (0, 0, 0x80)
ITALIC_SLANT = 0.2
MAX_PART = 16 * 1024 * 1024
MAX_CHARACTERS = 200_000
MAX_PAGES = 200
MAX_IMAGE_SIDE = 4096
UNITS = {"pt": 1.0, "mm": 72 / 25.4, "cm": 72 / 2.54, "in": 72.0, "pc": 12.0, "px": 0.75}
LENGTH = re.compile(r"(-?\d{1,6}(?:\.\d{1,6})?)(pt|mm|cm|in|pc|px)")
PERCENT = re.compile(r"(\d{1,4}(?:\.\d{1,4})?)%")
COLOR = re.compile(r"#([0-9a-fA-F]{6})")
COLLAPSIBLE = re.compile(r"[ \t\r\n]+")
# rsid values only record editing sessions; they never change the rendering.
IGNORED_NAMESPACES = ("{http://openoffice.org/2009/office}",)
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


class UnsupportedOdt(Exception):
    """The document uses a feature that the built-in reader does not draw."""


def need(condition):
    if not condition:
        raise UnsupportedOdt


def names(*values):
    return frozenset(q(value) for value in values)


def checked(node, allowed):
    need(all(name in allowed or name.startswith(IGNORED_NAMESPACES) for name in node.attrib))


def points(value):
    match = LENGTH.fullmatch((value or "").strip())
    need(match is not None)
    return float(match[1]) * UNITS[match[2]]


def color(value):
    match = COLOR.fullmatch((value or "").strip())
    need(match is not None)
    number = int(match[1], 16)
    return number >> 16, (number >> 8) & 0xFF, number & 0xFF


# Western properties also apply to Hangul and CJK text unless the style chain
# names an Asian value, which keeps documents without Asian settings legible.
SCRIPT_KEYS = {
    "western": {"size": "fo:font-size", "weight": "fo:font-weight", "style": "fo:font-style"},
    "asian": {"size": "style:font-size-asian", "weight": "style:font-weight-asian",
              "style": "style:font-style-asian"},
    "complex": {"size": "style:font-size-complex", "weight": "style:font-weight-complex",
                "style": "style:font-style-complex"},
}
TEXT_PROPERTIES = names(
    *(key for keys in SCRIPT_KEYS.values() for key in keys.values()), "fo:color",
    "style:text-underline-style", "style:text-underline-width", "style:text-underline-color",
    "style:text-underline-mode", "fo:language", "fo:country", "style:language-asian", "style:country-asian",
    "style:language-complex", "style:country-complex",
)
PARAGRAPH_PROPERTIES = names(
    "fo:text-align", "fo:margin", "fo:margin-top", "fo:margin-bottom", "fo:margin-left", "fo:margin-right",
    "fo:text-indent", "fo:line-height",
)
STYLE_ATTRIBUTES = names(
    "style:name", "style:display-name", "style:family", "style:parent-style-name", "style:class",
    "style:next-style-name", "style:default-outline-level",
)


@dataclass(frozen=True)
class TextStyle:
    western: tuple = (DEFAULT_SIZE, False, False)
    asian: tuple = (DEFAULT_SIZE, False, False)
    color: tuple = (0, 0, 0)
    underline: bool = False
    underline_color: tuple | None = None


@dataclass(frozen=True)
class ParagraphStyle:
    text: TextStyle
    align: str = "left"
    margin_top: float = 0.0
    margin_bottom: float = 0.0
    margin_left: float = 0.0
    margin_right: float = 0.0
    indent: float = 0.0
    line_height: float = 1.0


class Styles:
    def __init__(self, styles, content):
        self.named, self.defaults = {}, {}
        for root, sections in ((styles, ("office:styles", "office:automatic-styles")),
                               (content, ("office:automatic-styles",))):
            for section in sections:
                container = None if root is None else root.find(q(section))
                for node in () if container is None else container:
                    if node.tag == q("style:style"):
                        self.named[(node.get(q("style:family")), node.get(q("style:name")))] = node
                    elif node.tag == q("style:default-style") and section == "office:styles":
                        self.defaults[node.get(q("style:family"))] = node
                    elif node.tag == q("text:outline-style"):
                        # Outline numbering would add labels to headings.
                        need(all(not (level.get(q("style:num-format")) or "")
                                 and not level.get(q("style:num-prefix")) and not level.get(q("style:num-suffix"))
                                 for level in node))
                    elif node.tag == q("text:linenumbering-configuration"):
                        need(node.get(q("text:number-lines")) != "true")

    def chain(self, family, name):
        nodes, seen = [], set()
        while name:
            need(name not in seen and len(seen) < 64)
            seen.add(name)
            node = self.named.get((family, name))
            need(node is not None)
            nodes.append(node)
            name = node.get(q("style:parent-style-name"))
        if family in self.defaults:
            nodes.append(self.defaults[family])
        return reversed(nodes)

    @staticmethod
    def children(node):
        for child in node:
            if child.tag == q("style:paragraph-properties"):
                checked(child, PARAGRAPH_PROPERTIES)
                need(all(item.tag == q("style:tab-stops") and len(item) == 0 for item in child))
            elif child.tag == q("style:text-properties"):
                checked(child, TEXT_PROPERTIES)
                need(len(child) == 0)
            else:
                need(False)
            yield child

    @staticmethod
    def apply_text(style, properties):
        values = {}
        for script, keys in SCRIPT_KEYS.items():
            size, bold, italic = getattr(style, script, style.western)
            if (raw_size := properties.get(q(keys["size"]))) is not None:
                if percent := PERCENT.fullmatch(raw_size.strip()):
                    size = size * float(percent[1]) / 100
                else:
                    size = points(raw_size)
                need(1 <= size <= 400)
            if (weight := properties.get(q(keys["weight"]))) is not None:
                need(weight in ("normal", "bold") or weight.isdigit())
                bold = weight == "bold" or (weight.isdigit() and int(weight) >= 600)
            if (slant := properties.get(q(keys["style"]))) is not None:
                need(slant in ("normal", "italic", "oblique"))
                italic = slant != "normal"
            values[script] = (size, bold, italic)
        result = replace(style, western=values["western"])
        # Asian values inherit the western value until a style names them.
        asian_named = any(properties.get(q(key)) is not None for key in SCRIPT_KEYS["asian"].values())
        if asian_named or style.asian != style.western:
            result = replace(result, asian=values["asian"])
        else:
            result = replace(result, asian=values["western"])
        if (value := properties.get(q("fo:color"))) is not None:
            result = replace(result, color=color(value))
        if (value := properties.get(q("style:text-underline-style"))) is not None:
            need(value in ("none", "solid"))
            result = replace(result, underline=value == "solid")
        if (value := properties.get(q("style:text-underline-width"))) is not None:
            need(value == "auto")
        if (value := properties.get(q("style:text-underline-mode"))) is not None:
            need(value == "continuous")
        if (value := properties.get(q("style:text-underline-color"))) is not None:
            result = replace(result, underline_color=None if value == "font-color" else color(value))
        return result

    def text(self, name, base):
        style = base
        for node in self.chain("text", name):
            checked(node, STYLE_ATTRIBUTES)
            for child in self.children(node):
                need(child.tag == q("style:text-properties"))
                style = self.apply_text(style, child.attrib)
        return style

    def paragraph(self, name):
        style = ParagraphStyle(TextStyle())
        for node in self.chain("paragraph", name):
            checked(node, STYLE_ATTRIBUTES)
            for child in self.children(node):
                if child.tag == q("style:text-properties"):
                    style = replace(style, text=self.apply_text(style.text, child.attrib))
                    continue
                values = {}
                if (margin := child.get(q("fo:margin"))) is not None:
                    values.update(dict.fromkeys(("margin_top", "margin_bottom", "margin_left", "margin_right"),
                                                points(margin)))
                for key in ("top", "bottom", "left", "right"):
                    if (value := child.get(q(f"fo:margin-{key}"))) is not None:
                        values[f"margin_{key}"] = points(value)
                if (value := child.get(q("fo:text-indent"))) is not None:
                    values["indent"] = points(value)
                if (value := child.get(q("fo:text-align"))) is not None:
                    aligns = {"start": "left", "left": "left", "end": "right", "right": "right", "center": "center"}
                    need(value in aligns)
                    values["align"] = aligns[value]
                if (value := child.get(q("fo:line-height"))) is not None:
                    percent = PERCENT.fullmatch(value.strip()) if value != "normal" else None
                    need(value == "normal" or percent is not None)
                    values["line_height"] = float(percent[1]) / 100 if percent else 1.0
                    need(0.5 <= values["line_height"] <= 5)
                style = replace(style, **values)
        need(style.margin_left >= 0 and style.margin_right >= 0 and style.margin_top >= 0
             and style.margin_bottom >= 0)
        return style


@dataclass
class Page:
    width: float = 595.28
    height: float = 841.89
    top: float = 56.69
    bottom: float = 56.69
    left: float = 56.69
    right: float = 56.69


PAGE_PROPERTIES = names(
    "fo:page-width", "fo:page-height", "style:print-orientation", "fo:margin", "fo:margin-top",
    "fo:margin-bottom", "fo:margin-left", "fo:margin-right", "style:num-format", "style:footnote-max-height",
    "style:writing-mode",
)


def page_geometry(styles):
    page = Page()
    if styles is None:
        return page
    masters = styles.find(q("office:master-styles"))
    pages = [] if masters is None else masters.findall(q("style:master-page"))
    master = next((node for node in pages if node.get(q("style:name")) == "Standard"), pages[0] if pages else None)
    if master is None:
        return page
    # Headers, footers and drawings on the master page are not drawn here.
    need(len(master) == 0)
    name = master.get(q("style:page-layout-name"))
    automatic = styles.find(q("office:automatic-styles"))
    layout = next((node for node in ([] if automatic is None else automatic.findall(q("style:page-layout")))
                   if node.get(q("style:name")) == name), None)
    need(layout is not None)
    for child in layout:
        if child.tag in (q("style:header-style"), q("style:footer-style")):
            continue
        need(child.tag == q("style:page-layout-properties"))
        checked(child, PAGE_PROPERTIES)
        need(all(item.tag == q("style:footnote-sep") for item in child))
        need(child.get(q("style:writing-mode")) in (None, "lr-tb", "page"))
        if (margin := child.get(q("fo:margin"))) is not None:
            page.top = page.bottom = page.left = page.right = points(margin)
        for key in ("top", "bottom", "left", "right"):
            if (value := child.get(q(f"fo:margin-{key}"))) is not None:
                setattr(page, key, points(value))
        if (value := child.get(q("fo:page-width"))) is not None:
            page.width = points(value)
        if (value := child.get(q("fo:page-height"))) is not None:
            page.height = points(value)
    need(72 <= page.width <= 14400 and 72 <= page.height <= 14400)
    need(min(page.top, page.bottom, page.left, page.right) >= 0)
    need(page.width - page.left - page.right >= 36 and page.height - page.top - page.bottom >= 36)
    return page


@dataclass
class Atom:
    kind: str
    char: str = ""
    width: float = 0.0
    ascent: float = 0.0
    descent: float = 0.0
    style: TextStyle | None = None
    script: str = "western"
    link: str | None = None
    collapsible: bool = False
    image: bytes | None = None
    height: float = 0.0
    name: str = ""


def asian(char):
    code = ord(char)
    return (0x1100 <= code <= 0x11FF or 0x2E80 <= code <= 0x9FFF or 0xA960 <= code <= 0xA97F
            or 0xAC00 <= code <= 0xD7FF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF)


@lru_cache(maxsize=2)
def metrics(bold):
    with TTFont(FONT_FILES[bold], lazy=True) as font:
        scale = font["head"].unitsPerEm
        cmap = dict(font.getBestCmap() or {})
        advances = {code: font["hmtx"][glyph][0] / scale for code, glyph in cmap.items()}
        return advances, font["hhea"].ascent / scale, -font["hhea"].descent / scale


def font_face(style, script):
    size, bold, italic = style.asian if script == "asian" else style.western
    return size, bold, italic


class Document:
    def __init__(self, data):
        self.package = ZipFile(io.BytesIO(data))
        entries = self.package.infolist()
        need(entries and entries[0].filename == "mimetype"
             and self.package.read(entries[0]) == ODF_MIMETYPES["odt"])
        need(len({entry.filename for entry in entries}) == len(entries))
        manifest = self.part(MANIFEST)
        need(manifest is not None and not any(node.tag == q("manifest:encryption-data") for node in manifest.iter()))
        self.content = self.part(CONTENT)
        need(self.content is not None and self.content.tag == q("office:document-content"))
        styles = self.part(STYLES)
        self.styles = Styles(styles, self.content)
        self.page = page_geometry(styles)
        self.characters = 0

    def close(self):
        self.package.close()

    def part(self, name):
        try:
            entry = self.package.getinfo(name)
        except KeyError:
            return None
        need(entry.file_size <= MAX_PART)
        parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
        root = etree.fromstring(self.package.read(entry), parser=parser)
        need(not root.getroottree().docinfo.doctype)
        return root

    def paragraphs(self):
        body = self.content.find(q("office:body"))
        need(body is not None and len(body) == 1 and body[0].tag == q("office:text"))
        text = body[0]
        checked(text, names("text:use-soft-page-breaks"))
        for node in text:
            if node.tag in (q("text:sequence-decls"), q("text:variable-decls"), q("text:soft-page-break")):
                continue
            if node.tag == q("office:forms"):
                need(len(node) == 0)
                continue
            need(node.tag in (q("text:p"), q("text:h")))
            checked(node, names("text:style-name", "text:outline-level", "text:id") | {XML_ID})
            style = self.styles.paragraph(node.get(q("text:style-name")))
            yield style, self.atoms(node, style)

    def atoms(self, paragraph, style):
        atoms = []
        state = {"space": True}

        def text(value, style, link, hard=False):
            if not value:
                return
            self.characters += len(value)
            need(self.characters <= MAX_CHARACTERS)
            if not hard:
                value = COLLAPSIBLE.sub(" ", value)
            script = "western"
            for char in value:
                if char == " " and not hard:
                    if state["space"]:
                        continue
                    state["space"] = True
                else:
                    state["space"] = False
                if char != " ":
                    script = "asian" if asian(char) else "western"
                size, bold, _ = font_face(style, script)
                advances, ascent, descent = metrics(bold)
                need(ord(char) in advances)
                atoms.append(Atom("char", char, advances[ord(char)] * size, ascent * size, descent * size,
                                  style, script, link, collapsible=char == " " and not hard))

        def walk(node, style, link):
            text(node.text, style, link)
            for child in node:
                if child.tag == q("text:span"):
                    checked(child, names("text:style-name", "text:class-names"))
                    need(not child.get(q("text:class-names")))
                    name = child.get(q("text:style-name"))
                    walk(child, self.styles.text(name, style) if name else style, link)
                elif child.tag == q("text:a"):
                    need(link is None)
                    checked(child, names("xlink:href", "xlink:type", "xlink:show", "text:style-name",
                                         "text:visited-style-name", "office:target-frame-name", "office:name",
                                         "office:title"))
                    href = child.get(q("xlink:href")) or ""
                    target = href if href.startswith("#") else None
                    if target is None:
                        need(urlsplit(href).scheme in ("http", "https") and urlsplit(href).netloc)
                        target = href
                    name = child.get(q("text:style-name"))
                    linked = (self.styles.text(name, style) if name else
                              replace(style, color=LINK_COLOR, underline=True, underline_color=None))
                    walk(child, linked, target)
                elif child.tag == q("text:s"):
                    checked(child, names("text:c"))
                    count = child.get(q("text:c")) or "1"
                    need(count.isdigit() and 1 <= int(count) <= 1000)
                    text(" " * int(count), style, link, hard=True)
                elif child.tag == q("text:line-break"):
                    checked(child, frozenset())
                    atoms.append(Atom("break", style=style))
                    state["space"] = True
                elif child.tag in (q("text:bookmark"), q("text:bookmark-start")):
                    checked(child, names("text:name") | {XML_ID})
                    atoms.append(Atom("mark", style=style, name=child.get(q("text:name")) or ""))
                elif child.tag in (q("text:bookmark-end"), q("text:soft-page-break")):
                    checked(child, names("text:name"))
                elif child.tag == q("draw:frame"):
                    atoms.append(self.image(child, style, link))
                    state["space"] = False
                else:
                    need(False)
                text(child.tail, style, link)

        walk(paragraph, style.text, None)
        return atoms

    def image(self, frame, style, link):
        checked(frame, names("text:anchor-type", "svg:width", "svg:height", "draw:name", "draw:z-index"))
        need(frame.get(q("text:anchor-type")) == "as-char")
        width, height = points(frame.get(q("svg:width"))), points(frame.get(q("svg:height")))
        need(0 < width <= 14400 and 0 < height <= 14400)
        images = [child for child in frame if child.tag not in (q("svg:title"), q("svg:desc"))]
        need(len(images) == 1 and images[0].tag == q("draw:image") and len(images[0]) == 0)
        checked(images[0], names("xlink:href", "xlink:type", "xlink:show", "xlink:actuate", "draw:mime-type"))
        href = unquote(images[0].get(q("xlink:href")) or "")
        path = PurePosixPath(href)
        need(href and not urlsplit(href).scheme and not path.is_absolute() and ".." not in path.parts)
        try:
            entry = self.package.getinfo(path.as_posix().removeprefix("./"))
        except KeyError:
            raise UnsupportedOdt from None
        need(entry.file_size <= MAX_PART)
        data = self.package.read(entry)
        with Image.open(io.BytesIO(data)) as picture:
            need(picture.format in ("PNG", "JPEG") and max(picture.size) <= MAX_IMAGE_SIDE)
        return Atom("image", width=width, ascent=height, height=height, style=style, link=link, image=data)


@dataclass
class Line:
    atoms: list
    left: float
    width: float


def lines(atoms, style, available):
    """Break the atoms greedily at spaces and around CJK characters."""
    result, current = [], []

    def limit():
        return available - style.margin_left - style.margin_right - (style.indent if not result else 0)

    def finish(items):
        while items and items[-1].collapsible:
            items.pop()
        result.append(items)

    def opening(atom):
        # A line may end after a space, beside a CJK character or beside a picture.
        return atom.collapsible or atom.kind == "image" or (atom.kind == "char" and asian(atom.char))

    for atom in atoms:
        if atom.kind == "break":
            finish(current)
            current = []
            continue
        if not current and atom.collapsible:
            continue
        used = sum(item.width for item in current)
        if current and atom.width > 0 and not atom.collapsible and used + atom.width > limit():
            if atom.kind == "image" or (atom.kind == "char" and asian(atom.char)):
                cut = len(current) - 1
            else:
                cut = next((index for index in range(len(current) - 1, -1, -1) if opening(current[index])),
                           len(current) - 1)
            rest = current[cut + 1:]
            finish(current[:cut + 1])
            while rest and rest[0].collapsible:
                rest.pop(0)
            current = rest
        current.append(atom)
    if current or not result:
        finish(current)
    return result


def layout(document):
    page = document.page
    available = page.width - page.left - page.right
    bottom = page.height - page.bottom
    pages, marks, y = [[]], {}, page.top
    for style, atoms in document.paragraphs():
        y += style.margin_top
        _, ascent_ratio, descent_ratio = metrics(False)
        empty = style.text.western[0]
        for index, items in enumerate(lines(atoms, style, available)):
            ascent = max([item.ascent for item in items if item.kind != "mark"] or [empty * ascent_ratio])
            descent = max([item.descent for item in items if item.kind != "mark"] or [empty * descent_ratio])
            height = (ascent + descent) * style.line_height
            if y + height > bottom and pages[-1]:
                pages.append([])
                need(len(pages) <= MAX_PAGES)
                y = page.top
            width = sum(item.width for item in items)
            start = page.left + style.margin_left + (style.indent if index == 0 else 0)
            free = available - style.margin_left - style.margin_right - (style.indent if index == 0 else 0)
            x = start + {"left": 0, "center": max(free - width, 0) / 2, "right": max(free - width, 0)}[style.align]
            baseline = y + ascent + (height - ascent - descent) / 2
            for item in items:
                if item.kind == "mark":
                    marks.setdefault(item.name, (len(pages) - 1, x, y))
                else:
                    pages[-1].append((x, baseline, item))
                x += item.width
            y += height
        y += style.margin_bottom
    return pages, marks


def subset_font(bold, characters):
    with TTFont(FONT_FILES[bold], recalcTimestamp=False) as font:
        options = subset.Options()
        options.drop_tables.append("meta")
        options.notdef_outline = True
        subsetter = subset.Subsetter(options)
        subsetter.populate(text="".join(sorted(characters | {" "})))
        subsetter.subset(font)
        output = io.BytesIO()
        font.save(output)
        return output.getvalue()


def runs(items):
    """Group neighbouring characters drawn with the same face and colour."""
    group = []
    for x, baseline, atom in items:
        if atom.kind != "char":
            if group:
                yield group
                group = []
            yield [(x, baseline, atom)]
            continue
        if group:
            _, last_baseline, last = group[-1]
            if (last.kind != "char" or last.style != atom.style or last.link != atom.link
                    or font_face(last.style, last.script) != font_face(atom.style, atom.script)
                    or last_baseline != baseline):
                yield group
                group = []
        group.append((x, baseline, atom))
    if group:
        yield group


def draw(pdf, page_handle, height, items, fonts, links, page_index):
    def insert(obj):
        # The page takes ownership of the object.
        raw.FPDFPage_InsertObject(page_handle, obj)

    def rectangle(x, y, width, thickness, rgb):
        path = raw.FPDFPageObj_CreateNewRect(x, y, width, thickness)
        if not path:
            raise PreviewError("ODT 미리보기 페이지를 만들 수 없습니다.")
        raw.FPDFPageObj_SetFillColor(path, *rgb, 255)
        raw.FPDFPath_SetDrawMode(path, raw.FPDF_FILLMODE_WINDING, 0)
        insert(path)

    for group in runs(items):
        x, baseline, atom = group[0]
        y = height - baseline
        width = sum(item.width for _, _, item in group)
        if atom.kind == "image":
            with Image.open(io.BytesIO(atom.image)) as picture:
                picture.load()
                canvas = Image.new("RGB", picture.size, "white")
                rgba = picture.convert("RGBA")
                canvas.paste(rgba, mask=rgba.getchannel("A"))
            pixels = canvas.tobytes("raw", "BGRX")
            buffer = ctypes.create_string_buffer(pixels, len(pixels))
            bitmap = raw.FPDFBitmap_CreateEx(canvas.width, canvas.height, raw.FPDFBitmap_BGRx,
                                             ctypes.cast(buffer, ctypes.c_void_p), canvas.width * 4)
            image = raw.FPDFPageObj_NewImageObj(pdf)
            try:
                if not (bitmap and image and raw.FPDFImageObj_SetBitmap(None, 0, image, bitmap)
                        and raw.FPDFImageObj_SetMatrix(image, atom.width, 0, 0, atom.height, x, y)):
                    if image:
                        raw.FPDFPageObj_Destroy(image)
                    raise PreviewError("ODT 그림을 미리보기에 넣을 수 없습니다.")
            finally:
                if bitmap:
                    raw.FPDFBitmap_Destroy(bitmap)
            insert(image)
        else:
            value = "".join(item.char for _, _, item in group)
            size, bold, italic = font_face(atom.style, atom.script)
            text = raw.FPDFPageObj_CreateTextObj(pdf, fonts[bold], size)
            if not text:
                raise PreviewError("ODT 미리보기 글꼴을 사용할 수 없습니다.")
            encoded = value.encode("utf-16-le") + b"\0\0"
            chars = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
            if not (raw.FPDFText_SetText(text, chars) and raw.FPDFPageObj_SetFillColor(text, *atom.style.color, 255)):
                raw.FPDFPageObj_Destroy(text)
                raise PreviewError("ODT 미리보기 글자를 넣을 수 없습니다.")
            raw.FPDFPageObj_Transform(text, 1, 0, ITALIC_SLANT if italic else 0, 1, x, y)
            insert(text)
            if atom.style.underline:
                rectangle(x, y - size * 0.12, width, max(size * 0.05, 0.5),
                          atom.style.underline_color or atom.style.color)
        if atom.link:
            top = max(item.ascent for _, _, item in group)
            bottom = max(item.descent for _, _, item in group)
            links.append((page_index, (x, y - bottom, x + width, y + top), atom.link))


def render(document, destination):
    pages, marks = layout(document)
    characters = {False: set(), True: set()}
    for items in pages:
        for _, _, atom in items:
            if atom.kind == "char":
                characters[font_face(atom.style, atom.script)[1]].add(atom.char)
    payloads = {bold: subset_font(bold, chars) for bold, chars in characters.items() if chars}
    page = document.page
    links = []
    output = io.BytesIO()
    with PDFIUM_LOCK, PdfDocument.new() as pdf:
        fonts, buffers = {}, []
        try:
            for bold, payload in payloads.items():
                buffer = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
                buffers.append(buffer)
                font = raw.FPDFText_LoadFont(pdf, buffer, len(payload), raw.FPDF_FONT_TRUETYPE, 1)
                if not font:
                    raise PreviewError("ODT 미리보기 글꼴을 불러올 수 없습니다.")
                fonts[bold] = font
            for index, items in enumerate(pages):
                with closing(pdf.new_page(page.width, page.height)) as canvas:
                    draw(pdf, canvas, page.height, items, fonts, links, index)
                    canvas.gen_content()
            pdf.save(output, flags=raw.FPDF_NO_INCREMENTAL)
        finally:
            for font in fonts.values():
                raw.FPDFFont_Close(font)
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(output.getvalue())))
    for index, rect, target in links:
        if target.startswith("#"):
            mark = marks.get(unquote(target[1:]))
            if mark is None:
                continue
            number, left, top = mark
            annotation = Link(rect=rect, border=[0, 0, 0], target_page_index=number,
                              fit=Fit.xyz(left=left, top=page.height - top))
        else:
            annotation = Link(rect=rect, border=[0, 0, 0], url=target)
        writer.add_annotation(page_number=index, annotation=annotation)
    with destination.open("wb") as stream:
        writer.write(stream)
    return len(pages), len(links)


def bookmark_links(path):
    """Return ``(page, rectangle, target page, target point)`` for each bookmark link in a built-in preview.

    Coordinates are fractions of the page measured from its top-left corner, so
    the desktop reader can place them over a page at any zoom.
    """
    reader = PdfReader(path)
    sizes = [(float(page.mediabox.width), float(page.mediabox.height)) for page in reader.pages]
    numbers = {page.indirect_reference.idnum: number for number, page in enumerate(reader.pages, 1)}
    links = []
    for number, page in enumerate(reader.pages, 1):
        width, height = sizes[number - 1]
        for reference in page.annotations or ():
            annotation = reference.get_object()
            if "/Dest" not in annotation:
                continue
            left, bottom, right, top = map(float, annotation["/Rect"])
            page_reference, _, x, y, _ = annotation["/Dest"]
            target = numbers[page_reference.idnum]
            target_width, target_height = sizes[target - 1]
            links.append((number, (left / width, 1 - top / height, right / width, 1 - bottom / height),
                          target, (float(x) / target_width, 1 - float(y) / target_height)))
    return links


def policy():
    fingerprints = [RENDERER]
    for path in FONT_FILES.values():
        info = path.stat()
        fingerprints.append((path.name, info.st_size, info.st_mtime_ns))
    return sha256(json.dumps(fingerprints).encode()).hexdigest()


def odt_reader_preview(digest, load_content, *, cache=None):
    """Return a built-in PDF of a supported ODT version, or ``None`` to use the existing preview."""
    started = time.perf_counter()
    folder = (CACHE if cache is None else cache) / FOLDER
    reason, pages, hit = None, 0, False
    try:
        path = folder / f"{digest}-{policy()}.pdf"
        if path.is_file():
            hit = True
            return path
        document = Document(load_content())
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=folder) as directory:
                staged = Path(directory) / "reader.pdf"
                pages, _ = render(document, staged)
                if not 0 < staged.stat().st_size <= MAX_PREVIEW:
                    raise PreviewError("ODT 미리보기가 너무 큽니다.")
                read_page_dimensions(staged)
                staged.replace(path)
        finally:
            document.close()
        return path
    except UnsupportedOdt:
        reason = "unsupported"
    except (BadZipFile, etree.XMLSyntaxError, KeyError, OSError, ValueError, TTLibError, PdfiumError, PyPdfError,
            PreviewError, UnidentifiedImageError, Image.DecompressionBombError) as error:
        reason = type(error).__name__
    finally:
        # Evidence for installed QA: the reader page came from this path, not a converter.
        render_trace.record("odt_native_preview", (time.perf_counter() - started) * 1000, extension="odt",
                            converter="none", ok=reason is None, cache_hit=hit, pages=pages, fallback=reason)
    return None
