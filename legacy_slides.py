"""Read slide text, display order and hidden state from simple binary PPT files.

Only unencrypted PowerPoint 97-2003 files whose persist directory, document and
slide records resolve cleanly are supported (MS-PPT 2.3). Anything else returns
``None`` so callers keep their existing conversion path. The original bytes are
never modified.
"""

import io
import re
import struct
from dataclasses import dataclass

import olefile

OLE = bytes.fromhex("D0CF11E0A1B11AE1")
DOCUMENT_STREAM = "PowerPoint Document"
CURRENT_USER_STREAM = "Current User"
MAX_STREAM = 64 * 1024 * 1024
MAX_SLIDES = 2500
MAX_DEPTH = 32
MAX_EDITS = 256

RT_DOCUMENT = 0x03E8
RT_SLIDE = 0x03EE
RT_SLIDE_PERSIST_ATOM = 0x03F3
RT_SLIDE_SHOW_SLIDE_INFO_ATOM = 0x03F9
RT_OUTLINE_TEXT_REF_ATOM = 0x0F9E
RT_TEXT_HEADER_ATOM = 0x0F9F
RT_TEXT_CHARS_ATOM = 0x0FA0
RT_TEXT_BYTES_ATOM = 0x0FA8
RT_SLIDE_LIST_WITH_TEXT = 0x0FF0
RT_USER_EDIT_ATOM = 0x0FF5
RT_CURRENT_USER_ATOM = 0x0FF6
RT_PERSIST_DIRECTORY_ATOM = 0x1772
HEADER_TOKEN = 0xE391C05F
HIDDEN_FLAG = 0x0004

MARKER = re.compile(r"\[슬라이드 (\d+) · ID (\d+)( · 숨김)?\]")


class Unsupported(Exception):
    pass


@dataclass(frozen=True)
class LegacySlide:
    slide_id: int
    hidden: bool
    lines: tuple


def header(stream, offset):
    if offset < 0 or offset + 8 > len(stream):
        raise Unsupported("record header outside stream")
    ver_instance, kind, length = struct.unpack_from("<HHI", stream, offset)
    end = offset + 8 + length
    if end > len(stream):
        raise Unsupported("record body outside stream")
    return ver_instance & 0xF, ver_instance >> 4, kind, offset + 8, end


def children(stream, start, end):
    offset = start
    while offset < end:
        record = header(stream, offset)
        if record[4] > end:
            raise Unsupported("child record outside container")
        yield record
        offset = record[4]


def atom(stream, offset, kind, minimum):
    version, _, found, body, end = header(stream, offset)
    if found != kind or version == 0xF or end - body < minimum:
        raise Unsupported(f"expected record {kind:#06x}")
    return body, end


def persist_directory(stream, current_edit):
    directory, visited, offset = {}, set(), current_edit
    document_ref = None
    while offset and len(visited) < MAX_EDITS:
        if offset in visited:
            raise Unsupported("edit chain loop")
        visited.add(offset)
        body, end = atom(stream, offset, RT_USER_EDIT_ATOM, 0x1C)
        if end - body != 0x1C:
            # A trailing encryptSessionPersistIdRef marks an encrypted document.
            raise Unsupported("encrypted or extended user edit")
        last_edit, persist_offset, doc_ref = struct.unpack_from("<III", stream, body + 8)
        if document_ref is None:
            document_ref = doc_ref
        entries, entries_end = atom(stream, persist_offset, RT_PERSIST_DIRECTORY_ATOM, 0)
        position = entries
        while position < entries_end:
            if position + 4 > entries_end:
                raise Unsupported("persist directory entry")
            (packed,) = struct.unpack_from("<I", stream, position)
            first, count = packed & 0xFFFFF, packed >> 20
            position += 4
            if position + 4 * count > entries_end:
                raise Unsupported("persist directory offsets")
            for index, value in enumerate(struct.unpack_from(f"<{count}I", stream, position)):
                # Newer edits are visited first and take precedence.
                directory.setdefault(first + index, value)
            position += 4 * count
        offset = last_edit
    if offset:
        raise Unsupported("edit chain too long")
    return directory, document_ref


def text_value(stream, kind, body, end):
    raw = stream[body:end]
    if kind == RT_TEXT_CHARS_ATOM:
        if len(raw) % 2:
            raise Unsupported("odd UTF-16 text")
        value = raw.decode("utf-16-le")
    else:
        value = raw.decode("latin-1")
    # MS-PPT uses CR between paragraphs and VT for line breaks inside one.
    return re.split("[\r\x0b]", value)


def slide_list(stream, start, end):
    """Return [(persist_ref, slide_id, [texts])] in display order."""
    for version, instance, kind, body, child_end in children(stream, start, end):
        if kind == RT_SLIDE_LIST_WITH_TEXT and version == 0xF and instance == 0:
            slides = []
            for _, _, item_kind, item_body, item_end in children(stream, body, child_end):
                if item_kind == RT_SLIDE_PERSIST_ATOM:
                    if item_end - item_body < 0x14:
                        raise Unsupported("slide persist atom")
                    persist_ref, _, _, slide_id = struct.unpack_from("<IIiI", stream, item_body)
                    slides.append((persist_ref, slide_id, []))
                    if len(slides) > MAX_SLIDES:
                        raise Unsupported("too many slides")
                elif item_kind in (RT_TEXT_CHARS_ATOM, RT_TEXT_BYTES_ATOM):
                    if not slides:
                        raise Unsupported("text before slide persist atom")
                    slides[-1][2].append(text_value(stream, item_kind, item_body, item_end))
            return slides
    return []


def slide_content(stream, offset, outline):
    version, _, kind, body, end = header(stream, offset)
    if kind != RT_SLIDE or version != 0xF:
        raise Unsupported("slide container")
    hidden = False
    texts = []
    referenced = False

    def walk(start, stop, depth):
        nonlocal hidden, referenced
        if depth > MAX_DEPTH:
            raise Unsupported("record nesting")
        for item_version, _, item_kind, item_body, item_end in children(stream, start, stop):
            if item_version == 0xF:
                walk(item_body, item_end, depth + 1)
            elif item_kind == RT_SLIDE_SHOW_SLIDE_INFO_ATOM and depth == 0:
                if item_end - item_body < 12:
                    raise Unsupported("slide show info atom")
                hidden = bool(stream[item_body + 10] & HIDDEN_FLAG)
            elif item_kind == RT_OUTLINE_TEXT_REF_ATOM:
                if item_end - item_body < 4:
                    raise Unsupported("outline reference")
                (index,) = struct.unpack_from("<i", stream, item_body)
                if not 0 <= index < len(outline):
                    raise Unsupported("outline reference index")
                referenced = True
                texts.append(outline[index])
            elif item_kind in (RT_TEXT_CHARS_ATOM, RT_TEXT_BYTES_ATOM):
                texts.append(text_value(stream, item_kind, item_body, item_end))

    walk(body, end, 0)
    if not referenced and outline:
        # Older writers keep placeholder text only in the slide list.
        texts = outline + texts
    lines = tuple(line.strip() for text in texts for line in text if line.strip())
    return hidden, lines


def parse(data):
    if not data.startswith(OLE):
        raise Unsupported("not an OLE container")
    with olefile.OleFileIO(io.BytesIO(data)) as container:
        if not container.exists(DOCUMENT_STREAM) or not container.exists(CURRENT_USER_STREAM):
            raise Unsupported("missing PowerPoint streams")
        if container.exists("EncryptedSummary"):
            raise Unsupported("encrypted document")
        if container.get_size(DOCUMENT_STREAM) > MAX_STREAM:
            raise Unsupported("document stream too large")
        user = container.openstream(CURRENT_USER_STREAM).read(64 * 1024)
        stream = container.openstream(DOCUMENT_STREAM).read()
    body, _ = atom(user, 0, RT_CURRENT_USER_ATOM, 16)
    size, token, current_edit = struct.unpack_from("<III", user, body)
    if size != 0x14 or token != HEADER_TOKEN:
        raise Unsupported("encrypted or unknown current user atom")
    directory, document_ref = persist_directory(stream, current_edit)
    if document_ref not in directory:
        raise Unsupported("document persist reference")
    version, _, kind, doc_body, doc_end = header(stream, directory[document_ref])
    if kind != RT_DOCUMENT or version != 0xF:
        raise Unsupported("document container")
    slides, seen = [], set()
    for persist_ref, slide_id, outline in slide_list(stream, doc_body, doc_end):
        if persist_ref not in directory or slide_id in seen:
            raise Unsupported("slide persist reference")
        seen.add(slide_id)
        hidden, lines = slide_content(stream, directory[persist_ref], outline)
        slides.append(LegacySlide(slide_id, hidden, lines))
    return slides


def read_slides(data):
    """Return the slides of a supported binary PPT in display order, else ``None``."""
    try:
        return parse(data)
    except Exception:  # noqa: BLE001 - any parser failure keeps the existing conversion path.
        return None


def marker(number, slide):
    return f"[슬라이드 {number} · ID {slide.slide_id}{' · 숨김' if slide.hidden else ''}]"


def slide_lines(slides):
    for number, slide in enumerate(slides, 1):
        yield marker(number, slide)
        yield from slide.lines


def parse_extracted(text):
    """Split extracted PPT text into slides when every block carries a slide ID."""
    slides, current = [], None
    for line in text.splitlines():
        found = MARKER.fullmatch(line)
        if found:
            current = {"number": int(found[1]), "id": int(found[2]), "hidden": bool(found[3]), "lines": []}
            slides.append(current)
        elif current is None:
            return None
        else:
            current["lines"].append(line)
    return slides or None


def aligned_comparison_text(text):
    """Order slides by stable ID so moved slides still compare with themselves."""
    slides = parse_extracted(text)
    if slides is None:
        return None
    order = " → ".join(f"ID {slide['id']}" for slide in slides)
    lines = [f"슬라이드 표시 순서: {order}"]
    for slide in sorted(slides, key=lambda item: item["id"]):
        lines.append(f"[슬라이드 ID {slide['id']}{' · 숨김' if slide['hidden'] else ''}]")
        lines.extend(slide["lines"])
    return "\n".join(lines)


def slide_view(decks):
    """Return per-version slide lists and pairs aligned by slide ID for the desktop view."""
    views = [[{"number": number, "id": slide.slide_id, "hidden": slide.hidden, "text": "\n".join(slide.lines)}
              for number, slide in enumerate(deck, 1)] for deck in decks]
    if len(views) != 2:
        return views, [dict(left=None, right=slide["number"], changed=False) for slide in views[-1]] if views else []
    before = {slide["id"]: slide for slide in views[0]}
    after = {slide["id"]: slide for slide in views[1]}
    pairs = []
    for slide in views[1]:
        old = before.get(slide["id"])
        pairs.append([old and old["number"], slide["number"]])
    pairs.extend([slide["number"], None] for slide in views[0] if slide["id"] not in after)
    changes = []
    for left, right in pairs:
        old = views[0][left - 1] if left else None
        new = views[1][right - 1] if right else None
        changes.append(old is None or new is None or old["text"] != new["text"]
                       or old["hidden"] != new["hidden"] or old["number"] != new["number"])
    return views, [dict(left=left, right=right, changed=changed)
                   for (left, right), changed in zip(pairs, changes)]
