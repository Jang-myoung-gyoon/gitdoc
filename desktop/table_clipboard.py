"""Copy, cut and paste whole Hangul body tables as native HWP or HWPX fragments.

GitDoc keeps the native fragment inside the running app. The system clipboard receives
the cell text with a final marker line naming that fragment. A later copy in another
app replaces the marker, so an outdated table is never pasted in its place.
"""

import hashlib
import io
import itertools
import re
import secrets
import zlib
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass

import olefile
from lxml import etree

from desktop import object_move
from desktop.document_objects import HANGUL
from desktop.hangul_cells import xml_signature
from desktop.hangul_format import HEADER
from desktop.shape_editor import remove_line_segments
from editing import open_package, parse_part, rewrite_package

MARKER = "GitDoc 표 조각"
LIMIT = 8
SKIP = frozenset({HANGUL + "linesegarray"})
# HWP 5 record tags and the little-endian control identifier of a table ("tbl ").
PARA_HEADER, CTRL_HEADER, TABLE_CONTROL = 66, 71, b" lbt"
# Controls, objects and references that a pasted copy could break or duplicate.
BLOCKED = frozenset(HANGUL + name for name in (
    "tbl", "pic", "ole", "container", "equation", "chart", "video", "textart", "rect", "ellipse",
    "arc", "polygon", "curve", "connectLine", "line", "ctrl", "fieldBegin", "fieldEnd", "bookmark",
    "footNote", "endNote", "hiddenComment", "indexmark", "compose", "dutmal", "caption", "secPr",
    "colPr", "header", "footer", "autoNum", "newNum", "pageNumCtrl", "pageHiding", "pageNum",
    "insertBegin", "insertEnd", "deleteBegin", "deleteEnd",
))

SCOPE = "표 개체 복사·잘라내기·붙여넣기는 HWP와 HWPX 문서에서만 지원합니다."
SELECT = "복사하거나 잘라낼 본문 표를 이동 핸들이나 테두리로 다시 선택하세요."
INLINE = "문단 글자 사이에 놓인 표는 표 개체로 복사할 수 없습니다. 독립된 본문 표만 지원합니다."
UNSUPPORTED = ("보호·잠김·중첩 표나 그림, 필드, 각주, 책갈피 같은 참조가 들어 있는 표는 "
               "표 개체로 복사할 수 없습니다.")
PROTECTED = "보호된 한글 문서에서는 표를 복사하거나 붙여 넣을 수 없습니다."
EXTERNAL = "클립보드에 GitDoc 표가 없습니다. 다른 앱에서 복사한 내용은 글자로 붙여 넣으세요."
STALE = "클립보드의 GitDoc 표가 더 이상 보관되어 있지 않습니다. 표를 다시 복사하세요."
FORMAT = "GitDoc 표는 복사한 문서와 같은 확장자(HWP 또는 HWPX)의 문서에만 붙여 넣을 수 있습니다."
STYLES = ("표 서식 정의가 복사한 문서와 달라 붙여 넣을 수 없습니다. GitDoc 표 붙여넣기는 "
          "앱 안에서 서식 정의가 같은 문서 사이에만 지원합니다.")
BOUNDARY = "본문 문단의 처음이나 끝에 캐럿을 두거나 본문 표를 선택한 뒤 붙여 넣으세요."
SECTION_START = "구역 첫 문단 앞에는 표를 붙여 넣을 수 없습니다. 문단 끝에 캐럿을 두세요."
UNCOMPRESSED = "압축하지 않은 HWP 문서에서는 표를 잘라낼 수 없습니다. 복사한 뒤 삭제하세요."
UNVERIFIED = "표와 주변 내용을 보존한 채 적용할 수 없어 변경을 취소했습니다."
PARSER = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)


@dataclass(frozen=True)
class Fragment:
    token: str
    extension: str
    paragraph: bytes  # The HWPX <hp:p> that holds only the table (HWP: its converted form).
    content: tuple  # Table structure without layout caches and instance identifiers.
    styles: str  # Digest of the style definitions every reference in the fragment resolves to.
    text: str
    records: tuple = ()  # HWP: the verbatim paragraph record group and its header length.


class Clipboard:
    """Fragments kept by this process, addressed by the marker on the system clipboard."""

    def __init__(self):
        self.fragments = OrderedDict()

    def keep(self, fragment):
        self.fragments[fragment.token] = fragment
        self.fragments.move_to_end(fragment.token)
        while len(self.fragments) > LIMIT:
            self.fragments.popitem(last=False)

    def resolve(self, value):
        if not isinstance(value, str):
            raise ValueError(EXTERNAL)
        text = normalized(value)
        match = re.search(rf"\[{re.escape(MARKER)} ([0-9a-f]{{16}})\]\Z", text)
        if match is None:
            raise ValueError(EXTERNAL)
        fragment = self.fragments.get(match[1])
        if fragment is None or fragment.text != text:
            raise ValueError(STALE)
        return fragment


CLIPBOARD = Clipboard()


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def section_part(section):
    return f"Contents/section{section}.xml"


def paragraphs(root):
    nodes = list(root)
    if not nodes or any(node.tag != HANGUL + "p" for node in nodes):
        raise ValueError(UNVERIFIED)
    return nodes


def signatures(root, *, synthetic_ids):
    return [xml_signature(node, skip=SKIP, synthetic_ids=synthetic_ids) for node in paragraphs(root)]


def content_signature(paragraph):
    copy = deepcopy(paragraph)
    for table in copy.iter(HANGUL + "tbl"):
        table.attrib.pop("id", None)
    return xml_signature(copy, skip=SKIP, synthetic_ids=True)


def supported(table):
    if not object_move.safe_hangul_table(table):
        return False
    return not any(isinstance(node.tag, str) and (node.tag in BLOCKED or "binaryItemIDRef" in node.attrib)
                   for node in table.iterdescendants())


def table_text(table, token):
    def cell(node):
        sublist = node.find(HANGUL + "subList")
        lines = ["".join("".join(text.itertext()) for text in paragraph.iter(HANGUL + "t"))
                 for paragraph in sublist.findall(HANGUL + "p")]
        return " ".join(lines).translate({9: " ", 10: " ", 13: " "})

    rows = ["\t".join(cell(node) for node in row.findall(HANGUL + "tc")) for row in table.findall(HANGUL + "tr")]
    return "\n".join([*rows, f"[{MARKER} {token}]"])


def style_digest(extension, data):
    if extension == "hwpx":
        with open_package(data) as archive:
            return hashlib.sha256(archive.read(HEADER)).hexdigest()
    with olefile.OleFileIO(io.BytesIO(data)) as document:
        return hashlib.sha256(document.openstream("DocInfo").read()).hexdigest()


def section_records(data, section):
    with olefile.OleFileIO(io.BytesIO(data)) as document:
        compressed = int.from_bytes(document.openstream("FileHeader").read()[36:40], "little") & 1
        source = document.openstream(["BodyText", f"Section{section}"]).read()
    try:
        return object_move.hwp_paragraph_records(zlib.decompress(source, -15) if compressed else source)
    except zlib.error as error:
        raise ValueError(UNVERIFIED) from error


def check_table_records(group):
    """Accept one paragraph whose only control is a table, as in its HWPX form."""
    controls = []
    offset = 0
    while offset + 4 <= len(group):
        word = int.from_bytes(group[offset:offset + 4], "little")
        tag, level, size = word & 1023, (word >> 10) & 1023, word >> 20
        start = offset + 4
        if size == 4095:
            size = int.from_bytes(group[start:start + 4], "little")
            start += 4
        if offset == 0 and (tag, level) != (PARA_HEADER, 0):
            raise ValueError(UNVERIFIED)
        if level == 1 and tag == CTRL_HEADER:
            controls.append(group[start:start + 4])
        offset = start + size
    if offset != len(group) or controls != [TABLE_CONTROL]:
        raise ValueError(UNSUPPORTED)


def selected_block(body, address):
    if (not isinstance(address, list) or len(address) != 3 or any(type(i) is not int for i in address)
            or address[2] != 0 or address[0] != body.section):
        raise ValueError(SELECT)
    block = next((b for b in body.blocks if b.kind == "table" and list(b.address) == address), None)
    if block is None:
        inline = any(b.kind == "table" and list(b.address) == address for b in body.inline)
        raise ValueError(INLINE if inline else SELECT)
    if address[1] == 0 or not body.allowed(block) or not supported(block.control):
        raise ValueError(UNSUPPORTED)
    return block


def copy_table(extension, data, xml, address):
    """Return a fragment for the body table at `address`. `xml` is the HWPX form of `data`."""
    if extension not in ("hwp", "hwpx"):
        raise ValueError(SCOPE)
    if not isinstance(address, list) or not address or type(address[0]) is not int:
        raise ValueError(SELECT)
    with open_package(xml) as archive:
        _, root, body = object_move.source_body(archive, address[0])
    nodes = paragraphs(root)
    block = selected_block(body, address)
    records = ()
    if extension == "hwp":
        groups = section_records(data, address[0])
        if len(groups) != len(nodes):
            raise ValueError(UNVERIFIED)
        records = groups[address[1]]
        check_table_records(records[0])
    token = secrets.token_hex(8)
    return Fragment(token=token, extension=extension, paragraph=etree.tostring(block.node, with_tail=False),
                    content=content_signature(block.node), styles=style_digest(extension, data),
                    text=table_text(block.control, token), records=records)


def hwp_splice(data, section, order):
    """Rewrite one BodyText section from existing (index) or copied (record, header) paragraphs."""
    stream = io.BytesIO(data)
    key = ["BodyText", f"Section{section}"]
    with olefile.OleFileIO(stream, write_mode=True) as document:
        compressed = int.from_bytes(document.openstream("FileHeader").read()[36:40], "little") & 1
        source = document.openstream(key).read()
        try:
            records = object_move.hwp_paragraph_records(zlib.decompress(source, -15) if compressed else source)
        except zlib.error as error:
            raise ValueError(UNVERIFIED) from error
        # The high bit marks the final paragraph; every other record byte is kept.
        if (not order or order[0] != 0
                or any(bool(record[header + 3] & 0x80) != (index == len(records) - 1)
                       for index, (record, header) in enumerate(records))):
            raise ValueError(UNVERIFIED)
        parts = []
        for index, item in enumerate(order):
            record, header = records[item] if type(item) is int else item
            flags = record[header + 3] & 0x7f
            parts.append(record[:header + 3] + bytes([flags | (0x80 if index == len(order) - 1 else 0)])
                         + record[header + 4:])
        content = b"".join(parts)
        if compressed:
            content = zlib.compress(content, level=9, wbits=-15)
        elif len(content) < len(source):
            raise ValueError(UNCOMPRESSED)
        object_move.write_hwp_section(document, key, source, content)
    return stream.getvalue()


def verify_streams(source, output, section):
    changed = ["BodyText", f"Section{section}"]
    with olefile.OleFileIO(io.BytesIO(source)) as old, olefile.OleFileIO(io.BytesIO(output)) as new:
        if old.listdir(streams=True, storages=True) != new.listdir(streams=True, storages=True):
            raise ValueError(UNVERIFIED)
        if any(old.openstream(path).read() != new.openstream(path).read()
               for path in old.listdir() if path != changed):
            raise ValueError(UNVERIFIED)


def reopened_section(package, section):
    with open_package(package) as archive:
        return parse_part(archive, section_part(section))


def verify_hwp(source, output, section, before, position, content, convert):
    """Compare the reopened section: unchanged neighbors and, if given, the inserted table."""
    verify_streams(source, output, section)
    root = reopened_section(convert(output), section)
    after = signatures(root, synthetic_ids=True)
    if content is None:
        expected = before[:position] + before[position + 1:]
        if after != expected:
            raise ValueError(UNVERIFIED)
        return
    if (len(after) != len(before) + 1 or after[:position] + after[position + 1:] != before
            or content_signature(paragraphs(root)[position]) != content):
        raise ValueError(UNVERIFIED)


def next_id(values):
    numbers = {int(value) for value in values if value and value.isascii() and value.isdigit()}
    candidate = max(numbers, default=0) + 1
    if candidate < 2 ** 31:
        return str(candidate)
    return str(next(number for number in itertools.count(1) if number not in numbers))


def cut_table(extension, data, xml, address, convert):
    """Return the kept fragment and the document without the table, or raise and keep both."""
    fragment = copy_table(extension, data, xml, address)
    section, index = address[0], address[1]
    if extension == "hwpx":
        with open_package(data) as archive:
            part, root, _ = object_move.source_body(archive, section)
            before = signatures(root, synthetic_ids=False)
            root.remove(paragraphs(root)[index])
            updated = rewrite_package(archive, {part: root})
        if signatures(reopened_section(updated, section), synthetic_ids=False) != before[:index] + before[index + 1:]:
            raise ValueError(UNVERIFIED)
        return fragment, updated
    before = signatures(reopened_section(xml, section), synthetic_ids=True)
    order = [item for item in range(len(before)) if item != index]
    updated = hwp_splice(data, section, order)
    verify_hwp(data, updated, section, before, index, None, convert)
    return fragment, updated


def paste_table(extension, data, xml, fragment, section, index, edge, convert):
    """Insert the fragment as its own body paragraph before or after paragraph `index`."""
    if extension not in ("hwp", "hwpx"):
        raise ValueError(SCOPE)
    if fragment.extension != extension:
        raise ValueError(FORMAT)
    if edge not in ("before", "after") or type(section) is not int or type(index) is not int:
        raise ValueError(BOUNDARY)
    if fragment.styles != style_digest(extension, data):
        raise ValueError(STYLES)
    position = index + (edge == "after")
    if position == 0:
        raise ValueError(SECTION_START)
    if extension == "hwpx":
        with open_package(data) as archive:
            part, root, _ = object_move.source_body(archive, section)
            nodes = paragraphs(root)
            if not 0 <= index < len(nodes):
                raise ValueError(BOUNDARY)
            before = signatures(root, synthetic_ids=False)
            node = etree.fromstring(fragment.paragraph, parser=PARSER)
            remove_line_segments(node)
            node.set("id", next_id(item.get("id") for item in nodes))
            table = node.find(f"{HANGUL}run/{HANGUL}tbl")
            if table is None:
                raise ValueError(UNVERIFIED)
            table.set("id", next_id(item.get("id") for item in root.iter()
                                    if isinstance(item.tag, str) and item.tag != HANGUL + "p"))
            if edge == "before":
                nodes[index].addprevious(node)
            else:
                nodes[index].addnext(node)
            inserted = xml_signature(node, skip=SKIP)
            if content_signature(node) != fragment.content:
                raise ValueError(UNVERIFIED)
            updated = rewrite_package(archive, {part: root})
        after = signatures(reopened_section(updated, section), synthetic_ids=False)
        if after != before[:position] + [inserted] + before[position:]:
            raise ValueError(UNVERIFIED)
        return updated
    before = signatures(reopened_section(xml, section), synthetic_ids=True)
    if not 0 <= index < len(before) or not fragment.records:
        raise ValueError(BOUNDARY)
    if len(section_records(data, section)) != len(before):
        raise ValueError(UNVERIFIED)
    order = list(range(len(before)))
    order.insert(position, fragment.records)
    updated = hwp_splice(data, section, order)
    verify_hwp(data, updated, section, before, position, fragment.content, convert)
    return updated
