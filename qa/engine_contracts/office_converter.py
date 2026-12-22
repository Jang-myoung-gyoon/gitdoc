"""LibreOffice converter cases shared by the real child process and a product double.

Product checks replace the ``soffice --convert-to`` child with ``OfficeConverterDouble``.
The double keeps the OOXML source of each legacy or ODF copy it writes, so converting
that copy back returns the same OOXML. The isolated contract in ``office_regressions``
runs the same cases against the real LibreOffice child.
"""

import hashlib
import io
import json
import struct
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import conversion, preview
from gitdoc.adapters.documents.external_tools import PreviewError

SYNTHETIC_SOFFICE = "synthetic-soffice"
OOXML = {"pptx": ("ppt", "odp"), "xlsx": ("xls", "ods")}
OLE_STREAMS = {"ppt": "PowerPoint Document", "xls": "Workbook"}
ODF_BODIES = {"odp": "presentation", "ods": "spreadsheet"}
ODF_MIMETYPES = {"odp": b"application/vnd.oasis.opendocument.presentation",
                 "ods": b"application/vnd.oasis.opendocument.spreadsheet"}
OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
MARKER = b"GitDoc LibreOffice converter double "
FREE, END, FATSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
OLE = bytes.fromhex("d0cf11e0a1b11ae1")


def load_contract():
    spec = json.loads(Path(__file__).with_name("office-converter-v1.json").read_text(encoding="utf-8"))
    if spec["contract"] != "office-converter" or spec["version"] != 1:
        raise ValueError("Unsupported office converter contract")
    return spec


def digest(data):
    return hashlib.sha256(data).hexdigest()


def cfb(streams):
    """A minimal version 3 compound file whose streams all fit in the mini stream."""
    mini_stream, minifat, starts = bytearray(), [], {}
    for name, data in streams.items():
        if len(data) >= 4096:
            raise ValueError("The synthetic compound file keeps small streams only")
        count = (len(data) + 63) // 64
        starts[name] = len(minifat) if count else END
        minifat += [len(minifat) + index + 1 for index in range(count - 1)] + ([END] if count else [])
        mini_stream += data.ljust(count * 64, b"\0")
    names = list(streams)

    def sectors(length):
        return (length + 511) // 512

    payloads = [("dir", 128 * (1 + len(names))), ("minifat", 4 * len(minifat)), ("root", len(mini_stream))]
    used = sum(sectors(length) for _, length in payloads)
    fat_count = 1
    while fat_count * 128 < fat_count + used:
        fat_count += 1
    fat, first = [FATSECT] * fat_count, {}
    for key, length in payloads:
        count = sectors(length)
        first[key] = len(fat) if count else END
        fat += [len(fat) + index + 1 for index in range(count - 1)] + ([END] if count else [])
    fat += [FREE] * (fat_count * 128 - len(fat))

    def entry(name, kind, start, size, child=FREE, right=FREE):
        encoded = name.encode("utf-16-le") + b"\0\0"
        return (encoded.ljust(64, b"\0") + struct.pack("<HBBIII", len(encoded), kind, 1, FREE, right, child)
                + bytes(36) + struct.pack("<IQ", start, size))

    directory = entry("Root Entry", 5, first["root"], len(mini_stream), child=1 if names else FREE)
    for index, name in enumerate(names):
        directory += entry(name, 2, starts[name], len(streams[name]),
                           right=index + 2 if index + 1 < len(names) else FREE)
    empty = bytes(64) + struct.pack("<HBBIII", 0, 0, 0, FREE, FREE, FREE) + bytes(48)
    directory += empty * (-len(directory) // 128 % 4)
    content = {"dir": bytes(directory), "minifat": struct.pack(f"<{len(minifat)}I", *minifat),
               "root": bytes(mini_stream)}
    header = (OLE + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6)
              + struct.pack("<9I", 0, fat_count, first["dir"], 0, 4096, first["minifat"],
                            sectors(4 * len(minifat)), END, 0)
              + struct.pack("<109I", *(list(range(fat_count)) + [FREE] * (109 - fat_count))))
    body = struct.pack(f"<{len(fat)}I", *fat)
    for key, length in payloads:
        body += content[key].ljust(sectors(length) * 512, b"\xff" if key == "minifat" else b"\0")
    return header + body


def odf_package(extension, token):
    output = io.BytesIO()
    stamp = (1980, 1, 1, 0, 0, 0)
    with ZipFile(output, "w") as package:
        # ODF requires an uncompressed mimetype as the first member.
        package.writestr(ZipInfo("mimetype", stamp), ODF_MIMETYPES[extension])
        body = ODF_BODIES[extension]
        content = (f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document-content xmlns:office="{OFFICE_NS}" '
                   f'office:version="1.3"><office:body><office:{body}/></office:body></office:document-content>')
        for name, data in (("content.xml", content.encode()), ("gitdoc-office-double.txt", token)):
            info = ZipInfo(name, stamp)
            info.compress_type = ZIP_DEFLATED
            package.writestr(info, data)
    return output.getvalue()


def copy_of(target, source_extension, data):
    """A legacy or ODF container that passes matches_format and names its OOXML source."""
    token = MARKER + f"{source_extension} {digest(data)}".encode()
    if target in OLE_STREAMS:
        return cfb({"Current User": token, OLE_STREAMS[target]: token})
    return odf_package(target, token)


def pptx_fixture(text):
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    if text:
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = text
    output = io.BytesIO()
    deck.save(output)
    return output.getvalue()


def xlsx_fixture(text):
    from office_oxide import XlsxWriter

    workbook = XlsxWriter()
    sheet = workbook.add_sheet("Sheet1")
    if text:
        workbook.set_cell(sheet, 0, 0, text)
    return workbook.to_bytes()


def pptx_content(data):
    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    return [shape.text_frame.text for slide in deck.slides for shape in slide.shapes
            if shape.has_text_frame and shape.text_frame.text]


def xlsx_content(data):
    from workbook import read_workbook

    return {sheet["name"]: {address: cell[0] for address, cell in sheet["cells"].items()}
            for sheet in read_workbook("xlsx", data)}


FIXTURES = {"pptx": pptx_fixture, "xlsx": xlsx_fixture, "invalid": lambda text: text.encode() + b"\n"}
READERS = {"pptx": pptx_content, "xlsx": xlsx_content}


@dataclass(frozen=True)
class ConverterCall:
    command: str
    source: str
    target: str
    filter: str
    recalculate: bool


class OfficeConverterDouble:
    """Stand-in for ``run_office_converter`` that never starts a process."""

    def __init__(self, *, lossy=False):
        self.lossy = lossy
        self.copies = {}
        self.calls = []
        self.unsupported = []
        self.discoveries = 0

    def convert(self, extension, target, data):
        if target in OOXML.get(extension, ()):
            copy = copy_of(target, extension, data)
            self.copies[digest(copy)] = (extension, data)
            return copy
        recorded = self.copies.get(digest(data))
        if recorded and recorded[0] == target:
            return FIXTURES[target]("") if self.lossy else recorded[1]
        return None

    def run_office_converter(self, command, args, profile, cwd, env=None, *, timeout=None):
        args = [str(arg) for arg in args]
        target, _, filter_name = args[args.index("--convert-to") + 1].partition(":")
        outdir, source = Path(args[args.index("--outdir") + 1]), Path(args[-1])
        extension = source.suffix[1:]
        settings = Path(profile) / "user" / "registrymodifications.xcu"
        recalculate = settings.is_file() and "OOXMLRecalcMode" in settings.read_text(encoding="utf-8")
        call = ConverterCall(str(command), extension, target, filter_name, recalculate)
        self.calls.append(call)
        expected_filter = conversion.OFFICE_FORMATS.get(extension, {}).get(target)
        modelled = target in OOXML.get(extension, ()) or extension in OOXML.get(target, ())
        if command != SYNTHETIC_SOFFICE or not modelled or (filter_name and filter_name != expected_filter):
            self.unsupported.append(call)
            raise PreviewError("문서 미리보기를 생성할 수 없습니다. 원본 파일을 확인하세요.")
        output = self.convert(extension, target, source.read_bytes())
        if output is not None:
            (outdir / f"{source.stem}.{target}").write_bytes(output)
        # Without a recorded source the double behaves like LibreOffice on input it
        # cannot import: the process ends and no target file exists.
        return b""


@contextmanager
def office_converter_double(*, lossy=False):
    """Route LibreOffice discovery and conversion to the double for product checks."""
    double = OfficeConverterDouble(lossy=lossy)
    real_executable = preview.executable

    def executable(name, env_name, alternative):
        if name == "soffice":
            double.discoveries += 1
            return SYNTHETIC_SOFFICE
        return real_executable(name, env_name, alternative)

    with ExitStack() as stack:
        for module in (conversion, preview):
            stack.enter_context(patch.object(module, "executable", executable))
            stack.enter_context(patch.object(module, "run_office_converter", double.run_office_converter))
        yield double


def observe(case):
    """Run one contract case through whichever converter is active."""
    from extract import matches_format

    data = FIXTURES[case["fixture"]](case["text"])
    formats = []
    try:
        for source, target in case["steps"]:
            data = conversion.convert_format(source, target, data)
            formats.append(matches_format(target, data))
    except PreviewError:
        return {"id": case["id"], "outcome": "preview_error"}
    final = case["steps"][-1][1]
    return {"id": case["id"], "outcome": "ok", "formats": formats, "content": READERS[final](data)}


def expected(case):
    return {"id": case["id"], **case["expect"]}


def mismatches(cases):
    return [case["id"] for case in cases if observe(case) != expected(case)]
