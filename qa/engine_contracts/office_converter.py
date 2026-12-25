"""LibreOffice converter cases shared by the real child process and a product double.

Product checks replace the ``soffice --convert-to`` child with ``OfficeConverterDouble``.
The double keeps the OOXML source of each legacy or ODF copy it writes, so converting
that copy back returns the same OOXML. PDF output has the page count and size of the
source with one digest-coloured rectangle per page, so a changed revision changes its frame.
It carries no text and no layout. The isolated contract in ``office_regressions`` runs the
same conversion cases against the real LibreOffice child and checks real rendering.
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
from qa.vm.word97_fixture import synthetic_doc

SYNTHETIC_SOFFICE = "synthetic-soffice"
OOXML = {"docx": ("doc",), "pptx": ("ppt", "odp"), "xlsx": ("xls", "ods")}
PAGED = ("doc", "docx", "pptx")
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WORD_SETTINGS = "word/settings.xml"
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
    if target == "doc":
        # GitDoc reads the Word 97 FIB and the table stream before it accepts a DOC.
        return synthetic_doc([token.decode()])
    if target in OLE_STREAMS:
        return cfb({"Current User": token, OLE_STREAMS[target]: token})
    return odf_package(target, token)


def with_word_settings(data):
    """Writer exports a settings part with every document, and GitDoc stores tracking there."""
    from lxml import etree
    from editing import OPC_REL, OPC_TYPE, open_package, parse_part, rewrite_package

    types_name, rels_name = "[Content_Types].xml", "word/_rels/document.xml.rels"
    with open_package(data) as package:
        if WORD_SETTINGS in package.namelist():
            return data
        types, rels = parse_part(package, types_name), parse_part(package, rels_name)
        etree.SubElement(types, OPC_TYPE + "Override", PartName="/" + WORD_SETTINGS,
                         ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml")
        etree.SubElement(rels, OPC_REL + "Relationship", Id="rIdGitDocSettings", Target="settings.xml",
                         Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings")
        return rewrite_package(package, {types_name: types, rels_name: rels},
                               additions={WORD_SETTINGS: etree.Element(WORD_NS + "settings")})


def page_sizes(extension, data, options):
    """Page numbers and sizes in points. A Word source is always one A4 page in the double."""
    if extension != "pptx":
        return [(1, (595, 842))]
    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    size = deck.slide_width / 12700, deck.slide_height / 12700
    hidden = options.get("ExportHiddenSlides", {}).get("value") == "true"
    pages = [(number, size) for number, slide in enumerate(deck.slides, 1)
             if hidden or slide._element.get("show") not in ("0", "false")]
    if selected := options.get("PageRange", {}).get("value"):
        pages = [page for page in pages if str(page[0]) == selected]
    return pages


def pdf_copy(extension, data, options):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    for number, (width, height) in page_sizes(extension, data, options):
        page = writer.add_blank_page(width, height)
        red, green, blue = (value / 255 for value in hashlib.sha256(f"{digest(data)}:{number}".encode()).digest()[:3])
        stream = DecodedStreamObject()
        stream.set_data(f"{red:.4f} {green:.4f} {blue:.4f} rg 36 36 {width / 2:.2f} {height / 2:.2f} re f".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def docx_fixture(text):
    from lxml import etree
    from blank_documents import blank_bytes
    from editing import WORD_PART, open_package, parse_part, rewrite_package

    data = blank_bytes("docx")
    if not text:
        return data
    with open_package(data) as package:
        root = parse_part(package, WORD_PART)
        paragraph = root.find(f"{WORD_NS}body/{WORD_NS}p")
        etree.SubElement(etree.SubElement(paragraph, WORD_NS + "r"), WORD_NS + "t").text = text
        return rewrite_package(package, {WORD_PART: root})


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


def docx_content(data):
    from editing import WORD_PART, open_package, parse_part

    with open_package(data) as package:
        root = parse_part(package, WORD_PART)
    paragraphs = ("".join(node.text or "" for node in paragraph.iter(WORD_NS + "t"))
                  for paragraph in root.iter(WORD_NS + "p"))
    return [text for text in paragraphs if text]


def corrupt_ppt_fixture(text):
    """A PowerPoint compound file whose streams hold no presentation records.

    LibreOffice can import plain text named .ppt as a text document. The stream names
    keep this input on the PowerPoint import filter, which finds no document to load.
    """
    data = text.encode() + b"\n"
    return cfb({"Current User": data, OLE_STREAMS["ppt"]: data})


FIXTURES = {"docx": docx_fixture, "pptx": pptx_fixture, "xlsx": xlsx_fixture, "invalid": corrupt_ppt_fixture}
READERS = {"docx": docx_content, "pptx": pptx_content, "xlsx": xlsx_content}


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

    def convert(self, extension, target, data, options):
        if target == "pdf":
            if extension == "doc":
                # Like an import failure, an unrecorded DOC leaves no output.
                recorded = self.copies.get(digest(data))
                return pdf_copy("docx", recorded[1], options) if recorded else None
            return pdf_copy(extension, data, options)
        if target in OOXML.get(extension, ()):
            if target == "doc":
                data = with_word_settings(data)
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
        options = {}
        if target == "pdf":
            filter_name, _, properties = filter_name.partition(":")
            options = json.loads(properties) if properties else {}
            expected_filter = preview.OFFICE_FILTERS.get(extension)
            modelled = extension in PAGED
        else:
            expected_filter = conversion.OFFICE_FORMATS.get(extension, {}).get(target)
            modelled = target in OOXML.get(extension, ()) or extension in OOXML.get(target, ())
        if command != SYNTHETIC_SOFFICE or not modelled or (filter_name and filter_name != expected_filter):
            self.unsupported.append(call)
            raise PreviewError("문서 미리보기를 생성할 수 없습니다. 원본 파일을 확인하세요.")
        output = self.convert(extension, target, source.read_bytes(), options)
        if output is not None:
            (outdir / f"{source.stem}.{target}").write_bytes(output)
        # Without a recorded source the double behaves like LibreOffice on input it
        # cannot import: the process ends and no target file exists.
        return b""


@contextmanager
def word_page_double():
    """Replace Word page composition with source paragraphs and one digest-coloured frame.

    Real pagination, glyph boxes, table cells and pixels belong to the isolated regressions.
    """
    from PIL import Image
    from desktop.paged_editor import PagedEditor, doc_navigation_blocks, docx_navigation_blocks
    from editing import editable_office_blocks

    def render(editor, data, number, **_):
        if editor.extension == "doc":
            blocks = [block for block in doc_navigation_blocks(data) if block["text"].strip()]
        elif editor.extension == "docx":
            blocks = docx_navigation_blocks(data)
        elif editor.extension == "docm":
            blocks = editable_office_blocks("docm", data)
        else:
            raise AssertionError(f"The Word page double does not model {editor.extension}")
        key = digest(data)
        image = Path(editor.directory.name) / f"double-{key}.png"
        if not image.is_file():
            Image.new("RGB", (17, 24), "#" + key[:6]).save(image)
        editor.current_source, editor.current_key = data, key
        editor.current_page, editor.page_count = 1, 1
        editor.page_objects, editor.locations = blocks, [blocks]
        return {"page": 1, "count": 1, "width": 595, "height": 842, "image": str(image), "objects": blocks,
                "tables": [], "shapes": [], "edit_digest": key}

    with patch.object(PagedEditor, "render", render):
        yield


@contextmanager
def preview_cache(folder):
    """Keep PDFs written by the double out of the cache shared with other checks."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        for module in ("preview", "desktop.bridge", "desktop.presentation"):
            stack.enter_context(patch(f"{module}.CACHE", folder))
        yield folder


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
