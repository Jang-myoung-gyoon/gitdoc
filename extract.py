import io
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import olefile
import xlrd
from defusedxml import DefusedXmlException, ElementTree as xml
from pypdf import PdfReader

from delimited import lines as table_lines, records
from formats import DELIMITED_EXTENSIONS, MACRO_CONTENT_TYPES, ODF_MIMETYPES
import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents.oxide import doc_body_lines
from gitdoc.domain.comparison import comparison_text
from legacy_slides import read_slides, slide_lines
import render_trace

OLE = bytes.fromhex("D0CF11E0A1B11AE1")
HWPX_LINE_BREAK = "{http://www.hancom.co.kr/hwpml/2011/paragraph}lineBreak"
ZIP_MARKERS = {
    "docx": "word/document.xml",
    "pptx": "ppt/presentation.xml",
    "xlsx": "xl/workbook.xml",
    "hwpx": "Contents/content.hpf",
    "docm": "word/document.xml",
    "pptm": "ppt/presentation.xml",
    "xlsm": "xl/workbook.xml",
}


def matches_format(extension, data):
    if extension in DELIMITED_EXTENSIONS:
        has_records = False
        # A blank line is a valid record. Consume all records to detect malformed input later in the file.
        for _ in records(extension, data):
            has_records = True
        return has_records
    if extension == "pdf":
        return b"%PDF-" in data[:1024]
    if data.startswith(OLE):
        with olefile.OleFileIO(io.BytesIO(data)) as container:
            if extension == "hwp":
                return container.exists("FileHeader") and container.openstream("FileHeader").read(32).startswith(b"HWP Document File")
            if extension == "doc":
                return container.exists("WordDocument")
            if extension == "ppt":
                return container.exists("PowerPoint Document")
            if extension == "xls":
                return container.exists("Workbook") or container.exists("Book")
            return extension in ZIP_MARKERS and extension != "hwpx" and container.exists("EncryptedPackage")
    if extension in ZIP_MARKERS or extension in ODF_MIMETYPES:
        with ZipFile(io.BytesIO(data)) as package:
            names = package.namelist()
            if extension in ODF_MIMETYPES:
                if "mimetype" not in names or "content.xml" not in names:
                    return False
                expected = ODF_MIMETYPES[extension]
                return package.getinfo("mimetype").file_size == len(expected) and package.read("mimetype") == expected
            marker = ZIP_MARKERS[extension]
            if marker not in names:
                return False
            if extension not in MACRO_CONTENT_TYPES:
                return True
            try:
                types = read_xml(package, "[Content_Types].xml")
            except (KeyError, xml.ParseError, DefusedXmlException):
                return False
            override = types.find(f"./{{*}}Override[@PartName='/{marker}']")
            default = types.find("./{*}Default[@Extension='xml']")
            media_type = override if override is not None else default
            return media_type is not None and media_type.get("ContentType") == MACRO_CONTENT_TYPES[extension]
    return extension == "xls" and data[:2] in (b"\x09\x00", b"\x09\x02", b"\x09\x04", b"\x09\x08")


class XmlSizeLimit(ValueError):
    """A package XML part is too large to parse."""


def read_xml(package, name):
    if package.getinfo(name).file_size > 16 * 1024 * 1024:
        raise XmlSizeLimit("XML size limit")
    return xml.fromstring(package.read(name))


def paragraph_text(root):
    return ["".join(part.text or "" for part in paragraph.findall(".//{*}t"))
            for paragraph in root.findall(".//{*}p")]


def hwpx_paragraph_lines(root):
    for paragraph in root.findall(".//{*}p"):
        line = []
        for part in paragraph.findall(".//{*}t"):
            line.append(part.text or "")
            for token in part:
                if token.tag == HWPX_LINE_BREAK:
                    yield "".join(line)
                    line.clear()
                # HWPX stores the continuation in the inline element's XML tail.
                line.append(token.tail or "")
        yield "".join(line)


def ordered_parts(package, name, item_kind, attributes):
    root = read_xml(package, name)
    folder, base = posixpath.split(name)
    rel = read_xml(package, posixpath.join(folder, "_rels", base + ".rels"))
    targets = {item.get("Id"): item.get("Target") for item in rel
               if item.get("TargetMode") != "External"}
    for entry in root.findall(".//{*}" + item_kind):
        key = entry.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        target = targets[key]
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        yield tuple(entry.get(attr) for attr in attributes), path


def office_lines(extension, data):
    with ZipFile(io.BytesIO(data)) as package:
        marker = ZIP_MARKERS[extension]
        if extension in ("docx", "docm"):
            yield from paragraph_text(read_xml(package, marker))
        elif extension == "hwpx":
            sections = [name for name in package.namelist()
                        if re.fullmatch(r"Contents/section\d+\.xml", name)]
            for name in sorted(sections, key=lambda item: int(re.search(r"\d+", item).group())):
                yield from hwpx_paragraph_lines(read_xml(package, name))
        elif extension in ("pptx", "pptm"):
            for number, (_, path) in enumerate(ordered_parts(package, marker, "sldId", ()), 1):
                yield f"[슬라이드 {number}]"
                yield from paragraph_text(read_xml(package, path))
        else:
            shared = []
            if "xl/sharedStrings.xml" in package.namelist():
                shared = ["".join(node.itertext()) for node in
                          read_xml(package, "xl/sharedStrings.xml").findall("./{*}si")]
            for (sheet,), path in ordered_parts(package, marker, "sheet", ("name",)):
                for cell in read_xml(package, path).findall(".//{*}c"):
                    value = cell.findtext("{*}v")
                    kind = cell.get("t")
                    if kind == "inlineStr":
                        value = "".join(node.text or "" for node in cell.findall(".//{*}t"))
                    elif kind == "s" and value is not None:
                        value = shared[int(value)]
                    elif kind == "b":
                        value = "TRUE" if value == "1" else "FALSE"
                    formula = cell.findtext("{*}f")
                    if formula:
                        value = f"={formula}" + (f" → {value}" if value else "")
                    if value is not None:
                        yield f"{sheet}!{cell.get('r')}  {value!r}"


ODF_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
ODF_DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"
VERSION_LINE_LIMIT = 10000


class VersionTextLimit(ValueError):
    """Extraction exceeded a version text limit."""


def odt_paragraph_text(paragraph):
    if paragraph.text:
        yield paragraph.text
    for child in paragraph:
        if child.tag == ODF_TEXT + "s":
            count = child.get(ODF_TEXT + "c", "1").strip()
            if not re.fullmatch(r"\+?[0-9]+", count):
                yield " "
            else:
                count = count.removeprefix("+").lstrip("0") or "0"
                # Bound allocation while keeping oversized runs above the comparison limit.
                spaces = min(int(count), 20000) if len(count) <= 5 else 20000
                yield " " * spaces
        elif child.tag == ODF_TEXT + "tab":
            yield "\t"
        elif child.tag == ODF_TEXT + "line-break":
            yield "\n"
        elif child.tag.startswith(ODF_TEXT) and child.tag != ODF_TEXT + "note":
            yield from odt_paragraph_text(child)
        if child.tail:
            yield child.tail


def odt_body_nodes(body, *, body_only):
    # Stored deletions belong to the revision history.
    excluded = {ODF_TEXT + "tracked-changes"}
    if body_only:
        # Annotations and notes have independent paragraphs anchored to the body.
        excluded.update((ODF_OFFICE + "annotation", ODF_TEXT + "note"))
    pending = [body]
    while pending:
        node = pending.pop()
        if node.tag in excluded or (body_only and node.tag.startswith(ODF_DRAW)):
            continue
        yield node
        pending.extend(reversed(node))


def odf_lines(data, *, native_text=False, body_only=False):
    with ZipFile(io.BytesIO(data)) as package:
        if body_only and package.namelist().count("content.xml") > 1:
            raise ValueError("Duplicate ODT content.xml")
        try:
            content = read_xml(package, "content.xml")
        except XmlSizeLimit as error:
            if body_only:
                raise VersionTextLimit from error
            raise
        if native_text:
            text_tag = ODF_OFFICE + "text"
            if content.tag != ODF_OFFICE + "document-content":
                raise ValueError("Invalid ODT content root")
            if body_only:
                bodies = content.findall(ODF_OFFICE + "body")
                if len(bodies) != 1 or len(bodies[0]) != 1 or bodies[0][0].tag != text_tag:
                    raise ValueError("ODT requires a single text body")
                content = bodies[0][0]
            else:
                content = content.find(f"{ODF_OFFICE}body/{text_tag}")
                if content is None:
                    raise ValueError("ODT text body is missing")
        paragraphs = (ODF_TEXT + "p", ODF_TEXT + "h")
        paragraph_limit = VERSION_LINE_LIMIT if body_only else 200000
        nodes = odt_body_nodes(content, body_only=body_only) if native_text else content.iter()
        for node in nodes:
            if node.tag not in paragraphs:
                continue
            if not native_text:
                yield "".join(node.itertext())
                continue
            yield bounded_odt_paragraph(node, paragraph_limit, version_limit=body_only)


def bounded_odt_paragraph(node, limit=200000, *, version_limit=False):
    """Join one ODT paragraph; version comparison reports the size limit as VersionTextLimit."""
    pieces = []
    size = 0
    for value in odt_paragraph_text(node):
        size += len(value)
        if size > limit:
            if version_limit:
                raise VersionTextLimit
            raise ValueError("ODT paragraph exceeds extraction limit")
        pieces.append(value)
    return "".join(pieces)


ODF = "{{urn:oasis:names:tc:opendocument:xmlns:{}:1.0}}"
ODF_DRAW, ODF_PRESENTATION, ODF_STYLE, ODF_OFFICE, ODF_TABLE = map(
    ODF.format, ("drawing", "presentation", "style", "office", "table"))
ODT_BODY_INLINE = {ODF_TEXT + name for name in ("span", "s", "tab", "line-break")}


def odt_body_paragraphs(data):
    """Read plain Writer body paragraphs, or return None for the page preview path."""
    try:
        with ZipFile(io.BytesIO(data)) as package:
            content = read_xml(package, "content.xml")
        body = content.find(f"./{ODF_OFFICE}body/{ODF_OFFICE}text")
        if content.tag != ODF_OFFICE + "document-content" or body is None or len(body) > 2500:
            return None

        result = []
        size = 0
        for paragraph in body:
            if paragraph.tag != ODF_TEXT + "p" or any(
                child.tag not in ODT_BODY_INLINE for child in paragraph.iter() if child is not paragraph
            ):
                return None
            value = bounded_odt_paragraph(paragraph)
            size += len(value)
            if size > 500000:
                return None
            result.append(value)
        return result
    except (BadZipFile, DefusedXmlException, KeyError, RecursionError, ValueError, xml.ParseError):
        return None


ODP_HIDDEN_MARKER = "[숨김 슬라이드]"
ODP_PARAGRAPHS = (ODF_TEXT + "p", ODF_TEXT + "h")
ODP_LISTS = (ODF_TEXT + "list", ODF_TEXT + "list-item", ODF_TEXT + "list-header")
# Embedded objects, tables, controls and comments need the existing conversion path.
ODP_UNSUPPORTED = {ODF_DRAW + name for name in (
    "object", "object-ole", "plugin", "applet", "floating-frame", "control")} | {ODF_OFFICE + "annotation"}


class UnsupportedOdp(ValueError):
    """The ODP is outside the native reading scope; callers keep the existing path."""


def odp_paragraph(paragraph):
    for node in paragraph.iter():
        if not node.tag.startswith(ODF_TEXT) or node.tag == ODF_TEXT + "note":
            raise UnsupportedOdp("슬라이드 문단에 텍스트 밖의 개체가 있습니다.")
    text = "".join(odt_paragraph_text(paragraph))
    if len(text) > 200000:
        raise UnsupportedOdp("슬라이드 문단이 판독 한도를 초과했습니다.")
    return text


def odp_page_paragraphs(node, paragraphs, in_text):
    for child in node:
        tag = child.tag
        if tag == ODF_PRESENTATION + "notes":
            continue
        if tag.startswith(ODF_TABLE) or tag in ODP_UNSUPPORTED or tag == ODF_OFFICE + "forms" and len(child):
            raise UnsupportedOdp("표·개체·양식이 포함된 슬라이드입니다.")
        if tag in ODP_PARAGRAPHS:
            if not in_text:
                raise UnsupportedOdp("텍스트 상자 밖에 문단이 있습니다.")
            paragraphs.append(odp_paragraph(child))
        elif tag in ODP_LISTS:
            if not in_text:
                raise UnsupportedOdp("텍스트 상자 밖에 목록이 있습니다.")
            odp_page_paragraphs(child, paragraphs, True)
        elif tag in (ODF_DRAW + "text-box", ODF_DRAW + "custom-shape"):
            count = len(paragraphs)
            odp_page_paragraphs(child, paragraphs, True)
            if tag == ODF_DRAW + "text-box" and len(paragraphs) == count:
                # An empty text box is one empty caret target, like an empty PPTX text body.
                paragraphs.append("")
        elif tag.startswith(ODF_TEXT):
            raise UnsupportedOdp("지원하지 않는 텍스트 구조입니다.")
        else:
            odp_page_paragraphs(child, paragraphs, False)


def odp_slides(data):
    """Slides of a simple ODP in stored order with hidden state and text paragraphs.

    Raises UnsupportedOdp for packages outside the native reading scope so callers
    can keep their existing handling without touching the original bytes.
    """
    try:
        if not matches_format("odp", data):
            raise UnsupportedOdp("ODP 형식이 아닙니다.")
        with ZipFile(io.BytesIO(data)) as package:
            names = package.namelist()
            if any(name.startswith(("Basic/", "Scripts/")) or
                   name.lower().startswith("meta-inf/") and "signatures" in name.lower() for name in names):
                raise UnsupportedOdp("매크로 또는 서명이 포함된 ODP입니다.")
            if "META-INF/manifest.xml" in names and read_xml(
                    package, "META-INF/manifest.xml").find(".//{*}encryption-data") is not None:
                raise UnsupportedOdp("암호화된 ODP입니다.")
            content = read_xml(package, "content.xml")
            styles = read_xml(package, "styles.xml") if "styles.xml" in names else None
        visibility = {}
        for root in (content, styles):
            for style in () if root is None else root.iter(ODF_STYLE + "style"):
                if style.get(ODF_STYLE + "family") != "drawing-page":
                    continue
                properties = style.find(ODF_STYLE + "drawing-page-properties")
                visibility.setdefault(style.get(ODF_STYLE + "name"), None if properties is None
                                      else properties.get(ODF_PRESENTATION + "visibility"))
        presentation = content.find(f"{ODF_OFFICE}body/{ODF_OFFICE}presentation")
        pages = [] if presentation is None else presentation.findall(ODF_DRAW + "page")
        if not 1 <= len(pages) <= 1000:
            raise UnsupportedOdp("슬라이드를 찾을 수 없습니다.")
        slides = []
        for number, page in enumerate(pages, 1):
            state = visibility.get(page.get(ODF_DRAW + "style-name"))
            if state not in (None, "visible", "hidden"):
                raise UnsupportedOdp("슬라이드 표시 상태를 읽을 수 없습니다.")
            paragraphs = []
            odp_page_paragraphs(page, paragraphs, False)
            slides.append({"number": number, "name": page.get(ODF_DRAW + "name") or "",
                           "hidden": state == "hidden", "paragraphs": paragraphs})
        return slides
    except UnsupportedOdp:
        raise
    except (KeyError, ValueError, OSError, RecursionError, xml.ParseError, DefusedXmlException,
            BadZipFile) as error:
        raise UnsupportedOdp("ODP 구조를 읽을 수 없습니다.") from error


def odp_lines(slides):
    for slide in slides:
        yield f"[슬라이드 {slide['number']}]"
        if slide["hidden"]:
            # Naming the slide keeps a hidden-state toggle visible in a line diff after reordering.
            label = next((text for text in slide["paragraphs"] if text.strip()), slide["name"])
            yield f"{ODP_HIDDEN_MARKER} {' '.join(label.split())[:80]}".strip()
        yield from slide["paragraphs"]


def pdf_page_texts(reader):
    return (page.extract_text() or "" for page in reader.pages)


def extract(extension, data):
    if extension in ZIP_MARKERS:
        yield from office_lines(extension, data)
    elif extension in DELIMITED_EXTENSIONS:
        yield from table_lines(records(extension, data))
    elif extension == "odp":
        try:
            slides = odp_slides(data)
        except UnsupportedOdp:
            yield from odf_lines(data)
        else:
            yield from odp_lines(slides)
    elif extension in ODF_MIMETYPES:
        yield from odf_lines(data, native_text=extension == "odt")
    elif extension == "doc":
        yield from doc_body_lines(data)
    elif extension == "pdf":
        for number, text in enumerate(pdf_page_texts(PdfReader(io.BytesIO(data))), 1):
            lines = text.splitlines()
            if any(line.strip() for line in lines):
                yield f"[페이지 {number}]"
                yield from lines
    elif extension == "ppt" and (slides := read_slides(data)) is not None:
        # Supported binary decks are read directly; others keep the converter path below.
        yield from slide_lines(slides)
    elif extension == "xls":
        workbook = xlrd.open_workbook(file_contents=data, on_demand=True)
        try:
            for sheet in workbook.sheets():
                for row in range(sheet.nrows):
                    for column, cell in enumerate(sheet.row(row)):
                        if cell.ctype not in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            address = xlrd.cellname(row, column)
                            yield f"{sheet.name}!{address}  {cell.value!r}"
        finally:
            workbook.release_resources()
    elif extension in ("hwp", "ppt"):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / f"document.{extension}"
            source.write_bytes(data)
            if extension == "hwp":
                command = Path(sys.executable).with_name("hwp5txt.exe" if os.name == "nt" else "hwp5txt")
                # The bundled converter must not write bytecode into the signed app.
                command = [str(command)] if command.is_file() else [
                    sys.executable, "-B", "-c", "from hwp5.hwp5txt import main; main()"]
                try:
                    with render_trace.span("hwp_text_converter", backend="pyhwp"):
                        result = subprocess.run([*command, str(source)], capture_output=True,
                                                check=True, timeout=20)
                except (OSError, subprocess.SubprocessError):
                    from preview import rhwp_command, run_converter

                    output = folder / "document.hwpx"
                    with render_trace.span("hwp_text_converter", backend="rhwp"):
                        run_converter([rhwp_command(), "export-hwpx", str(source), str(output)], folder,
                                      env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
                        exported = output.read_bytes()
                    yield from office_lines("hwpx", exported)
                else:
                    yield from result.stdout.decode("utf-8").splitlines()
            else:
                from preview import BUNDLED_BIN, executable, office_profile, run_office_converter

                command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
                profile = office_profile(folder)
                run_office_converter(command, ["--headless", "--convert-to", "pptx", "--outdir", directory,
                                               str(source)], profile, folder)
                yield from office_lines("pptx", (folder / "document.pptx").read_bytes())
    else:
        raise ValueError(f"Unsupported extraction format: {extension}")


def bounded_version_lines(paragraphs, *, preserve_spacing=False, keep_empty_paragraphs=False):
    lines = []
    total_size = 0
    has_content = False
    try:
        for line in paragraphs:
            trimmed = line.strip()
            # Spaces and tabs count as paragraph content in the ODT comparison.
            has_content |= bool(line if keep_empty_paragraphs else trimmed)
            if not trimmed and not keep_empty_paragraphs:
                continue
            # ODT can explicitly encode whitespace at the edges of a paragraph.
            if not preserve_spacing:
                line = trimmed
            total_size += len(line)
            if len(lines) >= 2500 or len(line) > VERSION_LINE_LIMIT or total_size > 500000:
                raise VersionTextLimit
            lines.append(line)
    except VersionTextLimit:
        return [], "텍스트 비교 한도를 초과했습니다. 원본을 확인하세요."
    except Exception:
        # The original remains available when a parser cannot read the document.
        return [], "텍스트를 추출할 수 없습니다. 원본을 확인하세요."
    if not has_content:
        return [], "비교할 텍스트가 없습니다. 스캔본이나 이미지가 포함된 원본을 확인하세요."
    return lines, ""


def extract_odt_comparison(data):
    return bounded_version_lines(odf_lines(data, native_text=True, body_only=True),
                                 preserve_spacing=True, keep_empty_paragraphs=True)


def extract_for_version(extension, data):
    lines, note = bounded_version_lines(extract(extension, data), preserve_spacing=extension == "odt")
    return "\n".join(lines), note
