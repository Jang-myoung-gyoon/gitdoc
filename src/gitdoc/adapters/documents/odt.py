"""Version-bound editing of native ODF Writer packages."""

import base64
import binascii
import hashlib
import io
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree
from PIL import Image

from formats import ODF_MIMETYPES

NS = {name: f"urn:oasis:names:tc:opendocument:xmlns:{part}:1.0" for name, part in {
    "office": "office", "text": "text", "style": "style", "table": "table", "draw": "drawing",
    "fo": "xsl-fo-compatible", "svg": "svg-compatible", "manifest": "manifest",
}.items()} | {"xlink": "http://www.w3.org/1999/xlink", "dc": "http://purl.org/dc/elements/1.1/"}
Q = {prefix: f"{{{uri}}}" for prefix, uri in NS.items()}
CONTENT, STYLES, MANIFEST = "content.xml", "styles.xml", "META-INF/manifest.xml"
NATIVE_TEXT_EDIT = "edit_odt_native_text"
# Editing never reads this variable. The VM preparation recipes still import its name.
NATIVE_TEXT_QA_FIXTURE = "GITDOC_ODT_NATIVE_TEXT_QA_SHA256"
NATIVE_TEXT_SCOPE = "하나의 글자 서식 구간에 속한 ODT 본문 텍스트 한 곳만 바꾸고 저장하세요."
NATIVE_TEXT_CONTAINERS = {Q["text"] + name for name in ("list", "list-item", "list-header", "section")}
PARAGRAPHS = {Q["text"] + name for name in ("p", "h")}
WHITE = {Q["text"] + name: value for name, value in (("s", " "), ("tab", "\t"), ("line-break", "\n"))}
COLOR = re.compile(r"#?[0-9a-fA-F]{6}")
LENGTH = re.compile(r"-?\d{1,4}(?:\.\d{1,4})?(?:mm|cm|in|pt)")
SHAPES = {"rectangle": "draw:rect", "ellipse": "draw:ellipse", "line": "draw:line", "text_box": "draw:frame"}
DRAWINGS = (*SHAPES.values(), "draw:custom-shape")


@lru_cache(maxsize=256)
def q(name):
    prefix, local = name.split(":")
    return Q[prefix] + local


def attributes(values):
    return {q(name): value for name, value in values.items()}


def element(name, parent=None, **values):
    create = etree.Element if parent is None else parent.makeelement
    attrs = {}
    for key, value in values.items():
        prefix, local = key.split("_", 1)
        attrs[q(f"{prefix}:{local.replace('_', '-')}")] = value
    result = create(q(name), attrs)
    if parent is not None:
        parent.append(result)
    return result


def require(condition, message="ODT 편집 값 또는 대상이 올바르지 않습니다."):
    if not condition:
        raise ValueError(message)


def integer(value, minimum, maximum):
    require(type(value) is int and minimum <= value <= maximum)
    return value


def checked_text(value, maximum=20000, multiline=True):
    require(isinstance(value, str))
    value = value.replace("\r\n", "\n").replace("\r", "\n") if multiline else value
    require(len(value) <= maximum and not re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]" if multiline
        else r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]", value))
    return value


def length(value, *, signed=False, positive=False):
    require(isinstance(value, str) and LENGTH.fullmatch(value) and (signed or not value.startswith("-")))
    require(not positive or float(value[:-2]) > 0)
    return value


def color(value):
    require(isinstance(value, str) and COLOR.fullmatch(value))
    return "#" + value.lstrip("#").lower()


def choice(value, choices):
    require(isinstance(value, str) and value in choices)
    return value


def yes_no(value, yes, no):
    require(type(value) is bool)
    return yes if value else no


def write_inline(node, text, previous=None):
    """Write significant whitespace using ODF inline elements."""
    for part in re.findall(r" +|\t|\n|[^ \t\n]+", text):
        if part.startswith(" "):
            previous = element("text:s", node)
            if len(part) > 1:
                previous.set(q("text:c"), str(len(part)))
        elif part in ("\n", "\t"):
            previous = element("text:line-break" if part == "\n" else "text:tab", node)
        elif previous is None:
            node.text = (node.text or "") + part
        else:
            previous.tail = (previous.tail or "") + part


@dataclass
class Slot:
    node: etree._Element
    field: str | None

    @property
    def text(self):
        if self.field is not None:
            return getattr(self.node, self.field)
        value = WHITE[self.node.tag]
        if value == " ":
            count = self.node.get(q("text:c"), "1")
            require(count.isascii() and count.isdigit() and len(count) <= 5)
            value *= integer(int(count), 1, 20000)
        return value

    def write(self, value, selection=None, style=None):
        if selection is None and self.field is not None and not re.search(r"[\t\n]| {2,}|^ | $", value):
            setattr(self.node, self.field, value or None)
            return
        insertion = etree.Element("inline")
        if selection is None:
            write_inline(insertion, value)
        else:
            first, last = selection
            write_inline(insertion, value[:first])
            span = element("text:span", insertion)
            span.set(q("text:style-name"), style)
            write_inline(span, value[first:last])
            write_inline(insertion, value[last:], span)
        self.place(insertion)

    def place(self, insertion):
        # Build the replacement at the original text/tail position. Move the
        # whitespace node's trailing text after the replacement when needed.
        if self.field == "text":
            parent, index, trailing = self.node, 0, ""
        else:
            parent = self.node.getparent()
            index = parent.index(self.node) + (self.field == "tail")
            trailing = self.node.tail or "" if self.field is None else ""
        previous = parent[index - 1] if index else None
        if self.field is None:
            parent.remove(self.node)
        else:
            setattr(self.node, self.field, None)
        owner, field = (parent, "text") if previous is None else (previous, "tail")
        setattr(owner, field, (getattr(owner, field) or "") + (insertion.text or ""))
        for child in insertion:
            parent.insert(index, child)
            index += 1
            owner, field = child, "tail"
        if trailing:
            setattr(owner, field, (getattr(owner, field) or "") + trailing)


def inline_groups(paragraph):
    groups = [[]]

    def visit(node):
        if node.text:
            groups[-1].append(Slot(node, "text"))
        for child in node:
            if child.tag == q("text:span"):
                visit(child)
            elif child.tag in WHITE:
                groups[-1].append(Slot(child, None))
            else:
                groups.append([])
                if child.tag == q("text:a"):
                    visit(child)
                    groups.append([])
            if child.tail:
                groups[-1].append(Slot(child, "tail"))

    visit(paragraph)
    populated = [group for group in groups if group]
    return populated or [[]]


def slot_ranges(group):
    start = 0
    for slot in group:
        end = start + len(slot.text)
        yield slot, start, end
        start = end


def replace_range(paragraph, group, first, last, replacement):
    if not group:
        Slot(paragraph, "text").write(replacement)
        return
    ranges = list(slot_ranges(group))
    if first == last:
        slot, start, _ = next((item for item in ranges if first <= item[2]), ranges[-1])
        old = slot.text
        slot.write(old[:first - start] + replacement + old[first - start:])
        return
    touched = [(slot, start, end) for slot, start, end in ranges if start < last and end > first]
    for index, (slot, start, end) in reversed(list(enumerate(touched))):
        old = slot.text
        slot.write(old[:max(0, first - start)] + (replacement if index == 0 else "") +
                   old[min(last, end) - start:])


def rendered_text(group, *, first=True, last=True):
    """Collapse stored whitespace like an ODF reader; explicit elements stay literal."""
    pieces = []
    collapsible = None
    space = first
    for slot in group:
        if slot.field is None:
            pieces.append(slot.text)
            if slot.node.tag != q("text:s"):
                space, collapsible = False, None
            continue
        for char in slot.text:
            if char not in " \t\r\n":
                pieces.append(char)
                space, collapsible = False, None
            elif not space:
                collapsible = len(pieces)
                pieces.append(" ")
                space = True
    if last and collapsible is not None:
        del pieces[collapsible]
    return "".join(pieces)


def splice_text(slot, first, last, replacement, previous, following):
    """Replace part of one text slot, encoding only whitespace a reader would drop.

    previous and following are the characters around the replacement, or None at
    the edge of the text group.
    """
    value = slot.text or ""
    insertion = etree.Element("inline")
    insertion.text = value[:first]
    child = None

    def append(text):
        if child is None:
            insertion.text = (insertion.text or "") + text
        else:
            child.tail = (child.tail or "") + text

    for match in re.finditer(r" +|\t|\n|[^ \t\n]+", replacement):
        part = match[0]
        if part in ("\t", "\n"):
            child = element("text:tab" if part == "\t" else "text:line-break", insertion)
        elif part.startswith(" "):
            before = replacement[match.start() - 1] if match.start() else previous
            after = replacement[match.end()] if match.end() < len(replacement) else following
            count = len(part)
            if all(char is not None and char not in " \t\r\n" for char in (before, after)):
                append(" ")
                count -= 1
            if count:
                child = element("text:s", insertion)
                if count > 1:
                    child.set(q("text:c"), str(count))
        else:
            append(part)
    append(value[last:])
    slot.place(insertion)


def changed_range(before, after):
    first = 0
    maximum = min(len(before), len(after))
    while first < maximum and before[first] == after[first]:
        first += 1
    suffix = 0
    while suffix < maximum - first and before[-1 - suffix] == after[-1 - suffix]:
        suffix += 1
    return first, len(before) - suffix, after[first:len(after) - suffix]


def character_properties(style):
    properties = {}
    for key, value in style.items():
        if key == "font":
            name = checked_text(value, 100, False).strip()
            require(name)
            properties.update({"fo:font-family": name, "style:font-family-asian": name,
                               "style:font-family-complex": name})
        elif key in ("size", "bold", "italic"):
            if key == "size":
                attribute, rendered = "font-size", f"{integer(value, 6, 120)}pt"
            elif key == "bold":
                attribute, rendered = "font-weight", yes_no(value, "bold", "normal")
            else:
                attribute, rendered = "font-style", yes_no(value, "italic", "normal")
            properties.update({f"fo:{attribute}": rendered, f"style:{attribute}-asian": rendered,
                               f"style:{attribute}-complex": rendered})
        elif key in ("underline", "strike"):
            name = "underline" if key == "underline" else "line-through"
            properties[f"style:text-{name}-style"] = yes_no(value, "solid", "none")
        elif key in ("color", "highlight"):
            properties["fo:color" if key == "color" else "fo:background-color"] = (
                "transparent" if key == "highlight" and value == "transparent" else color(value))
        elif key == "script":
            properties["style:text-position"] = {"super": "super 58%", "sub": "sub 58%",
                                                 "normal": "0% 100%"}[choice(value, ("super", "sub", "normal"))]
        else:
            require(False, "지원하는 ODT 글자 서식을 선택하세요.")
    return properties


def paragraph_properties(style):
    properties = {}
    for key, value in style.items():
        if key == "align":
            properties["fo:text-align"] = choice(value, ("left", "center", "right", "justify"))
        elif key in ("margin_left", "margin_right", "margin_top", "margin_bottom", "text_indent", "line_height", "padding"):
            properties["fo:" + key.replace("_", "-")] = length(value, signed=key == "text_indent")
        elif key in ("background", "border"):
            properties["fo:" + ("background-color" if key == "background" else key)] = (
                color(value) if key == "background" else f"0.5pt solid {color(value)}")
        elif key == "page_break":
            properties["fo:break-before"] = yes_no(value, "page", "auto")
        elif key in ("keep_with_next", "keep_together"):
            properties["fo:" + key.replace("_", "-")] = yes_no(value, "always", "auto")
        elif key in ("widows", "orphans"):
            properties[f"fo:{key}"] = str(integer(value, 0, 10))
        elif key == "direction":
            properties["style:writing-mode"] = choice(value, ("lr-tb", "rl-tb", "page"))
        else:
            require(False, "지원하는 ODT 문단 서식을 선택하세요.")
    return properties


@dataclass
class Block:
    paragraph: etree._Element
    group: list
    section: str
    part: str

    @property
    def text(self):
        size = 0
        pieces = []
        for slot in self.group:
            value = slot.text
            size += len(value)
            require(size <= 200000, "편집할 ODT 문단이 너무 큽니다.")
            pieces.append(value)
        return "".join(pieces)


class Writer:
    def __init__(self, package, parse_part):
        self.package = package
        self.content = parse_part(package, CONTENT)
        self.body = self.content.find("./office:body/office:text", NS)
        require(self.content.tag == q("office:document-content") and self.body is not None and
                package.getinfo("mimetype").file_size == len(ODF_MIMETYPES["odt"]) and
                package.read("mimetype") == ODF_MIMETYPES["odt"])
        self.styles = parse_part(package, STYLES) if STYLES in package.namelist() else None
        self.manifest = parse_part(package, MANIFEST)
        require(self.manifest.tag == q("manifest:manifest"))
        # An lxml element without children is falsy, so check for presence instead of truth.
        require(next(self.manifest.iter(q("manifest:encryption-data")), None) is None,
                "암호화된 ODT는 편집할 수 없습니다.")
        self.parts = {}
        self.additions = {}
        self.used_names = {value for root in (self.content, self.styles) if root is not None
                           for node in root.iter() for key, value in node.attrib.items()
                           if key in {q("style:name"), q("table:name"), q("draw:name"), q("text:name"),
                                      q("office:name"), q("text:id"), q("draw:id")}}
        self.sequence = 0
        self.style_cache = {}
        self.following = {}

    def ensure_editable(self):
        require(not any(info.filename.lower().startswith("meta-inf/") and
                        "signature" in info.filename.lower() for info in self.package.infolist()),
                "서명된 ODT는 편집할 수 없습니다.")
        require(not any(node.tag in (q("text:changed-region"), q("text:change"), q("text:change-start"),
                                     q("text:change-end")) or
                        node.get(q("text:track-changes")) in ("true", "1") or
                        node.tag != q("text:section") and node.get(q("text:protection-key")) is not None
                        for node in self.body.iter()),
                "변경 추적 또는 보호가 적용된 ODT는 편집할 수 없습니다.")

    def name(self):
        while True:
            self.sequence += 1
            name = f"GitDoc{self.sequence}"
            if name not in self.used_names:
                self.used_names.add(name)
                return name

    @staticmethod
    def writable(node):
        return not any(item.get(q("text:protected")) in ("true", "1") or
                       item.get(q("table:protected")) in ("true", "1") or
                       item.tag in {q("text:tracked-changes"), q("text:deletion"),
                                    q("text:table-of-content"), q("text:alphabetical-index"),
                                    q("text:bibliography"), q("text:illustration-index"),
                                    q("text:section-source")} or
                       item.tag == q("text:section") and (
                           item.find(q("text:section-source")) is not None or
                           item.get(q("text:protection-key")) is not None)
                       for item in (node, *node.iterancestors()))

    @staticmethod
    def editable_cell(node):
        for ancestor in node.iterancestors():
            if ancestor.tag == q("table:table-cell") and (
                    ancestor.get(q("office:value-type"), "string") != "string" or
                    q("table:formula") in ancestor.attrib or
                    ancestor.get(q("table:number-columns-repeated"), "1") != "1"):
                return False
            if ancestor.tag == q("table:table-row") and ancestor.get(q("table:number-rows-repeated"), "1") != "1":
                return False
        return True

    def blocks(self):
        parts = [(CONTENT, self.body, "본문")]
        if self.styles is not None:
            for node in self.styles.findall("./office:master-styles/style:master-page/*", NS):
                local = etree.QName(node).localname
                if node.tag.startswith(Q["style"]) and local.startswith(("header", "footer")):
                    parts.append((STYLES, node, "머리글" if local.startswith("header") else "바닥글"))
        labels = attributes({"table:table-cell": "표 셀", "text:note-body": "각주·미주",
                             "office:annotation": "메모", "draw:text-box": "텍스트 상자"})
        for part, root, section in parts:
            for paragraph in root.iter(*PARAGRAPHS):
                if not self.writable(paragraph) or not self.editable_cell(paragraph):
                    continue
                location = next((labels[node.tag] for node in paragraph.iterancestors()
                                 if node.tag in labels), section)
                for group in inline_groups(paragraph):
                    yield Block(paragraph, group, location, part)

    def automatic_styles(self, part):
        root = self.content if part == CONTENT else self.styles
        styles = root.find(q("office:automatic-styles"))
        if styles is None:
            styles = etree.Element(q("office:automatic-styles"))
            before = root.find(q("office:body" if part == CONTENT else "office:master-styles"))
            root.insert(root.index(before) if before is not None else len(root), styles)
        return styles

    def derived_style(self, part, family, parent, properties):
        key = (part, family, parent, tuple((name, tuple(values.items())) for name, values in properties.items()))
        if key in self.style_cache:
            return self.style_cache[key]
        styles = self.automatic_styles(part)
        existing = next((node for node in styles.findall(q("style:style"))
                         if node.get(q("style:name")) == parent and node.get(q("style:family")) == family), None)
        name = self.name()
        if existing is None:
            node = element("style:style", styles, style_name=name, style_family=family)
            if parent:
                node.set(q("style:parent-style-name"), parent)
        else:
            node = deepcopy(existing)
            node.set(q("style:name"), name)
            styles.append(node)
        for property_name, values in properties.items():
            prop = node.find(q("style:" + property_name))
            if prop is None:
                prop = element("style:" + property_name, node)
            prop.attrib.update(attributes(values))
        self.style_cache[key] = name
        return name

    def format_paragraph(self, block, style):
        style = dict(style)
        paragraph = block.paragraph
        named = style.pop("named_style", None)
        level = style.pop("heading", None)
        if named is not None:
            require(self.styles is not None and any(
                node.get(q("style:name")) == named and node.get(q("style:family")) == "paragraph"
                for node in self.styles.findall("./office:styles/style:style", NS)), "ODT 문단 스타일이 없습니다.")
            paragraph.set(q("text:style-name"), named)
        if level is not None:
            integer(level, 0, 10)
            paragraph.tag = q("text:h" if level else "text:p")
            if level:
                paragraph.set(q("text:outline-level"), str(level))
            else:
                paragraph.attrib.pop(q("text:outline-level"), None)
        tabs = style.pop("tabs", None)
        if style or tabs is not None:
            name = self.derived_style(block.part, "paragraph", paragraph.get(q("text:style-name")), {
                "paragraph-properties": paragraph_properties(style),
            })
            paragraph.set(q("text:style-name"), name)
            if tabs is not None:
                require(isinstance(tabs, list) and len(tabs) <= 32)
                # Tab stops are children of paragraph-properties in ODF.
                automatic = self.automatic_styles(block.part)
                generated = next(node for node in automatic if node.get(q("style:name")) == name)
                independent = deepcopy(generated)
                name = self.name()
                independent.set(q("style:name"), name)
                automatic.append(independent)
                paragraph.set(q("text:style-name"), name)
                properties = independent.find(q("style:paragraph-properties"))
                previous = properties.find(q("style:tab-stops"))
                if previous is not None:
                    properties.remove(previous)
                stops = element("style:tab-stops", properties)
                for position in tabs:
                    element("style:tab-stop", stops).set(q("style:position"), length(position))

    def format_text(self, block, group, selection, style):
        properties = character_properties(style)
        if selection is None:
            first, last = 0, sum(len(slot.text) for slot in group)
        else:
            require(isinstance(selection, list) and len(selection) == 2)
            size = sum(len(slot.text) for slot in group)
            first, last = integer(selection[0], 0, size), integer(selection[1], 0, size)
        require(first < last, "서식을 적용할 ODT 글자 범위를 선택하세요.")
        name = self.derived_style(block.part, "text", None, {"text-properties": properties})
        for slot, start, end in reversed(list(slot_ranges(group))):
            if first < end and last > start:
                slot.write(slot.text, (max(first - start, 0), min(last, end) - start), name)

    def edit_blocks(self, changes, blocks):
        require(isinstance(changes, list) and 1 <= len(changes) <= 1000)
        seen = set()
        paragraphs = set()
        for change in changes:
            require(isinstance(change, dict) and not change.keys() -
                    {"id", "text", "style", "selection", "paragraph", "case"})
            number = integer(change.get("id"), 1, len(blocks))
            require(number not in seen)
            seen.add(number)
            block = blocks[number - 1]
            before = block.text
            after = checked_text(change.get("text", before))
            style = change.get("style", {})
            paragraph = change.get("paragraph", {})
            require(isinstance(style, dict) and isinstance(paragraph, dict))
            style, paragraph = dict(style), dict(paragraph)
            if "align" in style:
                require("align" not in paragraph)
                paragraph["align"] = style.pop("align")
            selection = change.get("selection")
            if selection is not None:
                require(isinstance(selection, list) and len(selection) == 2)
                first, last = (integer(index, 0, len(after)) for index in selection)
                require(first < last)
            else:
                first, last = 0, len(after)
            case = change.get("case")
            if case is not None:
                transform = {"upper": str.upper, "lower": str.lower,
                             "title": str.title}[choice(case, ("upper", "lower", "title"))]
                converted = transform(after[first:last])
                after = checked_text(after[:first] + converted + after[last:])
                selection = [first, first + len(converted)]
            if after != before:
                # Anchor in this group's first surviving container. Its group may
                # have disappeared entirely when the input was cleared.
                groups = inline_groups(block.paragraph)
                group_index = next(index for index, group in enumerate(groups) if group == block.group)
                replace_range(block.paragraph, block.group, *changed_range(before, after))
                cell = next(block.paragraph.iterancestors(q("table:table-cell")), None)
                if cell is not None:
                    cell.attrib.pop(q("office:string-value"), None)
                if after:
                    block.group = inline_groups(block.paragraph)[group_index]
            if style:
                require(after)
                self.format_text(block, block.group, selection, style)
            if paragraph:
                require(block.paragraph not in paragraphs, "문단 서식은 문단마다 한 번만 지정하세요.")
                paragraphs.add(block.paragraph)
                self.format_paragraph(block, paragraph)
            if after != before or style or paragraph:
                self.mark(block.part)

    def replace(self, blocks, find, replacement, occurrence=None):
        find = checked_text(find, 300, False)
        replacement = checked_text(replacement, 2000)
        require(find and find != replacement)
        if occurrence is not None:
            integer(occurrence, 1, 10000)
        count = 0
        for block in blocks:
            matches = []
            for match in re.finditer(re.escape(find), block.text):
                count += 1
                require(count <= 10000, "한 번에 바꿀 수 있는 항목 수를 초과했습니다.")
                if occurrence is None or occurrence == count:
                    matches.append(match.span())
            # Apply the group once so original slot offsets remain valid.
            if matches:
                self.replace_matches(block, matches, replacement)
                self.mark(block.part)
            if occurrence is not None and count >= occurrence:
                break

    def body_paragraph(self, block):
        if block.part != CONTENT:
            return False
        for ancestor in block.paragraph.iterancestors():
            if ancestor is self.body:
                return True
            if ancestor.tag not in NATIVE_TEXT_CONTAINERS:
                return False
        return False

    @staticmethod
    def native_text_slot(block, first, last):
        """Find the one text position that holds the range without crossing a style run."""
        ranges = list(slot_ranges(block.group))
        for slot, start, end in ranges:
            if slot.field is not None and start <= first and last <= end:
                return slot, start
        require(first == last, NATIVE_TEXT_SCOPE)
        if not ranges:
            return Slot(block.paragraph, "text"), first
        # Only explicit whitespace elements touch this insertion point.
        for slot, _, end in ranges:
            if end == first:
                return Slot(slot.node, "tail"), first
        node = ranges[0][0].node
        previous = node.getprevious()
        return (Slot(node.getparent(), "text") if previous is None else Slot(previous, "tail")), first

    def replace_native_text(self, blocks, fields):
        keys = fields.keys() - {"operation"}
        if keys == {"changes"}:
            changes = fields["changes"]
            require(isinstance(changes, list) and len(changes) == 1, NATIVE_TEXT_SCOPE)
            change, = changes
            require(isinstance(change, dict) and change.keys() == {"id", "text"}, NATIVE_TEXT_SCOPE)
            block = blocks[integer(change["id"], 1, len(blocks)) - 1]
            before, after = block.text, checked_text(change["text"])
            first, last, replacement = changed_range(before, after)
        else:
            require(keys == {"find", "replacement"}, NATIVE_TEXT_SCOPE)
            find = checked_text(fields["find"], 300, False)
            replacement = checked_text(fields["replacement"], 2000, False)
            require(find and find != replacement, NATIVE_TEXT_SCOPE)
            matches = []
            for candidate in blocks:
                for match in re.finditer(re.escape(find), candidate.text):
                    matches.append((candidate, *match.span()))
                    require(len(matches) == 1, NATIVE_TEXT_SCOPE)
            require(matches, NATIVE_TEXT_SCOPE)
            (block, first, last), = matches
            before = block.text
            after = before[:first] + replacement + before[last:]
        require(before != after and self.body_paragraph(block), NATIVE_TEXT_SCOPE)
        slot, start = self.native_text_slot(block, first, last)
        groups = inline_groups(block.paragraph)
        index = groups.index(block.group)
        edges = {"first": index == 0, "last": index == len(groups) - 1}
        exact = rendered_text(block.group, **edges) == before
        if exact:
            # Reconsider the spaces beside the edit, since a deletion can join them.
            value = slot.text or ""
            head, tail = value[:first - start], value[last - start:]
            left = len(head) - len(head.rstrip(" "))
            right = len(tail) - len(tail.lstrip(" "))
            replacement = " " * left + replacement + " " * right
            first, last = first - left, last + right
        else:
            # Stored whitespace differs from the displayed text. Change words only.
            require(first < last and replacement and
                    not re.search(r"[ \t\r\n]", before[first:last] + replacement), NATIVE_TEXT_SCOPE)
        splice_text(slot, first - start, last - start, replacement,
                    before[first - 1] if first else None, before[last] if last < len(before) else None)
        block.group = inline_groups(block.paragraph)[index] if after else []
        require(block.text == after and (not exact or rendered_text(block.group, **edges) == after),
                NATIVE_TEXT_SCOPE)
        self.mark()

    @staticmethod
    def replace_matches(block, matches, replacement):
        # Each slot is rewritten at most once. Unmatched text retains its style
        # even when several replacements cross different styled spans.
        ranges = list(slot_ranges(block.group))
        replacements = [[] for _ in ranges]
        slot_index = 0
        for first, last in matches:
            while ranges[slot_index][2] <= first:
                slot_index += 1
            for index in range(slot_index, len(ranges)):
                _, start, end = ranges[index]
                if start >= last:
                    break
                replacements[index].append((max(first - start, 0), min(last, end) - start,
                                            replacement if index == slot_index else ""))
        for (slot, _, _), changes in reversed(list(zip(ranges, replacements))):
            if changes:
                result = slot.text
                for first, last, value in reversed(changes):
                    result = result[:first] + value + result[last:]
                slot.write(result)

    def mark(self, part=CONTENT):
        self.parts[part] = self.content if part == CONTENT else self.styles

    def objects(self):
        nodes = self.body.iter(q("table:table"), q("office:annotation"), *(q(name) for name in DRAWINGS))
        return [node for node in nodes if self.writable(node) and (
            node.tag != q("draw:frame") or
            any(child.tag in (q("draw:image"), q("draw:text-box")) for child in node)
            and all(child.tag in (q("draw:image"), q("draw:text-box"), q("svg:title"), q("svg:desc"))
                    for child in node))]

    def anchored(self, block, *, body=False):
        paragraph = block.paragraph
        require(paragraph.getparent() is not None and self.writable(paragraph) and self.editable_cell(paragraph))
        if body:
            require(block.part == CONTENT and paragraph.getparent() is self.body,
                    "본문 최상위 문단을 선택하세요.")
        self.mark(block.part)
        return paragraph

    def list_paragraph(self, block, kind, start=None):
        self.make_list([block], [1], kind, start)

    def make_list(self, blocks, levels, kind, start=None):
        paragraphs = [self.anchored(block, body=True) for block in blocks]
        require(all(left.getnext() is right for left, right in zip(paragraphs, paragraphs[1:])),
                "본문에서 연속된 문단을 선택하세요.")
        kind = choice(kind, ("bullet", "number"))
        require(start is None or kind == "number")
        if start is not None:
            integer(start, 1, 9999)
        require(isinstance(levels, list) and len(levels) == len(paragraphs))
        levels = [integer(level, 1, 10) for level in levels]
        require(levels[0] == 1 and all(right <= left + 1 for left, right in zip(levels, levels[1:])))
        name = self.name()
        list_style = element("text:list-style", self.automatic_styles(CONTENT))
        list_style.set(q("style:name"), name)
        for level in range(1, max(levels) + 1):
            definition = element("text:list-level-style-bullet" if kind == "bullet" else
                                 "text:list-level-style-number", list_style, text_level=str(level))
            if kind == "bullet":
                definition.set(q("text:bullet-char"), ("•", "◦", "▪")[(level - 1) % 3])
            else:
                definition.set(q("style:num-format"), "1")
                definition.set(q("style:num-suffix"), ".")
            properties = element("style:list-level-properties", definition)
            properties.set(q("text:list-level-position-and-space-mode"), "label-alignment")
            aligned = element("style:list-level-label-alignment", properties, text_label_followed_by="listtab")
            aligned.attrib.update(attributes({"text:list-tab-stop-position": f"{level * 7}mm",
                                              "fo:margin-left": f"{level * 7}mm", "fo:text-indent": "-4mm"}))
        root = element("text:list")
        root.set(q("text:style-name"), name)
        paragraphs[0].addprevious(root)
        lists = [root]
        previous = None
        for index, (level, paragraph) in enumerate(zip(levels, paragraphs)):
            lists = lists[:level]
            if level > len(lists):
                lists.append(element("text:list", previous))
            item = element("text:list-item", lists[-1])
            if index == 0 and start is not None:
                item.set(q("text:start-value"), str(start))
            item.append(paragraph)
            previous = item

    @staticmethod
    def table_cell(row):
        cell = element("table:table-cell", row)
        cell.set(q("office:value-type"), "string")
        return element("text:p", cell)

    def insert_after(self, anchor, child):
        previous = self.following.get(anchor)
        if previous is None or previous.getparent() is not anchor.getparent():
            previous = anchor
        previous.addnext(child)
        self.following[anchor] = child

    def insert_table(self, block, rows, columns, header=False, values=None):
        paragraph = self.anchored(block, body=True)
        rows, columns = integer(rows, 1, 100), integer(columns, 1, 50)
        require(type(header) is bool and (not header or rows > 1))
        if values is not None:
            require(isinstance(values, list) and len(values) == rows and
                    all(isinstance(row, list) and len(row) == columns for row in values))
        table = element("table:table", table_name=self.name())
        self.insert_after(paragraph, table)
        for _ in range(columns):
            element("table:table-column", table)
        header_rows = element("table:table-header-rows", table) if header else None
        for row_index in range(rows):
            row = element("table:table-row", header_rows if row_index == 0 and header else table)
            for column in range(columns):
                cell = self.table_cell(row)
                if values is not None:
                    write_inline(cell, checked_text(values[row_index][column], 2000))

    def table_grid(self, node):
        columns = node.findall(q("table:table-column"))
        rows = node.findall("./table:table-header-rows/table:table-row", NS) + node.findall(q("table:table-row"))
        require(columns and rows and len(columns) <= 100 and len(rows) <= 1000 and
                all(child.tag in {q("table:table-column"), q("table:table-row"), q("table:table-header-rows")}
                    for child in node) and len(node.findall(q("table:table-header-rows"))) <= 1,
                "명시적인 직사각형 ODT 표를 선택하세요.")
        for row in rows:
            require(len(row) == len(columns) and all(cell.tag == q("table:table-cell") for cell in row))
        require(all(not any(attr in child.attrib for attr in (
            q("table:number-columns-repeated"), q("table:number-rows-repeated"),
            q("table:number-columns-spanned"), q("table:number-rows-spanned"),
            q("table:formula"))) and self.writable(child)
            for child in (*columns, *rows, *(cell for row in rows for cell in row))),
            "반복·병합·보호 셀 또는 수식이 있는 ODT 표를 변경할 수 없습니다.")
        return rows, columns

    @staticmethod
    def plain_cell(cell):
        require(cell.get(q("office:value-type"), "string") == "string" and len(cell) == 1
                and cell[0].tag == q("text:p") and all(child.tag in WHITE for child in cell[0]),
                "간단한 텍스트 표 셀을 선택하세요.")
        return cell[0]

    def text_to_table(self, block, header=False):
        paragraph = self.anchored(block, body=True)
        require(paragraph.tag == q("text:p") and not paragraph.attrib
                and all(child.tag in WHITE for child in paragraph), "서식 없는 본문 문단을 선택하세요.")
        values = [row.split("\t") for row in checked_text(block.text).split("\n")]
        columns = max(map(len, values))
        require(columns > 1)
        self.insert_table(block, len(values), columns, header,
                          [row + [""] * (columns - len(row)) for row in values])
        paragraph.getparent().remove(paragraph)

    def table_to_text(self, node):
        require(node.tag == q("table:table") and node.getparent() is self.body and self.writable(node))
        rows, _ = self.table_grid(node)
        for row in rows:
            values = ["".join(slot.text for slot in inline_groups(self.plain_cell(cell))[0]) for cell in row]
            require(all("\n" not in value and "\t" not in value for value in values))
            paragraph = element("text:p")
            node.addprevious(paragraph)
            write_inline(paragraph, checked_text("\t".join(values)))
        self.body.remove(node)
        self.mark()

    def edit_table(self, node, action, index=None, width=None, height=None, column=None,
                   background=None, border=None, padding=None, vertical_align=None, keep=None,
                   values=None, descending=False):
        require(node.tag == q("table:table") and node.getparent() is not None and self.writable(node)
                and not any(not self.writable(child) for child in node.iterdescendants()))
        self.mark()
        action = choice(action, ("delete", "insert_row", "delete_row", "insert_column", "delete_column",
                                 "column_width", "row_height", "repeat_header", "format_cell", "keep_row",
                                 "paste_cells", "sort_rows"))
        if action == "delete":
            node.getparent().remove(node)
            return
        rows, columns = self.table_grid(node)
        if action == "repeat_header":
            require(len(rows) > 1 and rows[0].getparent() is node)
            header = node.makeelement(q("table:table-header-rows"))
            rows[0].addprevious(header)
            header.append(rows[0])
            return
        if action == "paste_cells":
            first_row = integer(index, 1, len(rows)) - 1
            first_column = integer(column, 1, len(columns)) - 1
            require(isinstance(values, list) and 1 <= len(values) <= min(100, len(rows) - first_row)
                    and isinstance(values[0], list) and
                    1 <= len(values[0]) <= min(50, len(columns) - first_column))
            require(all(isinstance(row, list) and len(row) == len(values[0]) for row in values))
            for row_number, row_values in enumerate(values, first_row):
                for column_number, value in enumerate(row_values, first_column):
                    cell = rows[row_number][column_number]
                    paragraph = self.plain_cell(cell)
                    paragraph.text = None
                    for child in list(paragraph):
                        paragraph.remove(child)
                    cell.attrib.pop(q("office:string-value"), None)
                    write_inline(paragraph, checked_text(value, 2000))
            return
        if action == "sort_rows":
            require(type(descending) is bool)
            field = integer(column, 1, len(columns)) - 1
            sortable = []
            for row in rows:
                if row.getparent() is node:
                    cells = [self.plain_cell(cell) for cell in row]
                    key = "".join(slot.text for slot in inline_groups(cells[field])[0])
                    sortable.append((row, key.casefold()))
            for row, _ in sorted(sortable, key=lambda item: item[1], reverse=descending):
                node.append(row)
            return
        if action == "format_cell":
            cell = rows[integer(index, 1, len(rows)) - 1][integer(column, 1, len(columns)) - 1]
            props = {}
            if background is not None:
                props["fo:background-color"] = color(background)
            if border is not None:
                props["fo:border"] = f"0.5pt solid {color(border)}"
            if padding is not None:
                props["fo:padding"] = length(padding)
            if vertical_align is not None:
                props["style:vertical-align"] = choice(vertical_align, ("top", "middle", "bottom"))
            require(props)
            self.table_style(cell, "table-cell", props)
            return
        targets = columns if action.endswith("column") or action == "column_width" else rows
        insert = action.startswith("insert")
        offset = integer(index, 1, len(targets) + insert) - 1
        if action in ("column_width", "row_height"):
            family, property_name, value = (("table-column", "column-width", width) if action == "column_width"
                                            else ("table-row", "row-height", height))
            self.table_style(targets[offset], family, {"style:" + property_name: length(value, positive=True)})
        elif action == "keep_row":
            self.table_style(rows[offset], "table-row", {"fo:keep-together": yes_no(keep, "always", "auto")})
        elif action.endswith("row"):
            if insert:
                row = element("table:table-row")
                for _ in columns:
                    self.table_cell(row)
                if offset == len(rows):
                    rows[-1].addnext(row)
                else:
                    rows[offset].addprevious(row)
            else:
                require(len(rows) > 1 and (rows[offset].getparent() is not node or
                                          any(row.getparent() is node for row in rows if row is not rows[offset])))
                parent = rows[offset].getparent()
                parent.remove(rows[offset])
                if parent is not node and not len(parent):
                    node.remove(parent)
        else:
            if insert:
                column = element("table:table-column")
                if offset == len(columns):
                    columns[-1].addnext(column)
                else:
                    columns[offset].addprevious(column)
                for row in rows:
                    self.table_cell(row)
                    row.insert(offset, row[-1])
            else:
                require(len(columns) > 1)
                node.remove(columns[offset])
                for row in rows:
                    row.remove(row[offset])

    def table_style(self, node, family, properties):
        name = self.derived_style(CONTENT, family, node.get(q("table:style-name")), {
            family + "-properties": properties,
        })
        node.set(q("table:style-name"), name)

    def drawing_style(self, drawing, part, fill=None, stroke=None, wrap=None, opacity=None):
        properties = {}
        if fill is not None:
            properties["draw:fill"] = "solid"
            properties["draw:fill-color"] = color(fill)
        if stroke is not None:
            properties["draw:stroke"] = "solid"
            properties["svg:stroke-color"] = color(stroke)
        if wrap is not None:
            properties["style:wrap"] = choice(wrap, ("none", "parallel", "run-through"))
        if opacity is not None:
            properties["draw:opacity"] = f"{integer(opacity, 0, 100)}%"
        if properties:
            name = self.derived_style(part, "graphic", drawing.get(q("draw:style-name")), {
                "graphic-properties": properties,
            })
            drawing.set(q("draw:style-name"), name)

    def geometry(self, node, width, height):
        width, height = length(width, positive=True), length(height, positive=True)
        if node.tag == q("draw:line"):
            x, y = node.get(q("svg:x1")), node.get(q("svg:y1"))
            require(x in ("0mm", "0cm") and y in ("0mm", "0cm"),
                    "원점이 지정된 ODT 선만 크기를 변경할 수 있습니다.")
            node.attrib.update(attributes({"svg:x2": width, "svg:y2": height}))
        else:
            node.attrib.update(attributes({"svg:width": width, "svg:height": height}))

    def insert_shape(self, block, kind, width, height, text=None, fill=None, stroke=None):
        paragraph = self.anchored(block)
        node = element(SHAPES[choice(kind, SHAPES)], paragraph, draw_name=self.name())
        node.set(q("text:anchor-type"), "as-char")
        if kind == "line":
            node.attrib.update(attributes({"svg:x1": "0mm", "svg:y1": "0mm"}))
        self.geometry(node, width, height)
        self.drawing_style(node, block.part, fill, stroke)
        if kind == "text_box":
            textbox = element("draw:text-box", node)
            write_inline(element("text:p", textbox), checked_text(text or "", 2000))
        elif text is not None:
            require(kind != "line")
            write_inline(element("text:p", node), checked_text(text, 2000))

    def image_data(self, encoded):
        require(isinstance(encoded, str) and len(encoded) <= 8 * 1024 * 1024)
        try:
            payload = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(payload), formats=("PNG", "JPEG")) as image:
                require(0 < image.width * image.height <= 25_000_000 and not getattr(image, "is_animated", False))
                extension = {"PNG": "png", "JPEG": "jpg"}[image.format]
                image.verify()
        except (binascii.Error, OSError, Image.DecompressionBombError, SyntaxError) as error:
            raise ValueError("PNG 또는 JPEG 그림을 확인하세요.") from error
        path = f"Pictures/gitdoc-{hashlib.sha256(payload).hexdigest()}.{extension}"
        media_type = {"png": "image/png", "jpg": "image/jpeg"}[extension]
        exists = path in self.package.namelist()
        if exists:
            require(self.package.read(path) == payload)
        elif path not in self.additions:
            self.additions[path] = payload
        entries = [entry for entry in self.manifest.findall(q("manifest:file-entry"))
                   if entry.get(q("manifest:full-path")) == path]
        if entries:
            require(len(entries) == 1 and entries[0].get(q("manifest:media-type")) == media_type)
        else:
            entry = element("manifest:file-entry", self.manifest)
            entry.attrib.update(attributes({"manifest:full-path": path, "manifest:media-type": media_type}))
            self.parts[MANIFEST] = self.manifest
        return path

    @staticmethod
    def alternative(node, value):
        title = node.find(q("svg:desc"))
        if title is None:
            title = element("svg:desc", node)
        title.text = checked_text(value, 1000)

    def insert_image(self, block, data, width, height, alt=""):
        paragraph = self.anchored(block)
        frame = element("draw:frame", paragraph, draw_name=self.name())
        frame.set(q("text:anchor-type"), "as-char")
        self.geometry(frame, width, height)
        picture = element("draw:image", frame)
        picture.attrib.update(attributes({"xlink:href": self.image_data(data), "xlink:type": "simple",
                                          "xlink:show": "embed", "xlink:actuate": "onLoad"}))
        if alt:
            self.alternative(frame, alt)

    def edit_drawing(self, node, action, width=None, height=None, fill=None, stroke=None,
                     wrap=None, opacity=None, alt=None, z_index=None, data=None):
        require(node.tag in {q(name) for name in DRAWINGS} and node.getparent() is not None
                and self.writable(node))
        self.mark()
        if choice(action, ("delete", "format", "replace_image")) == "delete":
            require(not any(not self.writable(child) for child in node.iterdescendants()))
            parent, index, tail = node.getparent(), node.getparent().index(node), node.tail
            parent.remove(node)
            if tail:
                owner, field = (parent[index - 1], "tail") if index else (parent, "text")
                setattr(owner, field, (getattr(owner, field) or "") + tail)
            return
        if width is not None or height is not None:
            self.geometry(node, width, height)
        if wrap is not None:
            require(node.get(q("text:anchor-type")) in ("paragraph", "char", "page", "frame"),
                    "줄 바꿈은 고정 앵커의 ODT 개체에만 적용할 수 있습니다.")
        self.drawing_style(node, CONTENT, fill, stroke, wrap, opacity)
        if alt is not None:
            self.alternative(node, alt)
        if z_index is not None:
            node.set(q("draw:z-index"), str(integer(z_index, 0, 100000)))
        if action == "replace_image":
            pictures = node.findall(q("draw:image"))
            require(len(pictures) == 1 and not len(pictures[0]))
            pictures[0].attrib.update(attributes({"xlink:href": self.image_data(data), "xlink:type": "simple",
                                                  "xlink:show": "embed", "xlink:actuate": "onLoad"}))

    def insert_reference(self, block, kind, text="", name=None, href=None, author=None):
        paragraph = self.anchored(block)
        kind = choice(kind, ("bookmark", "link", "footnote", "endnote", "comment", "page_number",
                             "page_count", "date", "title", "subject"))
        text = checked_text(text, 2000)
        if kind == "bookmark":
            require(isinstance(name, str) and re.fullmatch(r"[\w.-]{1,100}", name) and name not in self.used_names)
            self.used_names.add(name)
            element("text:bookmark", paragraph, text_name=name)
        elif kind == "link":
            href = checked_text(href, 2000, False)
            parsed = urlsplit(href)
            require(href.startswith("#") and len(href) > 1 or parsed.scheme in ("https", "http") and parsed.hostname)
            require(text)
            link = element("text:a", paragraph, xlink_type="simple", xlink_href=href)
            write_inline(link, text)
        elif kind in ("footnote", "endnote"):
            require(text and not any(node.tag == q("text:note") for node in paragraph.iterancestors()))
            note = element("text:note", paragraph, text_id=self.name())
            note.set(q("text:note-class"), kind)
            element("text:note-citation", note).text = "1"
            write_inline(element("text:p", element("text:note-body", note)), text)
        elif kind == "comment":
            require(text)
            note = element("office:annotation", paragraph, office_name=self.name())
            if author is not None:
                element("dc:creator", note).text = checked_text(author, 100, False)
            write_inline(element("text:p", note), text)
        else:
            field = element("text:" + kind.replace("_", "-"), paragraph)
            field.text = text or ("1" if kind in ("page_number", "page_count") else None)

    def named_style(self, name=None, text=None, paragraph=None, default=False):
        require(self.styles is not None and type(default) is bool and
                (text is None or isinstance(text, dict)) and (paragraph is None or isinstance(paragraph, dict)) and
                (text or paragraph))
        styles = self.styles.find(q("office:styles"))
        require(styles is not None)
        if default:
            require(name is None)
            node = next((item for item in styles.findall(q("style:default-style"))
                         if item.get(q("style:family")) == "paragraph"), None)
            if node is None:
                node = element("style:default-style", style_family="paragraph")
                styles.insert(0, node)
        else:
            require(isinstance(name, str) and re.fullmatch(r"[\w.-]{1,100}", name))
            node = next((item for item in styles.findall(q("style:style"))
                         if item.get(q("style:family")) == "paragraph" and item.get(q("style:name")) == name), None)
            if node is None:
                require(name not in self.used_names)
                self.used_names.add(name)
                node = element("style:style", styles, style_name=name, style_family="paragraph")
        styles = (("paragraph-properties", paragraph_properties(paragraph or {})),
                  ("text-properties", character_properties(text or {})))
        for key, values in styles:
            if values:
                properties = node.find(q("style:" + key))
                if properties is None:
                    properties = element("style:" + key)
                    next_properties = node.find(q("style:text-properties"))
                    node.insert(node.index(next_properties) if next_properties is not None else len(node), properties)
                properties.attrib.update(attributes(values))
        self.mark(STYLES)

    def header_footer(self, kind, text="", page_number=False):
        require(self.styles is not None and type(page_number) is bool)
        kind = choice(kind, ("header", "footer"))
        masters = self.styles.findall("./office:master-styles/style:master-page", NS)
        require(len(masters) == 1, "단일 마스터 페이지가 있는 ODT를 선택하세요.")
        master = masters[0]
        require(master.find(q("style:" + kind)) is None, "기존 머리글·바닥글은 문단을 선택하여 편집하세요.")
        region = element("style:" + kind, master)
        if kind == "header":
            following = next((child for child in master if child.tag.startswith(Q["style"] + "footer")), None)
            if following is not None:
                following.addprevious(region)
        paragraph = element("text:p", region)
        write_inline(paragraph, checked_text(text, 2000))
        if page_number:
            element("text:page-number", paragraph, text_select_page="current").text = "1"
        self.mark(STYLES)

    def page_layout(self, width=None, height=None, orientation=None, margin=None, background=None,
                    border=None):
        require(self.styles is not None)
        masters = self.styles.findall("./office:master-styles/style:master-page", NS)
        require(len(masters) == 1, "단일 마스터 페이지가 있는 ODT를 선택하세요.")
        name = masters[0].get(q("style:page-layout-name"))
        pages = self.styles.findall("./office:automatic-styles/style:page-layout", NS)
        page = next((page for page in pages if name and page.get(q("style:name")) == name), None)
        require(page is not None)
        props = page.find(q("style:page-layout-properties"))
        if props is None:
            props = element("style:page-layout-properties", page)
        if width is not None or height is not None:
            props.attrib.update(attributes({"fo:page-width": length(width, positive=True),
                                            "fo:page-height": length(height, positive=True)}))
        if orientation is not None:
            require(width is not None and height is not None)
            props.set(q("style:print-orientation"), choice(orientation, ("portrait", "landscape")))
        if margin is not None:
            props.attrib.pop(q("fo:margin"), None)
            for side in ("left", "right", "top", "bottom"):
                props.set(q(f"fo:margin-{side}"), length(margin))
        if background is not None:
            props.set(q("fo:background-color"), color(background))
        if border is not None:
            props.set(q("fo:border"), f"0.5pt solid {color(border)}")
        self.mark(STYLES)

    def insert_paragraph(self, block, text="", before=False, heading=0, page_break=False):
        anchor = self.anchored(block, body=True)
        require(type(before) is bool and type(page_break) is bool)
        node = element("text:p")
        if before:
            anchor.addprevious(node)
        else:
            self.insert_after(anchor, node)
        write_inline(node, checked_text(text))
        self.format_paragraph(Block(node, [], block.section, CONTENT),
                              {"heading": heading} | ({"page_break": True} if page_break else {}))

    def delete_paragraph(self, block):
        paragraph = self.anchored(block, body=True)
        require(all(node.tag == q("text:span") or node.tag in WHITE
                    for node in paragraph.iterdescendants()),
                "참조·개체가 없는 본문 문단을 선택하세요.")
        self.body.remove(paragraph)
        if not any(node.tag in PARAGRAPHS for node in self.body):
            element("text:p", self.body)

    def move_paragraph(self, block, direction):
        paragraph = self.anchored(block, body=True)
        direction = choice(direction, ("up", "down"))
        neighbor = paragraph.getprevious() if direction == "up" else paragraph.getnext()
        require(neighbor is not None and neighbor.tag in PARAGRAPHS and self.writable(neighbor))
        boundary = {q(name) for name in ("text:bookmark-start", "text:bookmark-end",
                                         "text:reference-mark-start", "text:reference-mark-end",
                                         "office:annotation", "office:annotation-end")}
        require(not any(child.tag in boundary or not self.writable(child)
                        for node in (paragraph, neighbor) for child in node.iterdescendants()),
                "범위 책갈피·참조·메모 또는 보호 콘텐츠가 있는 문단은 이동할 수 없습니다.")
        (neighbor.addprevious if direction == "up" else neighbor.addnext)(paragraph)

    def edit_comment(self, node, action):
        require(node.tag == q("office:annotation") and node.getparent() is not None
                and self.writable(node) and not any(not self.writable(child) for child in node.iterdescendants()))
        require(action == "delete")
        comment_name = node.get(q("office:name"))
        end = [marker for marker in self.body.iter(q("office:annotation-end")) if
               comment_name and marker.get(q("office:name")) == comment_name]
        require(len(end) <= 1 and all(self.writable(marker) for marker in end))
        for target in [node, *end]:
            parent, index, tail = target.getparent(), target.getparent().index(target), target.tail
            owner, field = (parent[index - 1], "tail") if index else (parent, "text")
            if tail:
                setattr(owner, field, (getattr(owner, field) or "") + tail)
            parent.remove(target)
        self.mark()

    def commands(self, commands, blocks):
        require(isinstance(commands, list) and 1 <= len(commands) <= 100)
        objects = self.objects()
        anchor_operations = {
            "insert_paragraph": self.insert_paragraph, "move_paragraph": self.move_paragraph,
            "delete_paragraph": self.delete_paragraph, "text_to_table": self.text_to_table,
            "list_paragraph": self.list_paragraph, "insert_table": self.insert_table,
            "insert_shape": self.insert_shape, "insert_image": self.insert_image,
            "insert_reference": self.insert_reference,
        }
        object_operations = {"edit_table": self.edit_table, "table_to_text": self.table_to_text,
                             "edit_drawing": self.edit_drawing, "edit_comment": self.edit_comment}
        document_operations = {"page_layout": self.page_layout, "named_style": self.named_style,
                               "header_footer": self.header_footer}
        for command in commands:
            require(isinstance(command, dict))
            fields = dict(command)
            action = fields.pop("operation", None)
            choice(action, (*anchor_operations, *object_operations, *document_operations, "make_list"))
            try:
                if action in anchor_operations:
                    index = integer(fields.pop("block", None), 1, len(blocks))
                    anchor = blocks[index - 1]
                    require(is_descendant(anchor.paragraph, self.content) or
                            self.styles is not None and is_descendant(anchor.paragraph, self.styles))
                    anchor_operations[action](anchor, **fields)
                elif action in object_operations:
                    index = integer(fields.pop("object", None), 1, len(objects))
                    target = objects[index - 1]
                    require(is_descendant(target, self.body))
                    object_operations[action](target, **fields)
                elif action == "make_list":
                    indices = fields.pop("blocks", None)
                    require(isinstance(indices, list) and 1 <= len(indices) <= 100)
                    targets = [blocks[integer(index, 1, len(blocks)) - 1] for index in indices]
                    self.make_list(targets, **fields)
                else:
                    require(fields)
                    document_operations[action](**fields)
            except TypeError as error:
                raise ValueError("ODT 명령 인수를 확인하세요.") from error

    def describe(self):
        blocks = []
        chars = 0
        for index, block in enumerate(self.blocks(), 1):
            value = block.text
            chars += len(value)
            require(chars <= 5_000_000 and index <= 50000, "편집할 ODT 텍스트가 너무 큽니다.")
            blocks.append({"id": index, "section": block.section, "text": value, "format": "odt",
                           "top_level": block.paragraph.getparent() is self.body})
        objects = [{"id": index, "kind": etree.QName(node).localname,
                    "name": node.get(q("table:name")) or node.get(q("draw:name")) or
                            node.get(q("office:name")) or ""}
                   for index, node in enumerate(self.objects(), 1)]
        styles = [] if self.styles is None else [
            {"id": node.get(q("style:name")),
             "name": node.get(q("style:display-name")) or node.get(q("style:name"))}
            for node in self.styles.findall("./office:styles/style:style", NS)
            if node.get(q("style:family")) == "paragraph"]
        return {"blocks": blocks, "objects": objects, "paragraph_styles": styles}


def is_descendant(node, root):
    return any(item is root for item in node.iterancestors())


def inspect_odt(data, open_package, parse_part):
    with open_package(data) as package:
        return Writer(package, parse_part).describe()


def edit_odt(data, fields, open_package, parse_part, rewrite_package, max_file):
    operation = fields.get("operation")
    with open_package(data) as package:
        writer = Writer(package, parse_part)
        writer.ensure_editable()
        if operation == NATIVE_TEXT_EDIT:
            mime = package.infolist()[0]
            require(mime.filename == "mimetype" and mime.compress_type == ZIP_STORED and not mime.extra,
                    "원래 ODT 패키지의 mimetype 항목을 확인하세요.")
            bodies = writer.content.findall(q("office:body"))
            require(len(bodies) == 1 and [node for node in bodies[0] if isinstance(node.tag, str)] == [writer.body],
                    "ODT 본문 편집에는 하나의 텍스트 본문이 필요합니다.")
        blocks = list(writer.blocks())
        if operation == NATIVE_TEXT_EDIT:
            writer.replace_native_text(blocks, fields)
        elif operation == "edit_blocks":
            writer.edit_blocks(fields.get("changes"), blocks)
        elif operation == "edit_odt":
            if "changes" in fields:
                writer.edit_blocks(fields["changes"], blocks)
            if "commands" in fields:
                writer.commands(fields["commands"], blocks)
        elif operation in (None, "replace_text"):
            writer.replace(blocks, fields.get("find", ""), fields.get("replacement", ""), fields.get("occurrence"))
        else:
            require(False, "지원하는 ODT 편집 명령을 선택하세요.")
        require(writer.parts, "편집할 ODT 대상 또는 변경 내용을 확인하세요.")
        require(sum(entry.file_size for entry in package.infolist()) +
                sum(len(payload) for payload in writer.additions.values()) <= 100 * 1024 * 1024)
        parts = {name: etree.tostring(root.getroottree(), encoding="UTF-8", xml_declaration=True)
                 for name, root in writer.parts.items()}
        require(all(len(part) <= 16 * 1024 * 1024 for part in parts.values()),
                "편집된 ODT 문서 구성 요소가 너무 큽니다.")
        result = rewrite_package(package, parts, additions=writer.additions)
        require(len(result) <= max_file, "문서가 최대 파일 크기를 초과했습니다.")
        return result


def blank_odt():
    version = "1.3"
    content = etree.Element(q("office:document-content"), nsmap=NS)
    content.set(q("office:version"), version)
    body = element("office:text", element("office:body", content))
    element("text:p", body)
    styles = etree.Element(q("office:document-styles"), nsmap=NS)
    styles.set(q("office:version"), version)
    element("office:styles", styles)
    page = element("style:page-layout", element("office:automatic-styles", styles), style_name="Page")
    element("style:page-layout-properties", page, fo_page_width="21cm", fo_page_height="29.7cm",
            style_print_orientation="portrait", fo_margin="2cm")
    master = element("style:master-page", element("office:master-styles", styles), style_name="Standard")
    master.set(q("style:page-layout-name"), "Page")
    manifest = etree.Element(q("manifest:manifest"), nsmap={"manifest": NS["manifest"]})
    manifest.set(q("manifest:version"), version)
    for name, media in (("/", ODF_MIMETYPES["odt"].decode()), (CONTENT, "text/xml"), (STYLES, "text/xml")):
        entry = element("manifest:file-entry", manifest, manifest_full_path=name, manifest_media_type=media)
        if name == "/":
            entry.set(q("manifest:version"), version)
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as package:
        package.writestr("mimetype", ODF_MIMETYPES["odt"], ZIP_STORED)
        for name, root in ((CONTENT, content), (STYLES, styles), (MANIFEST, manifest)):
            package.writestr(name, etree.tostring(root, encoding="UTF-8", xml_declaration=True))
    return output.getvalue()
