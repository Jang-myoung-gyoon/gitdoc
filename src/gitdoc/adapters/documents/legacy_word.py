"""Structured Word 97–2003 edits over the desktop editor's OOXML working copy."""

import io
import posixpath
import re
from copy import deepcopy
from datetime import date
from struct import pack
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

import olefile
from lxml import etree

from gitdoc.adapters.documents.conversion import convert_for_edit

OPERATION = "edit_legacy_word"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{WORD_NS}}}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
REL_TYPE = R[1:-1] + "/"
DOCUMENT = "word/document.xml"
RELS = "word/_rels/document.xml.rels"
TYPES = "[Content_Types].xml"
SETTINGS = "word/settings.xml"
CUSTOM_PROPERTIES = "docProps/custom.xml"
DOCUMENT_SUMMARY = "\x05DocumentSummaryInformation"
# sprmSClm, sprmSDyaLinePitch and sprmSDxtCharSpace hold the section's document grid.
GRID_SPRMS = {0x5032, 0x9031, 0x7030}
SPRM_SIZES = (1, 1, 2, 4, 2, 2, None, 3)  # Operand bytes by spra; None is length-prefixed.
FLOW = ("keepNext", "keepLines", "pageBreakBefore", "widowControl", "suppressAutoHyphens")
CORE_TITLE = "{http://purl.org/dc/elements/1.1/}title"
CORE_CREATED = "{http://purl.org/dc/terms/}created"
BREAKS = ("continuous", "nextPage", "evenPage", "oddPage")
MARGINS = ("top", "right", "bottom", "left", "header", "footer", "gutter")
SECTION_ORDER = ("footnotePr", "endnotePr", "type", "pgSz", "pgMar", "paperSrc", "pgBorders",
                 "lnNumType", "pgNumType", "cols", "formProt", "vAlign", "noEndnote", "titlePg",
                 "textDirection", "bidi", "rtlGutter", "docGrid", "printerSettings", "sectPrChange")
PARAGRAPH_ORDER = ("pStyle", *FLOW[:4], "framePr", "numPr", "suppressLineNumbers", "pBdr",
                   "shd", "tabs", FLOW[-1], "kinsoku", "wordWrap", "overflowPunct", "topLinePunct",
                   "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing",
                   "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc", "textDirection",
                   "textAlignment", "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr",
                   "sectPr", "pPrChange")
BOOKMARK = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}\Z")
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,30}\Z")


def validate_doc(data, *, exported=False):
    with olefile.OleFileIO(io.BytesIO(data)) as container:
        fib = container.openstream("WordDocument").read(12)
        if (len(fib) != 12 or fib[:2] != b"\xec\xa5" or
                int.from_bytes(fib[10:12], "little") & 0x8100 or
                container.exists("EncryptionInfo") or
                any(part.lower() in {"vba", "macros", "_vba_project", "_vba_project_cur", "digitalsignature",
                                     "\x05digitalsignature"}
                    for path in container.listdir(storages=True) for part in path)):
            raise ValueError("암호, 매크로 또는 서명으로 보호된 DOC는 편집할 수 없습니다.")
        if int.from_bytes(fib[10:12], "little") & 0x0C00:
            raise ValueError("쓰기 제한 또는 읽기 전용 권장이 설정된 DOC는 편집할 수 없습니다.")
        if exported:
            version = int.from_bytes(fib[2:4], "little")
            table = "1Table" if int.from_bytes(fib[10:12], "little") & 0x0200 else "0Table"
            if version not in (0x00C1, 0x00D9, 0x0101, 0x010C) or not container.exists(table):
                raise ValueError("내보낸 문서가 Word 97–2003 바이너리 형식이 아닙니다.")


def element(parent, name, **attrs):
    return etree.SubElement(parent, W + name, {W + key: str(value) for key, value in attrs.items()})


def property_node(parent, name, order=()):
    node = parent.find(W + name)
    if node is None:
        node = etree.Element(W + name)
        if order:
            later = {W + item for item in order[order.index(name) + 1:]}
            for index, child in enumerate(parent):
                if child.tag in later:
                    parent.insert(index, node)
                    return node
        parent.append(node)
    return node


def set_property(parent, name, attrs, order=()):
    node = property_node(parent, name, order)
    for key, value in attrs.items():
        node.set(W + key, str(value))
    return node


def enabled(node, default=False):
    return default if node is None else node.get(W + "val") not in ("false", "0", "off")


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{minimum}~{maximum} 범위의 정수를 입력하세요.")
    return value


def choice(value, allowed):
    if value not in allowed:
        raise ValueError("지원하는 Word 구조 옵션을 선택하세요.")
    return value


def flag(value):
    if type(value) is not bool:
        raise ValueError("켜기 또는 끄기를 선택하세요.")
    return int(value)


def clean_text(value, limit=4096):
    from editing import valid_text

    if not isinstance(value, str) or not value.strip():
        raise ValueError("표시할 문구를 입력하세요.")
    return valid_text(value, limit)


def named(value, pattern=BOOKMARK):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("영문자로 시작하는 식별자를 입력하세요.")
    return value


def add_text(parent, text):
    node = element(element(parent, "r"), "t")
    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    node.text = text


def text_content(node):
    return "".join(child.text or "" for child in node.iter(W + "t"))


def add_field(parent, instruction, result=None):
    element(element(parent, "r"), "fldChar", fldCharType="begin")
    code = element(element(parent, "r"), "instrText")
    code.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    code.text = f" {instruction} "
    if result is not None:
        element(element(parent, "r"), "fldChar", fldCharType="separate")
        add_text(parent, result)
    element(element(parent, "r"), "fldChar", fldCharType="end")


class WordStructure:
    def __init__(self, package):
        from editing import office_parts, parse_part

        self.package = package
        office_parts(package, "docx")
        self.parts = {name: parse_part(package, name) for name in (DOCUMENT, TYPES)}
        self.body = self.parts[DOCUMENT].find(W + "body")
        if self.body is None or self.body.find(W + "sectPr") is None:
            raise ValueError("DOC의 본문 또는 마지막 구역을 찾을 수 없습니다.")
        self.rels = self.part(RELS, REL + "Relationships")
        self.changed_notes = set()

    def part(self, path, root=None):
        from editing import parse_part

        if path not in self.parts:
            if path in self.package.namelist():
                self.parts[path] = parse_part(self.package, path)
            elif root is not None:
                self.parts[path] = etree.Element(root)
            else:
                raise ValueError("DOC의 연결된 구성 요소를 찾을 수 없습니다.")
        return self.parts[path]

    def relationship(self, kind, target, external=False):
        ids = {node.get("Id") for node in self.rels}
        rid = next(f"rId{index}" for index in range(1, len(ids) + 2) if f"rId{index}" not in ids)
        node = etree.SubElement(self.rels, REL + "Relationship", Id=rid, Type=REL_TYPE + kind, Target=target)
        if external:
            node.set("TargetMode", "External")
        return rid

    def add_part(self, kind, filename, root):
        path = "word/" + filename
        self.parts[path] = root
        etree.SubElement(self.parts[TYPES], CT + "Override", PartName="/" + path,
                         ContentType=f"application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml")
        return self.relationship(kind, filename)

    def paragraphs(self):
        return self.body.findall(W + "p")

    def sections(self):
        return self.body.findall(f"{W}p/{W}pPr/{W}sectPr") + [self.body.find(W + "sectPr")]

    def paragraph(self, index):
        items = self.paragraphs()
        return items[integer(index, 1, len(items)) - 1]

    def section(self, index):
        items = self.sections()
        return items[integer(index, 1, len(items)) - 1]

    def bookmarks(self):
        return {node.get(W + "name"): node for node in self.body.iter(W + "bookmarkStart")}

    def report(self):
        return {
            "paragraphs": [
                {"paragraph": index, "text": text_content(node),
                 "links": [{"text": label, "target": target}
                           for link, target, label in self.paragraph_links(node) if link.getparent() is node],
                 "fields": [{"instruction": code, "result": result} for code, result in story_text(node)[1]],
                 "notes": [{"kind": kind, "text": text} for kind, text in self.note_state(node)]}
                for index, node in enumerate(self.paragraphs(), 1)
            ],
            "sections": len(self.sections()),
            "bookmarks": list(self.bookmarks()),
        }

    def write(self):
        output = io.BytesIO()
        with ZipFile(output, "w", ZIP_DEFLATED) as updated:
            for entry in self.package.infolist():
                if entry.filename not in self.parts:
                    updated.writestr(entry, self.package.read(entry))
            for path, root in self.parts.items():
                updated.writestr(path, etree.tostring(root, encoding="UTF-8", xml_declaration=True))
        return output.getvalue()

    def paragraph_flow(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        props = paragraph.find(W + "pPr")
        if props is None:
            props = etree.Element(W + "pPr")
            paragraph.insert(0, props)
        for name, value in edit["properties"].items():
            choice(name, ("pageBreakBefore", "suppressAutoHyphens"))
            set_property(props, name, {"val": flag(value)}, PARAGRAPH_ORDER)

    def page_break(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        kind = choice(edit["kind"], ("page", "column", "blank", "cover"))
        if kind == "cover":
            if paragraph.getprevious() is not None:
                raise ValueError("표지는 본문 첫 문단 앞에 삽입하세요.")
            cover = etree.Element(W + "p")
            paragraph.addprevious(cover)
            add_text(cover, clean_text(edit["text"]))
            self.paragraph_flow({"paragraph": 2, "properties": {"pageBreakBefore": True}})
            return
        # PageBreakBefore is emitted as an editable paragraph property by the DOC filter.
        if kind == "page":
            self.paragraph_flow({"paragraph": edit["paragraph"], "properties": {"pageBreakBefore": True}})
            return
        inserted = etree.Element(W + "p")
        paragraph.addprevious(inserted)
        if kind == "blank":
            self.paragraph_flow({"paragraph": edit["paragraph"], "properties": {"pageBreakBefore": True}})
            self.paragraph_flow({"paragraph": edit["paragraph"] + 1, "properties": {"pageBreakBefore": True}})
        else:
            element(element(inserted, "r"), "br", type="column")

    def section_break(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        kind = choice(edit["kind"], BREAKS)
        if paragraph is self.paragraphs()[0] and paragraph is self.body[0]:
            raise ValueError("비어 있는 첫 구역을 만들 수 없습니다.")
        following = next((node.find(f"{W}pPr/{W}sectPr") for node in (paragraph, *paragraph.itersiblings())
                          if node.find(f"{W}pPr/{W}sectPr") is not None), self.sections()[-1])
        split = paragraph.getprevious()
        if split is None or split.tag != W + "p" or split.find(f"{W}pPr/{W}sectPr") is not None:
            split = etree.Element(W + "p")
            paragraph.addprevious(split)
        props = split.find(W + "pPr")
        if props is None:
            props = etree.Element(W + "pPr")
            split.insert(0, props)
        trailing_change = props.find(W + "pPrChange")
        props.insert(props.index(trailing_change) if trailing_change is not None else len(props), deepcopy(following))
        set_property(following, "type", {"val": kind}, SECTION_ORDER)

    def page_setup(self, edit):
        section = self.section(edit["section"])
        properties = edit["properties"]
        for name, value in properties.items():
            choice(name, ("size", "margins", "columns", "line_numbers", "page_start", "first_page",
                          "type", "border"))
            if name == "size":
                width = integer(value["width"], 1440, 31680)
                height = integer(value["height"], 1440, 31680)
                orient = choice(value.get("orientation", "portrait"), ("portrait", "landscape"))
                if (orient == "landscape" and width < height) or (orient == "portrait" and width > height):
                    raise ValueError("용지 너비와 높이를 방향에 맞게 입력하세요.")
                set_property(section, "pgSz", {"w": width, "h": height, "orient": orient}, SECTION_ORDER)
            elif name == "margins":
                for key in value:
                    choice(key, MARGINS)
                set_property(section, "pgMar", {key: integer(amount, 0, 31680)
                                                for key, amount in value.items()}, SECTION_ORDER)
            elif name == "columns":
                set_property(section, "cols", {"num": integer(value, 1, 12), "equalWidth": 1}, SECTION_ORDER)
            elif name == "line_numbers":
                self.line_numbers(section, value)
            elif name == "page_start":
                set_property(section, "pgNumType", {"start": integer(value, 1, 32767)}, SECTION_ORDER)
            elif name == "first_page":
                set_property(section, "titlePg", {"val": flag(value)}, SECTION_ORDER)
            elif name == "type":
                set_property(section, "type", {"val": choice(value, BREAKS)}, SECTION_ORDER)
            else:
                self.page_border(section, value)
        size, margins = section.find(W + "pgSz"), section.find(W + "pgMar")
        if size is not None and margins is not None:
            def amount(key):
                return int(margins.get(W + key, "0"))
            if (amount("left") + amount("right") + amount("gutter") >= int(size.get(W + "w")) or
                    amount("top") + amount("bottom") >= int(size.get(W + "h"))):
                raise ValueError("여백이 본문 공간보다 큽니다.")

    def line_numbers(self, section, value):
        prior = section.find(W + "lnNumType")
        if value is None:
            if prior is not None:
                section.remove(prior)
            return
        attrs = {"countBy": integer(value["count_by"], 1, 100),
                 "restart": choice(value["restart"], ("newPage", "newSection", "continuous"))}
        set_property(section, "lnNumType", attrs, SECTION_ORDER)

    def page_border(self, section, value):
        prior = section.find(W + "pgBorders")
        if prior is not None:
            section.remove(prior)
        if value is not None:
            border = set_property(section, "pgBorders", {"offsetFrom": "text"}, SECTION_ORDER)
            size = integer(value["size"], 2, 24)
            for side in ("top", "left", "bottom", "right"):
                element(border, side, val="single", sz=size, space=0, color="000000")

    def hyphenation(self, edit):
        set_property(self.part(SETTINGS, W + "settings"), "autoHyphenation",
                     {"val": flag(edit["enabled"])})

    def running_text(self, edit):
        sections = self.sections()
        index = integer(edit["section"], 1, len(sections)) - 1
        section = sections[index]
        kind = choice(edit["kind"], ("header", "footer"))
        variant = choice(edit.get("variant", "default"), ("default", "first", "even"))
        if variant == "even":
            settings = self.part(SETTINGS, W + "settings")
            if len(sections) > 1 and not enabled(settings.find(W + "evenAndOddHeaders")):
                raise ValueError("여러 구역에서 짝수 쪽 머리글·바닥글을 편집하려면 문서의 홀짝 설정이 활성화되어 있어야 합니다.")
        ref_tag = W + kind + "Reference"
        variant_tag = W + "type"

        def reference(properties):
            return next((node for node in properties.findall(ref_tag) if node.get(variant_tag) == variant), None)

        def add_story(properties, story):
            path = next(f"{kind}{i}.xml" for i in range(1, 1001)
                        if f"word/{kind}{i}.xml" not in self.package.namelist()
                        and f"word/{kind}{i}.xml" not in self.parts)
            rid = self.add_part(kind, path, story)
            properties.insert(0, etree.Element(ref_tag, {variant_tag: variant, R + "id": rid}))

        root = etree.Element(W + ("hdr" if kind == "header" else "ftr"))
        paragraph = element(root, "p")
        if "text" in edit:
            add_text(paragraph, clean_text(edit["text"]))
        if flag(edit.get("page_number", False)):
            add_field(paragraph, "PAGE", "1")
        if not len(paragraph):
            raise ValueError("머리글 또는 바닥글에 텍스트나 페이지 번호를 넣으세요.")
        # Detach the following section from the edited story if it used to inherit it.
        if index + 1 < len(sections) and reference(sections[index + 1]) is None:
            following = sections[index + 1]
            prior = next((node for properties in reversed(sections[:index + 1])
                          if (node := reference(properties)) is not None), None)
            if prior is not None:
                following.insert(0, deepcopy(prior))
            else:
                empty = etree.Element(root.tag)
                element(empty, "p")
                add_story(following, empty)
        current = reference(section)
        if current is not None:
            section.remove(current)
        add_story(section, root)
        margins = section.find(W + "pgMar")
        if margins is not None and margins.get(W + kind, "0") == "0":
            margin = "top" if kind == "header" else "bottom"
            margins.set(W + kind, str(max(0, int(margins.get(W + margin, "1440")) // 2)))
        if variant == "first":
            set_property(section, "titlePg", {"val": 1}, SECTION_ORDER)
        if variant == "even":
            set_property(settings, "evenAndOddHeaders", {"val": 1})

    def bookmark(self, edit):
        name = named(edit["name"])
        if any(other.casefold() == name.casefold() for other in self.bookmarks()):
            raise ValueError("같은 이름의 책갈피가 이미 있습니다.")
        paragraph = self.paragraph(edit["paragraph"])
        ids = {node.get(W + "id") for node in self.bookmarks().values()}
        ident = next(str(i) for i in range(len(ids) + 1) if str(i) not in ids)
        start = etree.Element(W + "bookmarkStart", {W + "id": ident, W + "name": name})
        paragraph.insert(int(paragraph.find(W + "pPr") is not None), start)
        element(paragraph, "bookmarkEnd", id=ident)

    def hyperlink(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        action = choice(edit.get("action", "insert"), ("insert", "rename", "remove"))
        if action != "insert":
            links = [link for link, _, _ in self.paragraph_links(paragraph) if link.getparent() is paragraph]
            link = links[integer(edit["link"], 1, len(links)) - 1]
            if action == "remove":
                for child in list(link):
                    paragraph.insert(paragraph.index(link), child)
                paragraph.remove(link)
                return
            runs = list(link)
            if not runs or any(run.tag != W + "r" or any(child.tag not in {W + "t", W + "rPr"} for child in run)
                               for run in runs):
                raise ValueError("텍스트만 포함된 링크에서 표시 문구를 바꿀 수 있습니다.")
            label = clean_text(edit["text"])
            style = runs[0].find(W + "rPr")
            for run in runs:
                link.remove(run)
            add_text(link, label)
            if style is not None:
                link[0].insert(0, deepcopy(style))
            return
        label = clean_text(edit["text"])
        target = clean_text(edit["target"], 2048)
        if target.startswith("#"):
            if target[1:] not in self.bookmarks():
                raise ValueError("문서에 있는 책갈피를 링크 대상으로 선택하세요.")
            link = element(paragraph, "hyperlink", anchor=target[1:])
        else:
            url = urlsplit(target)
            if url.scheme not in ("https", "http", "mailto") or (
                    url.scheme == "mailto" and not url.path or
                    url.scheme != "mailto" and not url.hostname):
                raise ValueError("웹 주소, 이메일 또는 책갈피를 입력하세요.")
            link = element(paragraph, "hyperlink")
            link.set(R + "id", self.relationship("hyperlink", target, external=True))
        add_text(link, label)

    def note_part(self, kind):
        self.changed_notes.add(kind)
        path = f"word/{kind}s.xml"
        if path not in self.package.namelist() and path not in self.parts:
            root = etree.Element(W + kind + "s")
            self.add_part(kind + "s", kind + "s.xml", root)
            for ident, purpose in ((-1, "separator"), (0, "continuationSeparator")):
                note = element(root, kind, id=ident, type=purpose)
                element(element(element(note, "p"), "r"), purpose)
        return self.part(path)

    def note(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        kind = choice(edit["kind"], ("footnote", "endnote"))
        text = clean_text(edit["text"])
        root = self.note_part(kind)
        ident = next_note_id(root, kind)
        element(element(paragraph, "r"), kind + "Reference", id=ident)
        note = element(root, kind, id=ident)
        paragraph = element(note, "p")
        element(element(paragraph, "r"), kind + "Ref")
        add_text(paragraph, " " + text)

    def note_reference(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        kind = choice(edit["kind"], ("footnote", "endnote"))
        refs = list(paragraph.iter(W + kind + "Reference"))
        return kind, refs[integer(edit["note"], 1, len(refs)) - 1]

    def move_note(self, edit):
        kind, reference = self.note_reference(edit)
        paragraph = self.paragraph(edit["to_paragraph"])
        run = reference.getparent()
        if run.tag != W + "r" or run.getparent().tag != W + "p" or any(
                child is not reference and child.tag != W + "rPr" for child in run):
            raise ValueError("별도 런에 있는 본문 주석 참조를 선택하세요.")
        paragraph.append(run)
        self.changed_notes.add(kind)

    def convert_note(self, edit):
        source, reference = self.note_reference(edit)
        destination = "endnote" if source == "footnote" else "footnote"
        part = self.note_part(source)
        note = next(node for node in part if node.get(W + "id") == reference.get(W + "id"))
        marker = next(note.iter(W + source + "Ref"), None)
        # Moving link, drawing or custom-mark data would also require moving its relationships.
        allowed = {W + name for name in ("p", "pPr", "r", "rPr", "t", source + "Ref")}
        for node in note.iterdescendants():
            in_format = next(node.iterancestors(W + "pPr", W + "rPr"), None) is not None
            if (node.tag not in allowed and not in_format or
                    any(key.startswith(R) for key in node.attrib)):
                raise ValueError("자동 번호와 일반 문구가 있는 주석만 변환할 수 있습니다.")
        if marker is None or reference.get(W + "customMarkFollows"):
            raise ValueError("자동 번호와 일반 문구가 있는 주석만 변환할 수 있습니다.")
        part = self.note_part(destination)
        ident = str(next_note_id(part, destination))
        note.tag = W + destination
        note.set(W + "id", ident)
        marker.tag = W + destination + "Ref"
        for style in note.iter(W + "pStyle"):
            if style.get(W + "val") == source.title() + "Text":
                style.set(W + "val", destination.title() + "Text")
        part.append(note)
        reference.tag = W + destination + "Reference"
        reference.set(W + "id", ident)

    def order_notes(self, kind):
        # The import filter associates DOC notes in reference order. Keep the
        # serialized definitions and IDs in that same order after moving notes.
        part = self.part(f"word/{kind}s.xml")
        definitions = {node.get(W + "id"): node for node in part.findall(W + kind)
                       if node.get(W + "type", "normal") == "normal"}
        markers = list(self.body.iter(W + kind + "Reference"))
        ids = [node.get(W + "id") for node in markers]
        referenced = set(ids)
        if len(referenced) != len(ids) or not referenced.issubset(definitions):
            raise ValueError("DOC 주석 참조와 본문을 일대일로 연결할 수 없습니다.")
        ordered = [definitions[ident] for ident in ids]
        ordered += [node for ident, node in definitions.items() if ident not in referenced]
        reserved = [int(node.get(W + "id")) for node in part if node.get(W + "id") not in definitions]
        start = max([0, *reserved]) + 1
        for number, note in enumerate(ordered, start):
            note.set(W + "id", str(number))
            part.append(note)
        for number, marker in enumerate(markers, start):
            marker.set(W + "id", str(number))

    def field(self, edit):
        paragraph = self.paragraph(edit["paragraph"])
        kind = choice(edit["kind"], ("title", "created", "sequence", "reference", "toc", "index", "index_entry",
                                         "figures"))
        result = None
        if kind == "title":
            instruction = "TITLE"
        elif kind == "created":
            if not self.part("docProps/core.xml").findtext(CORE_CREATED):
                raise ValueError("원본에 생성 날짜가 있어야 CREATEDATE 필드를 추가할 수 있습니다.")
            instruction = 'CREATEDATE \\@ "yyyy-MM-dd"'
        elif kind == "sequence":
            name = named(edit["name"], IDENTIFIER)
            if "label" in edit:
                add_text(paragraph, clean_text(edit["label"]) + " ")
            instruction = f"SEQ {name} \\* ARABIC"
        elif kind == "reference":
            name = named(edit["name"])
            if name not in self.bookmarks():
                raise ValueError("상호 참조할 책갈피를 선택하세요.")
            instruction = f"REF {name} \\h"
        elif kind == "toc":
            levels = integer(edit.get("levels", 3), 1, 9)
            instruction = f'TOC \\o "1-{levels}" \\h'
        elif kind == "figures":
            instruction = f'TOC \\c "{named(edit["name"], IDENTIFIER)}"'
        elif kind == "index_entry":
            label = clean_text(edit["text"], 256)
            entries = label.split(":")
            if not 1 <= len(entries) <= 3 or any(not entry.strip() for entry in entries) or any(
                    char in label for char in ('"', "\\")):
                raise ValueError("색인 항목을 최대 세 수준의 문구로 입력하세요.")
            instruction = f'XE "{label}"'
        else:
            instruction = "INDEX"
        if kind not in ("index_entry", "index", "toc", "figures"):
            # The result is populated by Writer's field engine. It is never user-provided.
            result = ""
        add_field(paragraph, instruction, result)

    def set_title(self, edit):
        core = self.part("docProps/core.xml")
        title = core.find(CORE_TITLE)
        if title is None:
            title = etree.SubElement(core, CORE_TITLE)
        title.text = clean_text(edit["text"], 255)

    def static_date(self, edit):
        value = clean_text(edit["date"], 10)
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("날짜는 YYYY-MM-DD 형식으로 입력하세요.")
        add_text(self.paragraph(edit["paragraph"]), date.fromisoformat(value).isoformat())

    def update_fields(self, _edit):
        if next(self.field_results(), None) is None:
            raise ValueError("갱신할 TITLE, CREATEDATE, SEQ 또는 REF 필드가 없습니다.")

    def edit(self, edits):
        operations = {
            "paragraph_flow": self.paragraph_flow, "page_break": self.page_break,
            "section_break": self.section_break, "page_setup": self.page_setup,
            "hyphenation": self.hyphenation, "running_text": self.running_text,
            "bookmark": self.bookmark, "hyperlink": self.hyperlink, "note": self.note,
            "convert_note": self.convert_note, "move_note": self.move_note,
            "field": self.field, "static_date": self.static_date, "set_title": self.set_title,
            "update_fields": self.update_fields,
        }
        if not isinstance(edits, list) or not 1 <= len(edits) <= 100:
            raise ValueError("한 번에 1~100개 Word 구조 작업을 입력하세요.")
        try:
            for edit in edits:
                operations[edit["op"]](edit)
            for kind in sorted(self.changed_notes):
                self.order_notes(kind)
        except (KeyError, AttributeError, TypeError, StopIteration) as error:
            raise ValueError("지원하는 DOC 구조 작업과 입력 값을 확인하세요.") from error

    def field_results(self):
        bookmarks = {}
        for name, start in self.bookmarks().items():
            siblings = list(start.itersiblings())
            end = next((i for i, node in enumerate(siblings) if
                        node.tag == W + "bookmarkEnd" and node.get(W + "id") == start.get(W + "id")), None)
            if end is not None:
                bookmarks[name] = "".join(text_content(node) for node in siblings[:end])
        sequences = {}
        properties = self.part("docProps/core.xml")
        for paragraph in self.body.iter(W + "p"):
            for code, cached in story_text(paragraph)[1]:
                if code == "TITLE":
                    yield code, properties.findtext(CORE_TITLE, ""), cached
                elif code == 'CREATEDATE \\@ "yyyy-MM-dd"':
                    created = properties.findtext(CORE_CREATED, "")[:10]
                    if created:
                        yield code, created, cached
                elif match := re.fullmatch(r"SEQ (\w+) \\\* ARABIC", code):
                    name = match[1].casefold()
                    sequences[name] = sequences.get(name, 0) + 1
                    yield code, str(sequences[name]), cached
                elif match := re.fullmatch(r"REF (\w+) \\h", code):
                    # GitDoc's paragraph bookmarks wrap the whole paragraph.
                    name = match[1]
                    if name in bookmarks:
                        yield code, bookmarks[name], cached

    def linked_part(self, reference, kind):
        rid = reference.get(R + "id")
        for node in self.rels:
            if node.get("Id") == rid and node.get("Type") == REL_TYPE + kind and node.get("TargetMode") != "External":
                target = node.get("Target")
                path = target.lstrip("/") if target.startswith("/") else posixpath.normpath("word/" + target)
                if path.startswith("word/"):
                    return self.part(path)
        raise ValueError("DOC의 연결된 구성 요소를 찾을 수 없습니다.")

    def link_target(self, link):
        if link.get(W + "anchor"):
            return "#" + link.get(W + "anchor")
        for node in self.rels:
            if (node.get("Id") == link.get(R + "id") and node.get("Type") == REL_TYPE + "hyperlink"
                    and node.get("Target")):
                return node.get("Target")
        raise ValueError("DOC의 하이퍼링크 대상을 찾을 수 없습니다.")

    def paragraph_links(self, paragraph):
        for link in paragraph.iter(W + "hyperlink"):
            target = self.link_target(link)
            ordinary, fields = story_text(link)
            # Writer can wrap an adjacent link and REF in one hyperlink when
            # they share an anchor. The REF result still belongs to the field.
            if target.startswith("#") and fields and all(code == f"REF {target[1:]} \\h" for code, _ in fields):
                if ordinary:
                    yield link, target, ordinary
            else:
                yield link, target, text_content(link)

    def note_state(self, paragraph):
        kinds = {W + kind + "Reference": kind for kind in ("footnote", "endnote")}
        result = []
        for ref in paragraph.iter(*kinds):
            kind = kinds[ref.tag]
            part = self.part(f"word/{kind}s.xml")
            note = next((node for node in part if node.get(W + "id") == ref.get(W + "id")), None)
            if note is None or next(note.iter(W + kind + "Ref"), None) is None:
                raise ValueError("DOC의 자동 주석 번호를 확인할 수 없습니다.")
            result.append((kind, text_content(note).strip()))
        return tuple(result)

    def paragraph_state(self):
        result = []
        for paragraph in self.body.iter(W + "p"):
            ordinary, fields = story_text(paragraph)
            props = paragraph.find(W + "pPr")
            flow = tuple(name for name in FLOW if name != "pageBreakBefore" and enabled(
                props.find(W + name) if props is not None else None, default=name == "widowControl"))
            marks = tuple(node.get(W + "name") for node in paragraph.iter(W + "bookmarkStart"))
            links = tuple((target, label) for _, target, label in self.paragraph_links(paragraph))
            notes = self.note_state(paragraph)
            commands = tuple(code for code, _ in fields)
            if ordinary or marks or links or notes or commands:
                result.append((ordinary, flow, marks, links, notes, commands))
        return tuple(result)

    def break_state(self):
        breaks = []
        offset = 0
        for paragraph in self.paragraphs():
            props = paragraph.find(W + "pPr")
            if props is not None and enabled(props.find(W + "pageBreakBefore")):
                breaks.append((offset, "page"))
            in_field = 0
            for node in paragraph.iter():
                if node.tag == W + "fldChar":
                    event = node.get(W + "fldCharType")
                    in_field += int(event == "begin") - int(event == "end")
                elif not in_field and node.tag == W + "t":
                    offset += len(node.text or "")
                elif not in_field and node.tag == W + "br" and node.get(W + "type") in ("page", "column"):
                    breaks.append((offset, node.get(W + "type")))
        return tuple(breaks)

    def section_state(self):
        result = []
        stories = {}
        boundaries = {}
        offset = 0
        for paragraph in self.paragraphs():
            offset += len(story_text(paragraph)[0])
            properties = paragraph.find(f"{W}pPr/{W}sectPr")
            if properties is not None:
                boundaries[properties] = offset
        for section in self.sections():
            def attr(name, key, default=None):
                node = section.find(W + name)
                return default if node is None else node.get(W + key, default)

            for kind in ("header", "footer"):
                for node in section.findall(W + kind + "Reference"):
                    story = self.linked_part(node, kind)
                    stories[(kind, node.get(W + "type"))] = tuple(
                        (text, tuple(code for code, _ in fields))
                        for p in story.iter(W + "p") for text, fields in (story_text(p),) if text or fields)
            first = enabled(section.find(W + "titlePg"))
            even = enabled(self.part(SETTINGS, W + "settings").find(W + "evenAndOddHeaders"))
            running = tuple(
                stories.get((kind, variant), stories.get((kind, "default"), ()) if variant == "even" else ())
                for kind in ("header", "footer")
                for variant in ("default", "first", "even")
                if variant == "default" or variant == "first" and first or variant == "even" and even
            )
            anchor = boundaries.get(section)
            border = section.find(W + "pgBorders")
            borders = None if border is None else (border.get(W + "offsetFrom", "text"), tuple(sorted(
                (node.tag, *(node.get(W + prop) for prop in ("val", "sz", "color", "space"))) for node in border
            )))
            result.append((
                anchor, attr("type", "val", "nextPage"),
                tuple(attr("pgSz", key, default) for key, default in
                      (("w", None), ("h", None), ("orient", "portrait"))),
                tuple(attr("pgMar", key, "0") for key in MARGINS),
                (attr("cols", "num", "1"), attr("pgNumType", "start")),
                (attr("lnNumType", "countBy"), attr("lnNumType", "restart", "newPage")),
                borders, first, running,
            ))
        return tuple(result)

    def signature(self):
        settings = self.part(SETTINGS, W + "settings")
        return {
            "본문·참조": self.paragraph_state(),
            "나누기": self.break_state(),
            "구역·머리글·바닥글": self.section_state(),
            "표": table_state(self.body),
            "하이픈": enabled(settings.find(W + "autoHyphenation")),
            "문서 속성": tuple(self.part("docProps/core.xml").findtext(tag, "")
                            for tag in (CORE_TITLE, CORE_CREATED)),
        }


def next_note_id(root, kind):
    return max((int(node.get(W + "id")) for node in root.findall(W + kind)), default=0) + 1


def table_state(body):
    """Compare grid, merged cells and cell contents independently of package IDs."""
    tables = []
    for table in body.iter(W + "tbl"):
        rows = []
        for row in table.findall(W + "tr"):
            cells = []
            for cell in row.findall(W + "tc"):
                span = cell.find(f"{W}tcPr/{W}gridSpan")
                merge = cell.find(f"{W}tcPr/{W}vMerge")
                cells.append((span.get(W + "val", "1") if span is not None else "1",
                              merge.get(W + "val", "continue") if merge is not None else None,
                              tuple(story_text(p)[0] for p in cell.findall(W + "p"))))
            rows.append(tuple(cells))
        tables.append(tuple(rows))
    return tuple(tables)


def story_text(paragraph):
    """Return ordinary text, plus native field instructions and cached results."""
    ordinary, fields, stack = [], [], []
    for node in paragraph.iter():
        if node.tag == W + "fldSimple":
            fields.append((normalize_instruction(node.get(W + "instr", "")), text_content(node)))
        elif node.tag == W + "fldChar":
            event = node.get(W + "fldCharType")
            if event == "begin":
                stack.append(([], []))
            elif event == "end" and stack:
                code, result = stack.pop()
                fields.append((normalize_instruction("".join(code)), "".join(result)))
        elif node.tag == W + "instrText" and stack:
            stack[-1][0].append(node.text or "")
        elif node.tag == W + "t":
            if stack:
                stack[-1][1].append(node.text or "")
            elif not any(node.iterancestors(W + "fldSimple")):
                ordinary.append(node.text or "")
    return "".join(ordinary), fields


def review_settings(package):
    from editing import office_parts, parse_part

    _, stories = office_parts(package, "docx", reviewing=True)
    settings = parse_part(package, SETTINGS) if SETTINGS in package.namelist() else etree.Element(W + "settings")
    if next(settings.iter(W + "writeProtection"), None) is not None:
        raise ValueError("쓰기 보호가 설정된 DOC는 편집할 수 없습니다.")
    return settings, stories


def tracking_enabled(data):
    from editing import open_package

    with open_package(data) as package:
        settings, _ = review_settings(package)
        return enabled(settings.find(W + "trackRevisions"))


def set_tracking(data, value):
    from editing import open_package, rewrite_package

    with open_package(data) as package:
        settings, _ = review_settings(package)
        if SETTINGS not in package.namelist():
            raise ValueError("DOC의 변경 추적 설정을 찾을 수 없습니다.")
        set_property(settings, "trackRevisions", {"val": "1" if value else "0"})
        return rewrite_package(package, {SETTINGS: settings})


def open_doc(data):
    validate_doc(data)
    working = convert_for_edit("doc", "docx", data)
    tracking_enabled(working)  # Inspect imported protection before permitting an edit.
    return working


FORM_CODES = {"FORMTEXT", "FORMCHECKBOX", "FORMDROPDOWN"}
OTHER_REVISIONS = {
    "moveFrom", "moveTo", "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "pPrChange", "rPrChange", "sectPrChange", "tblPrChange", "tblGridChange", "trPrChange", "tcPrChange",
    "tblPrExChange", "cellIns", "cellDel", "cellMerge", "numberingChange",
}


def review_signature(package):
    from editing import parse_part, tracked_body_changes

    def form_properties(node):
        return (node.tag, tuple(sorted(node.attrib.items())), tuple(map(form_properties, node)))

    other_revisions = {W + tag for tag in OTHER_REVISIONS}
    settings, paths = review_settings(package)
    revisions, forms = [], []
    for path in paths:
        root = parse_part(package, path)
        # The round trip may renumber stories and revisions. Compare locations and values,
        # including revision style, before publishing any bytes to the version store.
        story = root.find(W + "body") if path == DOCUMENT else root
        if story is None:
            raise ValueError("DOC의 검토 본문을 읽을 수 없습니다.")
        supported = {change for _, _, _, _, change in tracked_body_changes(story)}
        for node in root.iter():
            if node.tag in other_revisions or node.tag in (W + "ins", W + "del") and node not in supported:
                raise ValueError("이 DOC의 복합 변경 표시를 안전하게 저장할 수 없습니다.")
        for index, paragraph in enumerate(root.iter(W + "p"), 1):
            changes, offset = [], 0
            for node in paragraph.iterdescendants():
                if next(node.iterancestors(W + "p"), None) is not paragraph:
                    continue
                if node in supported:
                    runs = []
                    for run in node:
                        style = tuple(name for name in ("b", "i", "strike")
                                      if enabled(run.find(f"{W}rPr/{W}{name}")))
                        underline = run.find(f"{W}rPr/{W}u")
                        if enabled(underline) and underline.get(W + "val") != "none":
                            style += (underline.get(W + "val", "single"),)
                        text = "".join(item.text or "" for item in run.iter(W + "t", W + "delText"))
                        if runs and runs[-1][0] == style:
                            runs[-1] = (style, runs[-1][1] + text)
                        else:
                            runs.append((style, text))
                    changes.append((offset, node.tag, node.get(W + "author", ""),
                                    node.get(W + "date", "")[:16], tuple(runs)))
                if node.tag == W + "t":
                    offset += len(node.text or "")
            if changes:
                revisions.append((path, index, tuple(changes)))
            fields = tuple((code, value) for code, value in story_text(paragraph)[1]
                           if code.partition(" ")[0].upper() in FORM_CODES)
            metadata = tuple(map(form_properties, paragraph.iter(W + "ffData")))
            if fields or metadata:
                forms.append((path, index, fields, metadata))
    tracking = settings.find(W + "trackRevisions")
    return enabled(tracking) if tracking is not None else None, revisions, forms


def preserve_review(source, updated):
    """Keep ordinary editing from overwriting the text or author of an unresolved change."""
    from editing import open_package

    def marks(data):
        with open_package(data) as package:
            _, revisions, forms = review_signature(package)
        # Edits before a marked run or field can legitimately shift its position.
        return (
            [(path, change[1:]) for path, _, changes in revisions for change in changes],
            [(path, tuple(code for code, _ in fields), metadata) for path, _, fields, metadata in forms],
        )

    if marks(source) != marks(updated):
        raise ValueError("DOC의 기존 변경 표시나 양식 구조를 직접 덮어쓸 수 없습니다.")


def normalize_instruction(instruction):
    instruction = instruction.strip()
    if re.fullmatch(r'CREATEDATE\s+\\@\s*"yyyy\\?-MM\\?-dd"', instruction, re.I):
        return 'CREATEDATE \\@ "yyyy-MM-dd"'
    if instruction.startswith('XE "') and instruction.endswith(': "'):
        return instruction[:-3] + '"'
    return instruction


def read_structure(data):
    from editing import open_package

    validate_doc(data)
    with open_package(convert_for_edit("doc", "docx", data)) as package:
        return WordStructure(package).report()


def apply_edits(data, edits):
    from editing import open_package

    with open_package(data) as package:
        document = WordStructure(package)
        document.edit(edits)
        updated = document.write()
    return updated


def grid_signature(document):
    return tuple(None if (grid := section.find(W + "docGrid")) is None else tuple(
        sorted((key, signed_spacing(value) if key == W + "charSpace" else value)
               for key, value in grid.attrib.items())
    ) for section in document.sections())


def signed_spacing(value):
    if value is not None and len(value) == 10 and value.isascii() and value.isdecimal() and 2**31 <= int(value) < 2**32:
        return str(int(value) - 2**32)
    return value


def signed_grid_spacing(document):
    # Writer can emit a negative DOC grid offset as an unsigned decimal in
    # the working DOCX. Its DOCX importer expects a signed 32-bit number.
    from editing import rewrite_package

    changed = False
    for section in document.sections():
        grid = section.find(W + "docGrid")
        if grid is not None and (value := grid.get(W + "charSpace")) != (normalized := signed_spacing(value)):
            grid.set(W + "charSpace", normalized)
            changed = True
    if changed:
        return rewrite_package(document.package, {DOCUMENT: document.parts[DOCUMENT]})
    return None


def custom_properties(package):
    from editing import parse_part

    if CUSTOM_PROPERTIES not in package.namelist():
        return None

    def property_value(node):
        return (node.tag, tuple(sorted(node.attrib.items())), node.text or "", tuple(map(property_value, node)))

    return sorted((node.get("name", ""), node.get("linkTarget", ""), tuple(map(property_value, node)))
                  for node in parse_part(package, CUSTOM_PROPERTIES))


def restore_document_summary(source, binary):
    # A character toggle cannot change document metadata. Preserve the
    # original OLE property set, which also holds properties opaque to OOXML.
    with olefile.OleFileIO(io.BytesIO(source)) as original:
        if original.exists(DOCUMENT_SUMMARY):
            summary = original.openstream(DOCUMENT_SUMMARY).read()
        else:
            # Empty DocumentSummaryInformation property set (MS-OLEPS).
            fmtid = bytes.fromhex("02d5cdd59c2e1b10939708002b2cf9ae")
            summary = pack("<HHI16sI", 0xfffe, 0, 0, bytes(16), 1) + fmtid + pack("<III", 48, 8, 0)
    output = io.BytesIO(binary)
    with olefile.OleFileIO(output, write_mode=True, raise_defects=olefile.DEFECT_INCORRECT) as exported:
        if not exported.exists(DOCUMENT_SUMMARY) or len(summary) > exported.get_size(DOCUMENT_SUMMARY):
            raise ValueError("DOC의 사용자 지정 문서 속성을 안전하게 보존할 수 없습니다.")
        exported.write_stream(DOCUMENT_SUMMARY, summary.ljust(exported.get_size(DOCUMENT_SUMMARY), b"\0"))
    return output.getvalue()


def section_grids(word, table):
    """Locate the document grid operands of each section in a Word 97+ binary (MS-DOC PlcfSed)."""
    def number(data, offset, size):
        if offset < 0 or offset + size > len(data):
            raise ValueError("DOC의 구역 정보를 읽을 수 없습니다.")
        return int.from_bytes(data[offset:offset + size], "little")

    start, length = number(word, 0xCA, 4), number(word, 0xCE, 4)
    if length < 20 or (length - 4) % 16 or start + length > len(table):
        raise ValueError("DOC의 구역 정보를 읽을 수 없습니다.")
    count = (length - 4) // 16
    sections = []
    for index in range(count):
        operands = {}
        sepx = number(table, start + 4 * (count + 1) + 12 * index + 2, 4)
        if sepx != 0xFFFFFFFF:
            offset = sepx + 2
            end = offset + number(word, sepx, 2)
            while offset < end:
                sprm = number(word, offset, 2)
                offset += 2
                size = SPRM_SIZES[sprm >> 13]
                if size is None:
                    size = 1 + number(word, offset, 1)
                if offset + size > min(end, len(word)):
                    raise ValueError("DOC의 구역 정보를 읽을 수 없습니다.")
                if sprm in GRID_SPRMS:
                    operands[sprm] = (offset, size)  # The last occurrence applies.
                offset += size
        sections.append(operands)
    return sections


def doc_streams(container):
    word = container.openstream("WordDocument").read()
    table = "1Table" if int.from_bytes(word[10:12], "little") & 0x0200 else "0Table"
    return word, container.openstream(table).read()


def restore_section_grid(source, binary):
    # Writer stores the grid as a rounded character width, so another DOCX to DOC
    # pass can move its spacing. A character toggle cannot change the grid: put the
    # original operands back. The caller still verifies the reopened document.
    with olefile.OleFileIO(io.BytesIO(source)) as original:
        source_word, source_table = doc_streams(original)
    output = io.BytesIO(binary)
    with olefile.OleFileIO(output, write_mode=True, raise_defects=olefile.DEFECT_INCORRECT) as exported:
        word, table = doc_streams(exported)
        before, after = section_grids(source_word, source_table), section_grids(word, table)
        if len(before) != len(after):
            return binary
        restored = bytearray(word)
        for left, right in zip(before, after):
            for sprm in left.keys() & right.keys():
                (origin, size), (target, _) = left[sprm], right[sprm]
                restored[target:target + size] = source_word[origin:origin + size]
        exported.write_stream("WordDocument", bytes(restored))
    return output.getvalue()


def verified_roundtrip(data, *, structure=True, verify_review=False, mark_source=None):
    from editing import open_package

    with open_package(data) as intended:
        tracking, revisions, forms = review_signature(intended)
        prepared = None
        if mark_source is not None:
            expected = WordStructure(intended)
            expected_grid = grid_signature(expected)
            prepared = signed_grid_spacing(expected)
            expected_custom = custom_properties(intended)
    binary = convert_for_edit("docx", "doc", data if prepared is None else prepared)
    validate_doc(binary, exported=True)
    if not (structure or verify_review or tracking is not None or revisions or forms or mark_source is not None):
        return binary, None
    reopened_data = convert_for_edit("doc", "docx", binary)
    if mark_source is not None:
        with open_package(reopened_data) as reopened:
            restore_summary = custom_properties(reopened) != expected_custom
            restore_grid = grid_signature(WordStructure(reopened)) != expected_grid
        if restore_summary:
            binary = restore_document_summary(mark_source, binary)
        if restore_grid:
            binary = restore_section_grid(mark_source, binary)
        if restore_summary or restore_grid:
            validate_doc(binary, exported=True)
            reopened_data = convert_for_edit("doc", "docx", binary)
    with open_package(data) as intended, open_package(reopened_data) as reopened:
        reopened_tracking, reopened_revisions, reopened_forms = review_signature(reopened)
        if (bool(tracking) != bool(reopened_tracking) or revisions != reopened_revisions or forms != reopened_forms):
            raise ValueError("DOC 변환 후 변경 추적 또는 양식이 달라져 저장할 수 없습니다.")
        expected = WordStructure(intended)
        actual = WordStructure(reopened)
        if mark_source is not None:
            if (expected.section_state() != actual.section_state()
                    or expected_grid != grid_signature(actual)):
                raise ValueError("DOC 변환 후 구역 또는 문서 격자가 달라져 저장할 수 없습니다.")
            if set(intended.namelist()) != set(reopened.namelist()) or custom_properties(reopened) != expected_custom:
                raise ValueError("DOC 변환 후 구성 요소 또는 사용자 지정 속성이 달라져 저장할 수 없습니다.")
        if not structure:
            if expected.paragraph_state() != actual.paragraph_state():
                raise ValueError("DOC 변환 후 본문 또는 참조가 달라져 저장할 수 없습니다.")
            return binary, reopened_data
        left, right = expected.signature(), actual.signature()
        for label in left:
            if left[label] != right[label]:
                raise ValueError(f"DOC 변환 후 {label} 구조가 달라져 저장할 수 없습니다.")
        for paragraph in actual.body.iter(W + "p"):
            for code, cached in story_text(paragraph)[1]:
                if code.split(" ", 1)[0] in {"TOC", "INDEX", "TOA"} and not cached.strip():
                    raise ValueError("DOC 변환 후 목차 또는 색인에 계산된 결과가 없습니다.")
        for _, expected_value, actual_value in actual.field_results():
            if expected_value != actual_value:
                raise ValueError("DOC 변환 후 필드 계산 결과가 달라져 저장할 수 없습니다.")
    return binary, reopened_data


def edit_doc(data, edits):
    working = open_doc(data)
    if tracking_enabled(working):
        raise ValueError("DOC 구조를 편집하려면 변경 추적을 먼저 끄세요.")
    updated = apply_edits(working, edits)
    preserve_review(working, updated)
    return verified_roundtrip(updated)[0]
