"""Generate a minimum blank document and register it in the current workspace."""

import io
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from lxml import etree
from office_oxide import XlsxWriter, create_from_markdown
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter

from desktop.exporting import convert_for_edit
from desktop_link import desktop_url, document_path
from editing import WORD, open_package, parse_part, rewrite_package
from extract import ZIP_MARKERS
from formats import DELIMITED_EXTENSIONS, MACRO_CONTENT_TYPES, OFFICE_EDIT_FORMATS
from odt_edit import blank_odt
from preview import PreviewError, rhwp_command, run_converter
from store import create_document, database, find_document
from uploads import prepare_upload

BLANK_FORMATS = ("docx", "pptx", "xlsx", "pdf", "hwp", "hwpx", "odt", *OFFICE_EDIT_FORMATS,
                 *MACRO_CONTENT_TYPES, *DELIMITED_EXTENSIONS)
RHWP_REQUIRED = (
    "한글 빈 문서에는 rhwp 0.9.0 이상이 필요합니다. PATH 또는 GitDoc 데이터 폴더의 "
    "tools/rhwp/rhwp (Windows는 rhwp.exe)에 설치하거나 DOCVERS_RHWP에 실행 파일 경로를 지정하세요."
)


def blank_hangul(extension):
    env = dict(os.environ, RHWP_WEBFONT_OFFLINE="1")
    try:
        command = rhwp_command(require_current=True)
    except PreviewError as error:
        if env.get("DOCVERS_RHWP"):
            raise ValueError(
                "DOCVERS_RHWP에 지정한 도구를 실행할 수 없거나 rhwp 0.9.0 이상인지 확인할 수 없습니다. "
                "지원 버전의 실행 파일을 지정하거나 이 설정을 해제하세요."
            ) from error
        raise ValueError(RHWP_REQUIRED) from error
    with TemporaryDirectory(prefix="gitdoc-blank-hangul-") as directory:
        folder = Path(directory)

        spec = folder / "blank.json"
        hwpx = folder / "blank.hwpx"
        spec.write_text(json.dumps({"version": "1", "blocks": []}), encoding="utf-8")
        try:
            run_converter([command, "scaffold", str(spec), "--format", "hwpx", "-o", str(hwpx)], folder, env=env)
            result = hwpx
            if extension == "hwp":
                result = folder / "blank.hwp"
                run_converter([command, "convert", str(hwpx), str(result), "--verify", "--verify-pages"],
                              folder, env=env)
            info = json.loads(run_converter([command, "info", str(result), "--json"], folder, env=env))
            if (info.get("pageCount"), info.get("paraCount"), info.get("format")) != (
                1, 1, "hwp5" if extension == "hwp" else "hwpx"
            ):
                raise ValueError("Unexpected Hangul structure")
            return result.read_bytes()
        except (PreviewError, OSError, ValueError) as error:
            raise ValueError("빈 한글 파일을 생성하고 다시 여는 데 실패했습니다.") from error


def blank_bytes(extension):
    if extension in DELIMITED_EXTENSIONS:
        return b'""\r\n'
    if extension in MACRO_CONTENT_TYPES:
        base = extension[:3] + "x"
        data = blank_builtin_bytes(base, editable_slide=base == "pptx")
        with open_package(data) as package:
            name = "[Content_Types].xml"
            types = parse_part(package, name)
            override = types.find(f"./{{*}}Override[@PartName='/{ZIP_MARKERS[base]}']")
            override.set("ContentType", MACRO_CONTENT_TYPES[extension])
            return rewrite_package(package, {name: types})
    if extension == "odt":
        return blank_odt()
    if extension in OFFICE_EDIT_FORMATS:
        base = OFFICE_EDIT_FORMATS[extension]
        return convert_for_edit(base, extension, blank_builtin_bytes(base, editable_slide=base == "pptx"))
    return blank_builtin_bytes(extension)


def blank_builtin_bytes(extension, *, editable_slide=False):
    if extension in ("hwp", "hwpx"):
        return blank_hangul(extension)
    if extension == "docx":
        with TemporaryDirectory(prefix="gitdoc-blank-") as folder:
            path = Path(folder) / "document.docx"
            create_from_markdown("", "docx", str(path))
            data = path.read_bytes()
        part = "word/document.xml"
        tag = f"{{{WORD}}}"
        with open_package(data) as package:
            document = parse_part(package, part)
            body = document.find(tag + "body")
            if len(body) == 0 or body[0].tag != tag + "p":
                body.insert(0, etree.Element(tag + "p"))
            section = body.find(tag + "sectPr")
            if section is None:
                section = etree.SubElement(body, tag + "sectPr")
                etree.SubElement(section, tag + "pgSz", {tag + "w": "11906", tag + "h": "16838"})
            return rewrite_package(package, {part: document})
    if extension == "xlsx":
        workbook = XlsxWriter()
        workbook.add_sheet("Sheet1")
        return workbook.to_bytes()
    if extension in ("pptx", "pdf"):
        output = io.BytesIO()
        if extension == "pptx":
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            if editable_slide:
                box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
                box.text_frame.paragraphs[0].add_run()
            presentation.save(output)
        else:
            writer = PdfWriter()
            writer.add_blank_page(595.28, 841.89)
            writer.write(output)
        return output.getvalue()
    raise ValueError("새 문서를 만들 수 있는 형식을 선택하세요.")


def create_blank(title, extension):
    if not isinstance(title, str):
        raise ValueError("새 문서 제목을 입력하세요.")
    title = title.strip()
    if (not 1 <= len(title) <= 120 or title.endswith(".")
            or re.search(r'[\x00-\x1f<>:"/\\|?*]', title)
            or re.match(r"(?i)^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", title)
            or len(f"{title}.{extension}".encode()) > 255):
        raise ValueError("새 문서 제목을 파일 이름으로 사용할 수 있게 입력하세요.")
    upload = prepare_upload(f"{title}.{extension}", blank_bytes(extension))
    with database(write=True) as db:
        document = create_document(db, title, upload)
        version = find_document(db, document)["current_id"]
    return {"document_id": document, "version_id": version, "version_label": "v1.0.0",
            "desktop_url": desktop_url(document_path(document, version=version))}
