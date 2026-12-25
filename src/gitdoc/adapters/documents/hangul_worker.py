"""Private transport for the macOS native Hangul canvas."""

import ctypes
import json
import os
import select
import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import monotonic
from zipfile import ZipFile

import olefile

from desktop.editor_fonts import single_face
from font_policy import editor_font_files, font_directories

DOCUMENT_LIMIT = 24 * 1024 * 1024
PIXEL_LIMIT = 4 * 1024 * 1024
UNPACKED_LIMIT = 96 * 1024 * 1024
WORKER_FOOTPRINT_LIMIT = 768 * 1024 * 1024
REQUEST_TIMEOUT = 8
# HWP 5 FileHeader properties for passwords, distribution, DRM and certificates.
HWP_READ_ONLY = sum(1 << bit for bit in (1, 2, 4, 7, 8, 9, 10))


@dataclass(frozen=True, eq=False)
class ResidentEdit:
    op: str
    identity: int
    text: str
    first: int
    last: int
    value: str | int

    def apply(self, worker, *, defer_export):
        params = ({"insert": self.value} if self.op == "text"
                  else {"family": self.value} if self.op == "font"
                  else {"property": self.op, "value": self.value})
        op = self.op if self.op in ("text", "font") else "format"
        return worker.edit(op, self.identity, self.text, self.first, self.last,
                           defer_export=defer_export, **params)

    @property
    def address(self):
        return self.identity >> 32, (self.identity & 0xffffffff) - 1

    @property
    def edited_text(self):
        return self.text[:self.first] + self.value + self.text[self.last:]


@dataclass(frozen=True, eq=False)
class ResidentRevision:
    """An immutable edit journal rooted in an existing package."""

    source: bytes
    source_key: str
    key: str
    edits: tuple[ResidentEdit, ...]
    texts: dict
    blank: frozenset


def native_body_text(text, *, existing_breaks=True):
    return len(text) <= 20_000 and all(
        (existing_breaks and char == "\n")
        or (ord(char) >= 32 and not 127 <= ord(char) <= 159
            and char not in "\u2028\u2029\ufffc\ufffe\uffff")
        for char in text
    )


def native_preserves_breaks(original, first, last, inserted, *, inferred=False):
    if not 0 <= first <= last <= len(original):
        return False
    if "\n" in original and inserted and first == last:
        # A maximal common prefix can move an insertion across repeated glyphs.
        if inferred and first > 0 and original[first - 1] == inserted[-1]:
            return False
    return (
        native_body_text(original) and native_body_text(inserted, existing_breaks=False)
        and "\n" not in original[first:last]
    )


class ProcessUsage(ctypes.Structure):
    """Darwin RUSAGE_INFO_V0."""
    _fields_ = [
        ("uuid", ctypes.c_ubyte * 16),
        *((field, ctypes.c_uint64) for field in (
            "user_time", "system_time", "idle_wakeups", "interrupt_wakeups", "pageins",
            "wired_size", "resident_size", "physical_footprint", "start_time", "exit_time",
        )),
    ]


def supported_source(extension, data):
    if len(data) > DOCUMENT_LIMIT:
        return False
    if extension == "hwp":
        with olefile.OleFileIO(BytesIO(data)) as package:
            header = package.openstream("FileHeader").read(40)
            if len(header) != 40:
                return False
            flags = int.from_bytes(header[36:40], "little")
            if flags & HWP_READ_ONLY:
                return False
            compressed = flags & 1
            entries = package.listdir()
            if len(entries) > 2048:
                return False
            remaining = UNPACKED_LIMIT
            for path in entries:
                if compressed and (path == ["DocInfo"] or path[0] in ("BodyText", "ViewText", "BinData")):
                    payload = package.openstream(path).read()
                    try:
                        inflate = zlib.decompressobj(-zlib.MAX_WBITS)
                        length = len(inflate.decompress(payload, remaining + 1))
                    except zlib.error:
                        # Some BinData records are individually stored without compression.
                        if path[0] != "BinData":
                            return False
                        length = len(payload)
                else:
                    length = package.get_size(path)
                remaining -= length
                if remaining <= 0:
                    return False
            return True
    with ZipFile(BytesIO(data)) as package:
        entries = package.infolist()
        return (len(entries) <= 2048
                and sum(entry.file_size for entry in entries) <= UNPACKED_LIMIT
                and not any("signature" in entry.filename.lower() or entry.flag_bits & 1
                            for entry in entries))


class NativeHangul:
    def __init__(self, executable):
        self.measure = ctypes.CDLL(None).proc_pid_rusage
        self.measure.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ProcessUsage))
        self.measure.restype = ctypes.c_int
        self.process = subprocess.Popen(
            [executable, *map(str, font_directories())], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            bufsize=0, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"),
        )
        self.input = self.process.stdin.fileno()
        self.output = self.process.stdout.fileno()
        os.set_blocking(self.input, False)
        os.set_blocking(self.output, False)
        self.revision = 0
        self.digest = None
        self.resident_protocol = False
        self.paragraph_break = False
        # Per-session request counts; "open" is a full reload of the document bytes.
        self.calls = {}
        self.last_edit = None
        self.raster_base = None

    def alive(self):
        return self.process.poll() is None

    def close(self):
        if self.alive():
            self.process.terminate()
            try:
                self.process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()

    def request(self, op, data=b"", *, expected=None, **params):
        deadline = monotonic() + REQUEST_TIMEOUT

        usage = ProcessUsage()

        def check_memory():
            if (self.measure(self.process.pid, 0, ctypes.byref(usage)) == 0
                    and usage.physical_footprint > WORKER_FOOTPRINT_LIMIT):
                raise ValueError("native worker exceeded its physical memory budget")

        def ready(read, write):
            while (timeout := deadline - monotonic()) > 0:
                readable, writable, _ = select.select(read, write, [], min(timeout, .05))
                if readable or writable:
                    return
                check_memory()
            raise TimeoutError("native worker timed out")

        def send(payload):
            pending = memoryview(payload)
            while pending:
                ready([], [self.input])
                pending = pending[os.write(self.input, pending):]

        def receive(count):
            received = bytearray()
            while len(received) < count:
                ready([self.output], [])
                chunk = os.read(self.output, min(128 * 1024, count - len(received)))
                if not chunk:
                    raise OSError("native worker closed its output")
                received.extend(chunk)
            return received

        message = json.dumps(dict(op=op, revision=self.revision, **params), ensure_ascii=False).encode() + b"\n"
        if len(message) > 128 * 1024 or len(data) > DOCUMENT_LIMIT:
            raise ValueError("native worker input limit")
        send(message)
        send(data)
        meta, source, pixels = struct.unpack("<III", receive(12))
        if not 0 < meta <= 8 * 1024 * 1024 or source > DOCUMENT_LIMIT or pixels > 4 * PIXEL_LIMIT:
            raise ValueError("native worker output limit")
        result = json.loads(receive(meta))
        if result["revision"] != (self.revision if expected is None else expected):
            raise ValueError("native worker revision mismatch")
        source_data, pixel_data = bytes(receive(source)), receive(pixels)
        check_memory()
        if "error" in result:
            raise ValueError(result["error"])
        return result, source_data, pixel_data

    def load(self, extension, data, digest):
        if self.digest == digest:
            return
        if not supported_source(extension, data):
            raise ValueError("source outside native worker limits")
        self.revision += 1
        result, _, _ = self.request("open", data, format=extension, length=len(data))
        self.resident_protocol = result.get("residentProtocol") == 1
        self.paragraph_break = result.get("paragraphBreak") is True
        self.calls["open"] = self.calls.get("open", 0) + 1
        self.digest = digest
        self.raster_base = None

    def saved_pdf(self):
        _, pdf, pixels = self.request("savedPdf")
        if pixels or not pdf.startswith(b"%PDF-"):
            raise ValueError("invalid native Hangul PDF")
        return pdf

    def sizes(self, identity, text, sizes):
        first, last, _ = sizes[0]
        return self.edit("sizes", identity, text, first, last, sizes=sizes)

    def edit(self, op, identity, text, first, last, *, defer_export=False, **params):
        """Apply a command at the next resident revision."""
        next_revision = self.revision + 1
        started = monotonic()
        result, data, _ = self.request(
            op, expected=next_revision, next=next_revision, section=identity >> 32,
            paragraph=(identity & 0xffffffff) - 1, text=text, first=first, last=last,
            deferExport=defer_export, **params,
        )
        self.revision = next_revision
        self.calls[op] = self.calls.get(op, 0) + 1
        self.last_edit = dict(result.get("timings", {}), op=op, roundTripMs=(monotonic() - started) * 1000)
        if defer_export and (data or self.last_edit.get("exports") != 0):
            raise ValueError("resident edit returned a serialized checkpoint")
        return data

    def checkpoint(self, revision):
        """Export only the explicitly requested resident revision."""
        if revision != self.revision:
            raise ValueError("cannot export a stale native revision")
        result, data, pixels = self.request("checkpoint")
        if not data or pixels or result.get("exports") != 1:
            raise ValueError("invalid native checkpoint")
        self.calls["checkpoint"] = self.calls.get("checkpoint", 0) + 1
        return data

    def font(self, identity, text, family, selection):
        return self.edit("font", identity, text, *selection, family=family)

    def format(self, identity, text, prop, value, selection):
        if prop == "font":
            return self.font(identity, text, value, selection)
        return self.edit("format", identity, text, *selection, property=prop, value=value)

    def text(self, identity, original, first, last, insert):
        return self.edit("text", identity, original, first, last, insert=insert)

    def render(self, number, catalog, caret=None, *, passive=False, follow_caret=False, viewport=None,
               reference_layout=False):
        started = monotonic()
        viewport = viewport if isinstance(viewport, dict) else None
        params = {"caret": caret, "followCaret": follow_caret} if caret else {}
        base = self.raster_base
        zoom = viewport.get("zoom") if viewport else None
        if reference_layout:
            params["referenceLayout"] = True
        if (base is not None and viewport and isinstance(viewport.get("bounds"), list)
                and base[1:3] == (number, zoom) and not passive and not catalog and not reference_layout):
            params["patch"] = {"baseRevision": base[0], "viewport": viewport["bounds"]}
        result, xml, pixels = self.request("render", page=number - 1, catalog=catalog, passive=passive, **params)
        kind = "passive_render" if passive else "render"
        self.calls[kind] = self.calls.get(kind, 0) + 1
        result.setdefault("timings", {})["roundTripMs"] = (monotonic() - started) * 1000
        if follow_caret and "caretPage" in result:
            number = result["caretPage"] + 1
        if patch := result.get("patch"):
            try:
                pixels = self.apply_patch(result, patch, pixels, base, number, zoom)
            except (KeyError, TypeError, ValueError):
                # A mismatched base or zoom recovers with a complete frame.
                self.raster_base = None
                return self.render(number, catalog, caret, passive=passive, follow_caret=follow_caret,
                                   viewport=viewport)
        self.validate_frame(result, pixels, number)
        if not passive:
            self.raster_base = (result["revision"], result["geometry"]["page"] + 1, zoom,
                                result["width"], result["height"], pixels)
        return result, xml, pixels

    @staticmethod
    def apply_patch(frame, patch, pixels, base, page, zoom):
        width, height = frame["width"], frame["height"]
        x, y, w, h = (patch[key] for key in ("x", "y", "width", "height"))
        if (base is None or base[:5] != (patch["baseRevision"], page, zoom, width, height)
                or patch["baseRevision"] + 1 != frame["revision"]
                or not all(type(v) is int for v in (x, y, w, h))
                or not (0 <= x < x + w <= width and 0 <= y < y + h <= height)
                or len(pixels) != 4 * w * h):
            raise ValueError("native worker raster patch base or dimensions changed")
        page_pixels = bytearray(base[5])
        for row in range(h):
            offset = 4 * ((y + row) * width + x)
            page_pixels[offset:offset + 4 * w] = pixels[4 * row * w:4 * (row + 1) * w]
        return page_pixels

    def render_draft(self, number, generation, identity, original, first, last, insert,
                     selection, focus, composition, follow_caret):
        started = monotonic()
        result, source, pixels = self.request(
            "renderDraft", page=number - 1, generation=generation,
            section=identity >> 32, paragraph=(identity & 0xffffffff) - 1,
            text=original, first=first, last=last, insert=insert,
            selection=selection, focus=focus, composition=composition, followCaret=follow_caret,
        )
        self.calls["renderDraft"] = self.calls.get("renderDraft", 0) + 1
        if result.get("generation") != generation or source:
            raise ValueError("native worker draft frame mismatch")
        if result.get("rejected"):
            if pixels:
                raise ValueError("native worker returned pixels for rejected draft")
            return None
        result["timings"]["roundTripMs"] = (monotonic() - started) * 1000
        if follow_caret:
            number = result["focus"]["page"] + 1
        self.validate_frame(result, pixels, number)
        return result, pixels

    @staticmethod
    def validate_frame(result, pixels, number):
        geometry = result["geometry"]
        width, height = result["width"], result["height"]
        page, count = geometry["page"], geometry["pageCount"]
        if (geometry["schemaVersion"] != 1 or not 0 <= page < count <= 128
                or page != min(number, count) - 1 or page != geometry["placement"]["pageIndex"]
                or ("caretPage" in result and result["caretPage"] != page)
                or not (1 <= width <= 4096 and 1 <= height <= 4096)
                or not (1 <= width * height <= PIXEL_LIMIT)
                or len(pixels) != width * height * 4):
            raise ValueError("native worker frame mismatch")


def native_body_replacement(original, edited, first, last, inserted, *, inferred):
    return (native_body_text(edited)
            and native_preserves_breaks(original, first, last, inserted, inferred=inferred))


def native_text_replacement(original, edited, replacement=None):
    """Resolve a scalar replacement without shifting an explicit edit among repeated glyphs."""
    if replacement is not None:
        if (not isinstance(replacement, list) or len(replacement) != 2
                or not all(type(offset) is int for offset in replacement)):
            raise ValueError("invalid native text replacement")
        first, last = replacement
        end = len(edited) - (len(original) - last)
        if (not 0 <= first <= last <= len(original) or end < first
                or edited[:first] != original[:first] or edited[end:] != original[last:]):
            raise ValueError("native text replacement does not match draft")
        if original == edited:
            return first, first, ""
        return first, last, edited[first:end]
    first = 0
    limit = min(len(original), len(edited))
    while first < limit and original[first] == edited[first]:
        first += 1
    suffix = 0
    while suffix < limit - first and original[-1 - suffix] == edited[-1 - suffix]:
        suffix += 1
    return first, len(original) - suffix, edited[first:len(edited) - suffix]


def native_frame_rects(rects, width, height):
    return [[left / width, top / height, right / width, bottom / height]
            for left, top, right, bottom in rects]


def hwp_id(section, paragraph):
    return (section << 32) | (paragraph + 1)


def draft_page_frame(frame, raw, revision, draft_generation):
    """Project a worker response as one page with layout-normalized overlays."""
    geometry = frame["geometry"]
    w, h = (geometry["tree"]["bbox"][axis] for axis in ("w", "h"))
    page = geometry["page"] + 1

    def overlay(name):
        value = frame[name]
        if value is not None:
            value = dict(value, rects=native_frame_rects(value["rects"], w, h))
        return value

    caret = frame["focus"]
    focus_rect = native_frame_rects(
        [[caret["x"], caret["y"], caret["x"], caret["y"] + caret["height"]]], w, h,
    )[0] if caret["page"] == page - 1 else None
    damage = frame["damage"]
    damage = ({"from_page": damage["fromPage"] + 1} if "fromPage" in damage
              else {"pages": [index + 1 for index in damage["pages"]]})
    section = geometry["placement"]["section"]
    body = [
        {"id": hwp_id(section, item["paragraph"]),
         "text": item["text"], "fragment": [item["first"], item["last"]],
         "hangul_rows": native_visual_rows(item["rows"], w, h),
         "glyph_boxes": [[index, native_frame_rects([rect], w, h)[0]] for index, rect in item["boxes"]]}
        for item in frame["glyphs"]
    ]
    return {
        "edit_digest": revision, "draft_generation": draft_generation, "page": page,
        "count": geometry["pageCount"], "width": w * .75, "height": h * .75,
        "body": body, "damage": damage,
        "native_frame": {
            "path": str(raw), "revision": revision, "draft_generation": draft_generation,
            "page": page, "worker_revision": frame["revision"], "width": frame["width"],
            "height": frame["height"], "tree_builds": frame["treeBuilds"], "timings": frame["timings"],
            "caret": overlay("caret"), "composition": overlay("composition"),
            "focus": {"page": caret["page"] + 1, "rect": focus_rect},
        },
    }


def native_glyph_lines(glyphs, width, height):
    return [
        [(paragraph["text"][index], [left / width, top / height, right / width, bottom / height])
         for index, (left, top, right, bottom) in paragraph["boxes"]]
        for paragraph in glyphs
    ]


def native_visual_rows(rows, width, height):
    return [[start, y / height, [x / width for x in stops], line_height / height]
            for start, y, stops, line_height in rows]


def native_fonts(objects, glyphs, declared_fonts, width, height, directory):
    by_paragraph = {item["paragraph"]: item for item in glyphs}
    requested = {}
    for item in objects:
        text = item["text"]
        geometry = by_paragraph.get((item["id"] & 0xffffffff) - 1)
        fragment = item.get("hangul_fragment")
        if fragment and geometry is not None:
            first, last = fragment
            if (first, last) == (geometry.get("first"), geometry.get("last")):
                styles = geometry.get("styles", [])
                initial_style = next((span for span in reversed(styles) if span[0] <= first), None)
                geometry = dict(
                    geometry, text=geometry["text"][first:last],
                    rows=[[start - first, *row] for start, *row in geometry["rows"] if start >= first],
                    boxes=[[index - first, box] for index, box in geometry["boxes"] if first <= index < last],
                    baselines=[[index - first, x, y] for index, x, y in geometry["baselines"] if first <= index < last],
                    styles=([[0, *initial_style[1:]]] if initial_style else [])
                    + [[index - first, size, color] for index, size, color in styles if first < index < last],
                )
        if geometry is not None and text != geometry["text"]:
            geometry = None
        declared = declared_fonts(item["id"], text) if declared_fonts else ()
        if declared:
            names = [[index, name] for index, name in enumerate(declared)
                     if index == 0 or name != declared[index - 1]]
            item["font_names"] = names
            spans = {offset: (size, color) for offset, size, color in (geometry or {}).get("styles", [])}
            families = dict(names)
            size, color = item["size"], None
            name = ""
            item["fonts"] = []
            east_asian = any("\uac00" <= char <= "\ud7a3" for char in text)
            for index in sorted(set(spans) | set(families)):
                size, color = spans.get(index, (size, color))
                name = families.get(index, name)
                if name:
                    item["fonts"].append([index, name, size, color])
                    requested[name] = requested.get(name, False) or east_asian
        if geometry is not None:
            item["hangul_rows"] = native_visual_rows(geometry.get("rows", ()), width, height)
            item["glyph_boxes"] = [
                [index, [left / width, top / height, right / width, bottom / height]]
                for index, (left, top, right, bottom) in geometry["boxes"]
            ]
            item["baselines"] = [
                [index, x / width, y / height] for index, x, y in geometry["baselines"]
            ]
    return {name: single_face(source, directory) for name, source in editor_font_files(requested).items()}


def native_worker():
    if sys.platform != "darwin":
        return None
    override = os.environ.get("DOCVERS_NATIVE_HANGUL_WORKER")
    if override is not None:
        path = Path(override)
        return path if path.is_absolute() and path.is_file() else None

    from store import packaged_tool

    return packaged_tool("gitdoc-hangul-native")


def native_editing_required(extension):
    """The macOS desktop app edits HWP/HWPX only in the native worker."""
    return (sys.platform == "darwin" and extension in ("hwp", "hwpx")
            and os.environ.get("DOCVERS_REQUIRE_NATIVE_HANGUL") == "1")


def worker_problem(executable):
    if executable is None:
        return "네이티브 워커(gitdoc-hangul-native)를 찾을 수 없습니다."
    if not os.access(executable, os.X_OK):
        return "네이티브 워커(gitdoc-hangul-native)에 실행 권한이 없습니다."
    return None


def source_problem(extension, data):
    try:
        supported = supported_source(extension, data)
    except Exception:
        # The package readers raise many error types for damaged files.
        supported = False
    return None if supported else (
        "네이티브 워커가 지원하지 않는 문서입니다. 파일 손상, 문서 보호·서명 또는 크기 제한을 확인하세요.")


def native_failure(error):
    if isinstance(error, TimeoutError):
        return "네이티브 워커가 제한 시간 안에 응답하지 않았습니다."
    if isinstance(error, OSError):
        # A closed pipe carries no errno when the worker ends before replying.
        if error.errno is None or isinstance(error, ConnectionError):
            return "네이티브 워커가 예기치 않게 종료되었습니다."
        return "네이티브 워커를 실행할 수 없습니다. 파일이 손상되었을 수 있습니다."
    return "네이티브 워커가 이 문서나 편집을 처리하지 못했습니다."
