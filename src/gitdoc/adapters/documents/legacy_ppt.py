"""Same-length slide text edits written directly into PowerPoint 97–2003 binaries.

The writer only overwrites the payload bytes of existing slide text atoms in
place. Record sizes, persist offsets, the compound-file layout and every other
stream therefore stay byte-identical, which the preservation check verifies
before a version is published.
"""

import hashlib
import io
import os
import re
import struct
from collections import namedtuple

import olefile

from legacy_slides import (
    CURRENT_USER_STREAM as CURRENT_USER,
    DOCUMENT_STREAM, HEADER_TOKEN, HIDDEN_FLAG, MAX_DEPTH, OLE,
    RT_CURRENT_USER_ATOM as RT_CURRENT_USER,
    RT_DOCUMENT,
    RT_OUTLINE_TEXT_REF_ATOM as RT_OUTLINE_TEXT_REF,
    RT_PERSIST_DIRECTORY_ATOM as RT_PERSIST_DIRECTORY,
    RT_SLIDE,
    RT_SLIDE_LIST_WITH_TEXT as RT_SLIDE_LIST,
    RT_SLIDE_PERSIST_ATOM as RT_SLIDE_PERSIST,
    RT_SLIDE_SHOW_SLIDE_INFO_ATOM as RT_SLIDE_SHOW_INFO,
    RT_TEXT_BYTES_ATOM as RT_TEXT_BYTES,
    RT_TEXT_CHARS_ATOM as RT_TEXT_CHARS,
    RT_TEXT_HEADER_ATOM as RT_TEXT_HEADER,
    RT_USER_EDIT_ATOM as RT_USER_EDIT,
    Unsupported, header, read_slides,
)

ENV = "DOCVERS_PPT_NATIVE_TEXT"
SCOPE = "ppt97-single-save-same-length-slide-text"
PLATFORMS = ("macos", "windows")
# Installer evidence per scope and platform. A scope is enabled by default only
# when both installers recorded read, compare and save passes without calling
# an external converter. The save check includes reopening with an empty cache.
# Until then ENV=1 opts in for QA.
EVIDENCE = {SCOPE: {}}

# Keep native block IDs distinct from the converted PPTX paragraph numbering.
BLOCK_BASE = 1 << 40
ID_STRIDE = 100000
BLOCKED_PARTS = {
    "vba", "_vba_project", "_vba_project_cur", "macros", "digitalsignature", "\x05digitalsignature",
    "_xmlsignatures", "_signatures", "encryptioninfo", "encryptedpackage", "encryptedsummary",
}

RT_VBA_INFO = 0x03FF
RT_VBA_INFO_ATOM = 0x0400
RT_DRAWING = 0x040C
RT_CRYPT_SESSION = 0x2F14
RT_CLIENT_TEXTBOX = 0xF00D
# The null project reference and zero macro flag indicate an empty marker.
# Impress writes runtime version 1, while MS-PPT specifies version 2.
EMPTY_VBA_INFO_ATOMS = tuple(
    struct.pack("<HHIIII", 2, RT_VBA_INFO_ATOM, 12, 0, 0, version) for version in (1, 2)
)
# Fields, hyperlinks and bookmarks address character ranges whose meaning a
# text replacement could change even when the length is kept.
RT_RANGE_BOUND = {
    0x0FA7,  # TextBookmarkAtom
    0x0FD8,  # SlideNumberMCAtom
    0x0FDF,  # TextInteractiveInfoAtom
    0x0FF2,  # InteractiveInfoContainer
    0x0FF7,  # DateTimeMCAtom
    0x0FF8,  # GenericDateMCAtom
    0x0FF9,  # HeaderMCAtom
    0x0FFA,  # FooterMCAtom
    0x1015,  # RTFDateTimeMCAtom
}
UNSUPPORTED_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff\U00010000-\U0010ffff]")

Record = namedtuple("Record", "version instance kind start body end")
Block = namedtuple("Block", "id slide text start length wide editable")


class OutOfScope(Exception):
    """The input or edit is outside the verified binary PPT write scope."""


def scope_verified(scope=SCOPE, evidence=None):
    records = (EVIDENCE if evidence is None else evidence).get(scope) or {}
    return all(
        isinstance(records.get(platform), dict)
        and all(records[platform].get(step) is True for step in ("read", "compare", "save", "reopen"))
        and type(records[platform].get("converter_calls")) is int
        and records[platform]["converter_calls"] == 0
        and isinstance(records[platform].get("build"), str)
        and bool(records[platform]["build"].strip())
        for platform in PLATFORMS
    )


def enabled():
    value = os.environ.get(ENV, "").strip().lower()
    if value in ("1", "true", "on"):
        return True
    if value in ("0", "false", "off"):
        return False
    return scope_verified()


def records(data, start, end):
    position = start
    while position < end:
        try:
            version, instance, kind, body, stop = header(data, position)
        except Unsupported as error:
            raise OutOfScope(str(error)) from error
        if stop > end:
            raise OutOfScope("record exceeds its parent")
        yield Record(version, instance, kind, position, body, stop)
        position = stop


def record_at(data, offset, kind):
    if not 0 <= offset <= len(data) - 8:
        raise OutOfScope("record offset outside the stream")
    record = next(records(data, offset, len(data)))
    if record.kind != kind:
        raise OutOfScope(f"expected record 0x{kind:04X}")
    return record


def children(data, record):
    if record.version != 0xF:
        raise OutOfScope("expected a container record")
    return list(records(data, record.body, record.end))


def walk(data, record, depth=0):
    if depth > MAX_DEPTH:
        raise OutOfScope("record nesting too deep")
    yield record
    if record.version == 0xF:
        for child in records(data, record.body, record.end):
            yield from walk(data, child, depth + 1)


def has_unsupported_project_records(stream, document):
    empty_marker_atom = None
    for item in walk(stream, document):
        if item.kind == RT_VBA_INFO:
            if (empty_marker_atom is not None or (item.version, item.instance) != (0xF, 1)
                    or stream[item.body:item.end] not in EMPTY_VBA_INFO_ATOMS):
                return True
            empty_marker_atom = item.body
        elif item.kind == RT_CRYPT_SESSION or (item.kind == RT_VBA_INFO_ATOM and item.start != empty_marker_atom):
            return True
    return False


def text_groups(items):
    """Split a text record sequence into TextHeaderAtom-led groups."""
    groups = []
    for item in items:
        if item.kind == RT_TEXT_HEADER:
            groups.append([item])
        elif groups:
            groups[-1].append(item)
    result = []
    for group in groups:
        texts = [item for item in group if item.kind in (RT_TEXT_CHARS, RT_TEXT_BYTES)]
        if len(texts) > 1:
            raise OutOfScope("text group has several text atoms")
        result.append((texts[0] if texts else None,
                       not any(item.kind in RT_RANGE_BOUND for item in group)))
    return result


def container_streams(data):
    if not isinstance(data, (bytes, bytearray)) or not data.startswith(OLE):
        raise OutOfScope("not a compound file")
    try:
        with olefile.OleFileIO(io.BytesIO(data)) as container:
            entries = container.listdir(streams=True, storages=True)
            if any(part.lower() in BLOCKED_PARTS for path in entries for part in path):
                raise OutOfScope("protected, signed or macro-enabled presentation")
            streams = {"/".join(path): container.openstream(path).read()
                       for path in container.listdir(streams=True, storages=False)}
            storages = sorted("/".join(path) for path in entries if "/".join(path) not in streams)
    except OutOfScope:
        raise
    except (OSError, ValueError, IndexError, KeyError, struct.error, RecursionError) as error:
        raise OutOfScope("unreadable compound file") from error
    if DOCUMENT_STREAM not in streams or CURRENT_USER not in streams:
        raise OutOfScope("missing PowerPoint streams")
    return streams, storages


def persist_directory(stream, offset):
    record = record_at(stream, offset, RT_PERSIST_DIRECTORY)
    directory = {}
    position = record.body
    while position < record.end:
        if record.end - position < 4:
            raise OutOfScope("truncated persist directory")
        info, = struct.unpack_from("<I", stream, position)
        first, count = info & 0xFFFFF, info >> 20
        position += 4
        if record.end - position < 4 * count:
            raise OutOfScope("truncated persist directory")
        for index in range(count):
            if first + index in directory:
                raise OutOfScope("duplicate persist identifier")
            directory[first + index], = struct.unpack_from("<I", stream, position + 4 * index)
        position += 4 * count
    return directory


def paragraphs(stream, record):
    wide = record.kind == RT_TEXT_CHARS
    encoding = "utf-16-le" if wide else "latin-1"
    try:
        value = stream[record.body:record.end].decode(encoding)
    except UnicodeDecodeError as error:
        raise OutOfScope("invalid UTF-16 slide text") from error
    position = record.body
    for text in value.split("\r"):
        length = len(text.encode(encoding))
        yield text, position, length, wide
        position += length + (2 if wide else 1)


class Deck:
    """The live slide text of a single-save, unencrypted PowerPoint 97–2003 file."""

    def __init__(self, data):
        self.streams, self.storages = container_streams(data)
        self.stream = stream = self.streams[DOCUMENT_STREAM]
        current = self.streams[CURRENT_USER]
        try:
            options, kind, length = struct.unpack_from("<HHI", current, 0)
            size, token, edit_offset, _, file_version, major, minor = struct.unpack_from("<IIIHHBB", current, 8)
        except struct.error as error:
            raise OutOfScope("truncated Current User stream") from error
        if (options != 0 or kind != RT_CURRENT_USER or length > len(current) - 8 or
                length < 24 or size != 0x14 or token != HEADER_TOKEN or
                (file_version, major, minor) != (0x03F4, 3, 0)):
            raise OutOfScope("unsupported or encrypted PowerPoint version")
        user = record_at(stream, edit_offset, RT_USER_EDIT)
        if user.end - user.body != 28:
            raise OutOfScope("encrypted or unsupported user edit")
        _, _, _, _, last_edit, directory_offset, document_ref, _ = struct.unpack_from("<IHBBIIII", stream, user.body)
        if last_edit:
            raise OutOfScope("incremental save history")
        self.directory = persist_directory(stream, directory_offset)
        if len(set(self.directory.values())) != len(self.directory):
            raise OutOfScope("persist objects share a stream offset")
        if document_ref not in self.directory:
            raise OutOfScope("missing document persist object")
        document = record_at(stream, self.directory[document_ref], RT_DOCUMENT)
        if has_unsupported_project_records(stream, document):
            raise OutOfScope("macro project or encryption")
        lists = [item for item in children(stream, document) if item.kind == RT_SLIDE_LIST and item.instance == 0]
        if len(lists) > 1:
            raise OutOfScope("several slide lists")
        self.slides = []
        for item in children(stream, lists[0]) if lists else ():
            if item.kind == RT_SLIDE_PERSIST:
                if item.end - item.body < 16:
                    raise OutOfScope("truncated slide persist atom")
                persist, _, _, slide_id = struct.unpack_from("<IIiI", stream, item.body)
                self.slides.append({"persist": persist, "slide_id": slide_id, "outline": []})
            elif not self.slides:
                raise OutOfScope("slide text before its slide")
            else:
                self.slides[-1]["outline"].append(item)
        if len({slide["persist"] for slide in self.slides}) != len(self.slides):
            raise OutOfScope("slide list repeats a persist object")
        self.blocks = []
        for number, slide in enumerate(self.slides, 1):
            self.read_slide(number, slide)

    def read_slide(self, number, slide):
        stream = self.stream
        if slide["persist"] not in self.directory:
            raise OutOfScope("missing slide persist object")
        container = record_at(stream, self.directory[slide["persist"]], RT_SLIDE)
        outline = text_groups(slide["outline"])
        info = next((item for item in children(stream, container) if item.kind == RT_SLIDE_SHOW_INFO), None)
        slide["hidden"] = bool(info and info.end - info.body >= 12 and
                               stream[info.body + 10] & HIDDEN_FLAG)
        ordered, references = [], {}
        for drawing in (item for item in children(stream, container) if item.kind == RT_DRAWING):
            for item in walk(stream, drawing):
                if item.kind != RT_CLIENT_TEXTBOX:
                    continue
                items = children(stream, item)
                reference = next((child for child in items if child.kind == RT_OUTLINE_TEXT_REF), None)
                if reference is not None:
                    if reference.end - reference.body < 4:
                        raise OutOfScope("truncated outline text reference")
                    index, = struct.unpack_from("<i", stream, reference.body)
                    if not 0 <= index < len(outline):
                        raise OutOfScope("outline text reference outside the slide")
                    if index not in references:
                        references[index] = len(ordered)
                        text_record, safe = outline[index]
                        ordered.append((text_record, safe and not any(child.kind in RT_RANGE_BOUND for child in items)))
                    else:
                        first = references[index]
                        # A shared text atom can change more than one shape.
                        ordered[first] = (ordered[first][0], False)
                else:
                    ordered.extend(text_groups(items))
        ordered.extend((record, False) for index, (record, _) in enumerate(outline) if index not in references)
        ordinal = 0
        for text_record, safe in ordered:
            if text_record is None:
                continue
            for text, start, length, wide in paragraphs(stream, text_record):
                ordinal += 1
                if ordinal >= ID_STRIDE:
                    raise OutOfScope("too many paragraphs on a slide")
                editable = safe and not UNSUPPORTED_TEXT.search(text)
                self.blocks.append(Block(BLOCK_BASE + number * ID_STRIDE + ordinal, number,
                                         text.replace("\x0b", "\n"), start, length, wide, editable))

    def signature(self):
        """Slide order, hidden state and structure outside the slide text payloads."""
        masked = bytearray(self.stream)
        for block in self.blocks:
            masked[block.start:block.start + block.length] = b"\x00" * block.length
        return {
            "slides": [(slide["slide_id"], slide["persist"], slide["hidden"]) for slide in self.slides],
            "structure": hashlib.sha256(masked).hexdigest(),
            "streams": {name: hashlib.sha256(content).hexdigest()
                        for name, content in sorted(self.streams.items()) if name != DOCUMENT_STREAM},
            "storages": self.storages,
        }


def read_deck(data):
    try:
        deck = Deck(data)
    except struct.error as error:
        raise OutOfScope("truncated PowerPoint record") from error
    deck.view_slides = read_slides(data)
    if not deck.view_slides or [(slide.slide_id, slide.hidden) for slide in deck.view_slides] != [
        (slide["slide_id"], slide["hidden"]) for slide in deck.slides
    ]:
        raise OutOfScope("deck is outside the native slide view")
    return deck


def blocks(deck):
    return [{"id": block.id, "section": f"슬라이드 {block.slide}", "text": block.text} for block in deck.blocks]


def stream_chunks(container, name):
    """File offsets of each sector holding the named stream, in stream order."""
    entry = container.direntries[container._find(name)]
    size = container.sector_size

    def chain(table, first):
        result, seen = [], set()
        while first != olefile.ENDOFCHAIN:
            if not 0 <= first < len(table) or first in seen:
                raise ValueError("invalid sector chain")
            result.append(first)
            seen.add(first)
            first = table[first]
        return result

    if entry.size < container.minisectorcutoff:
        if container.minifat is None:
            container.loadminifat()
        mini = container.mini_sector_size
        root = chain(container.fat, container.root.isectStart)
        offsets = []
        for sector in chain(container.minifat, entry.isectStart):
            regular, offset = divmod(sector * mini, size)
            if regular >= len(root):
                raise ValueError("mini sector outside the mini stream")
            offsets.append((root[regular] + 1) * size + offset)
        unit = mini
    else:
        offsets = [(sector + 1) * size for sector in chain(container.fat, entry.isectStart)]
        unit = size
    if len(offsets) * unit < entry.size:
        raise ValueError("stream shorter than its directory size")
    return offsets, unit


def patch_stream(data, patches):
    """Overwrite stream bytes in place; the compound-file layout is unchanged."""
    output = bytearray(data)
    touched = []
    with olefile.OleFileIO(io.BytesIO(data)) as container:
        offsets, unit = stream_chunks(container, DOCUMENT_STREAM)
    for start, content in patches:
        for index, value in enumerate(content):
            sector, offset = divmod(start + index, unit)
            position = offsets[sector] + offset
            if position >= len(output):
                raise ValueError("stream byte outside the file")
            output[position] = value
            touched.append(position)
    return bytes(output), set(touched)


def compare(original, updated):
    """Return a preservation report of the edited binary against its original."""
    return preservation_report(original, updated, read_deck(original), read_deck(updated))


def preservation_report(original, updated, before, after):
    left, right = before.signature(), after.signature()
    return {
        "format": "ppt97",
        "original_sha256": hashlib.sha256(original).hexdigest(),
        "updated_sha256": hashlib.sha256(updated).hexdigest(),
        "same_size": len(original) == len(updated),
        "slides": left["slides"] == right["slides"],
        "hidden": [hidden for _, _, hidden in right["slides"]],
        "structure": left["structure"] == right["structure"],
        "other_streams": left["streams"] == right["streams"] and left["storages"] == right["storages"],
        "changed": [{"id": new.id, "before": old.text, "after": new.text}
                    for old, new in zip(before.blocks, after.blocks) if old.text != new.text],
        "blocks_aligned": [(block.id, block.start, block.length) for block in before.blocks]
                          == [(block.id, block.start, block.length) for block in after.blocks],
    }


def edit_blocks(data, changes, deck=None):
    """Write same-length text replacements and verify everything else is unchanged."""
    deck = deck or read_deck(data)
    if not isinstance(changes, list) or not 1 <= len(changes) <= 1000:
        raise OutOfScope("unsupported change list")
    by_id = {block.id: block for block in deck.blocks}
    expected = {block.id: block.text for block in deck.blocks}
    patches, seen = [], set()
    for change in changes:
        if not isinstance(change, dict) or change.keys() - {"id", "text", "style"} or change.get("style", {}) != {}:
            raise OutOfScope("formatting or extra change fields")
        identity = change.get("id")
        block = by_id.get(identity) if type(identity) is int else None
        text = change.get("text")
        if block is None or block.id in seen or not isinstance(text, str) or len(text) > 20000:
            raise OutOfScope("unknown or repeated block")
        seen.add(block.id)
        if text == block.text:
            continue
        if not block.editable or UNSUPPORTED_TEXT.search(text):
            raise OutOfScope("block or replacement contains unsupported text or fields")
        try:
            encoded = text.encode("utf-16-le" if block.wide else "latin-1")
        except UnicodeEncodeError as error:
            raise OutOfScope("replacement does not fit the text encoding") from error
        if len(encoded) != block.length:
            raise OutOfScope("replacement changes the text length")
        patches.append((block.start, encoded))
        expected[block.id] = text
    if not patches:
        raise OutOfScope("no text change")
    try:
        updated, touched = patch_stream(data, patches)
    except (OSError, ValueError, IndexError, KeyError) as error:
        raise ValueError("PPT 저장본을 만들 수 없어 저장하지 않았습니다. 원본은 그대로 유지됩니다.") from error
    changed = {index for index, (left, right) in enumerate(zip(data, updated)) if left != right}
    try:
        reopened = read_deck(updated)
        report = preservation_report(data, updated, deck, reopened)
    except OutOfScope as error:
        raise ValueError("PPT 저장본을 다시 읽을 수 없어 저장하지 않았습니다. 원본은 그대로 유지됩니다.") from error
    # Only bytes of the edited paragraphs may differ anywhere in the file.
    if (len(updated) != len(data) or not changed <= touched or
            not all(report[key] for key in ("same_size", "slides", "structure", "other_streams", "blocks_aligned")) or
            reopened.stream != apply(deck.stream, patches) or
            {block.id: block.text for block in reopened.blocks} != expected):
        raise ValueError("PPT 저장본의 보존 검사가 실패해 저장하지 않았습니다. 원본은 그대로 유지됩니다.")
    return updated


def apply(stream, patches):
    result = bytearray(stream)
    for start, content in patches:
        result[start:start + len(content)] = content
    return result


def remap_changes(deck, changes, converted_blocks):
    """Translate native block IDs to the converted working copy for the existing path."""
    if not isinstance(changes, list):
        return changes
    native = {block.id: block for block in deck.blocks}
    occurrences = {}
    for block in deck.blocks:
        key = f"슬라이드 {block.slide}", block.text
        occurrences[key] = occurrences.get(key, 0) + 1
    candidates = {}
    for identity, section, text in converted_blocks:
        candidates.setdefault((section, text), []).append(identity)
    result = []
    for change in changes:
        if not isinstance(change, dict) or type(change.get("id")) is not int or change["id"] not in native:
            raise ValueError("단락 번호를 확인하세요.")
        block = native[change["id"]]
        key = f"슬라이드 {block.slide}", block.text
        matches = candidates.get(key, [])
        if len(matches) != 1 or occurrences[key] != 1:
            raise ValueError("PPT 단락을 변환한 편집본에서 찾을 수 없어 저장하지 않았습니다. 원본은 그대로 유지됩니다.")
        result.append(dict(change, id=matches[0]))
    return result


def _visible_lines(deck, replacements):
    slides = [[] for _ in deck.slides]
    for block in deck.blocks:
        text = replacements.get(block.id, block.text)
        lines = (line.strip() for line in text.split("\n"))
        slides[block.slide - 1].extend(filter(None, lines))
    return [tuple(lines) for lines in slides]


def verify_fallback_save(updated, deck, changes):
    """Require the exported binary to reopen in the viewer and text editor."""
    error_message = ("PPT 변환 저장본의 슬라이드와 편집값을 확인할 수 없어 저장하지 않았습니다. "
                     "원본은 그대로 유지됩니다.")
    try:
        reopened = read_deck(updated)
    except OutOfScope as error:
        raise ValueError(error_message) from error
    replacements = {change["id"]: change["text"] for change in changes}
    expected = _visible_lines(deck, replacements)
    if ([slide.hidden for slide in deck.view_slides] != [slide.hidden for slide in reopened.view_slides] or
            [slide.lines for slide in deck.view_slides] != _visible_lines(deck, {}) or
            [slide.lines for slide in reopened.view_slides] != expected or _visible_lines(reopened, {}) != expected):
        raise ValueError(error_message)
