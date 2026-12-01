"""Export a stored document revision without modifying the repository."""

import csv
import io
import os
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import olefile

from extract import OLE, matches_format
from delimited import SEPARATORS, TABLE_NAME, records
from formats import DELIMITED_EXTENSIONS, ODF_MIMETYPES, WORKBOOK_EXTENSIONS
from preview import (
    BUNDLED_BIN, MAX_PREVIEW, WORKERS, PreviewError, executable, office_profile,
    rhwp_command, run_converter,
)

TEXT_FORMATS = ("doc", "docx", "odt")
PRESENTATION_FORMATS = ("ppt", "pptx", "odp")
SHEET_FORMATS = ("xls", "xlsx", "ods")
OFFICE_FILTERS = {
    "doc": "MS Word 97", "docx": "Office Open XML Text", "odt": "writer8",
    "ppt": "MS PowerPoint 97", "pptx": "Impress MS PowerPoint 2007 XML", "odp": "impress8",
    "xls": "MS Excel 97", "xlsx": "Calc MS Excel 2007 XML", "ods": "calc8",
}
HANGUL_FORMATS = ("hwp", "hwpx")
FORMAT_FAMILIES = {
    **dict.fromkeys((*TEXT_FORMATS, "docm", *HANGUL_FORMATS), (*HANGUL_FORMATS, "docx", "doc", "odt")),
    **dict.fromkeys((*PRESENTATION_FORMATS, "pptm"), PRESENTATION_FORMATS),
    **dict.fromkeys(WORKBOOK_EXTENSIONS, (*SHEET_FORMATS, *DELIMITED_EXTENSIONS)),
    "pdf": HANGUL_FORMATS,
}


def export_formats(extension):
    pdf = [] if extension == "pdf" else ["pdf"]
    return [extension, *pdf, *(target for target in FORMAT_FAMILIES.get(extension, ()) if target != extension)]


def validated(target, data):
    if not 0 < len(data) <= MAX_PREVIEW:
        raise PreviewError("변환한 문서를 만들 수 없거나 파일 크기 한도를 초과했습니다.")
    try:
        if matches_format(target, data):
            return data
    except (ValueError, OSError, KeyError, BadZipFile):
        pass
    raise PreviewError("변환한 문서의 형식이 올바르지 않습니다.")


def read_output(path, target):
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_PREVIEW:
        raise PreviewError("변환한 문서를 만들 수 없거나 파일 크기 한도를 초과했습니다.")
    return validated(target, path.read_bytes())


def office_step(source, target, data, folder, *, recalculate_xlsx=False):
    with WORKERS:
        source_path = folder / f"office.{source}"
        destination = folder / f"office.{target}"
        source_path.write_bytes(data)
        command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        profile = office_profile(folder, recalculate_xlsx=recalculate_xlsx)
        run_converter([command, f"-env:UserInstallation={profile.as_uri()}", "--headless",
                       "--convert-to", f"{target}:{OFFICE_FILTERS[target]}", "--outdir", str(folder),
                       str(source_path)], folder)
        return read_output(destination, target)


def hangul_step(source, target, data, folder):
    source_path = folder / f"hancom.{source}"
    destination = folder / f"hancom.{target}"
    source_path.write_bytes(data)
    if source == "pdf":
        command = rhwp_command(require_current=True)
        options = ["import-pdf", str(source_path), str(destination), "--layout", "editable"]
    else:
        command = rhwp_command()
        options = ["export-hwpx" if target == "hwpx" else "convert",
                   str(source_path), str(destination), "--verify-pages"]
    with WORKERS:
        run_converter([command, *options], folder, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
        return read_output(destination, target)


def scaffold(spec, folder):
    source, target = folder / "scaffold.json", folder / "scaffold.hwpx"
    source.write_text(spec, encoding="utf-8")
    with WORKERS:
        run_converter([rhwp_command(require_current=True), "scaffold", str(source), "-o", str(target)],
                      folder, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
        return read_output(target, "hwpx")


def word_office_step(source, target, data, folder):
    if target == "doc" and source in ("docx", "docm"):
        # The direct OOXML-to-DOC filter can flatten tables with merged cells.
        intermediate = folder / "intermediate"
        intermediate.mkdir()
        data = office_step(source, "odt", data, intermediate)
        source = "odt"
    return office_step(source, target, data, folder)


def hangul_to_word(source, target, data, folder):
    from desktop.word_hangul import hangul_blocks, word_output

    if source == "hwp":
        # pyhwp preserves additional layout in traditional HWP files. Its ODT exporter
        # expects summary information, which some documents and generators omit.
        path = folder / "legacy.hwp"
        odt = folder / "legacy.odt"
        path.write_bytes(data)
        with WORKERS:
            try:
                run_converter([sys.executable, "-E", "-s", "-B", "-c",
                               "from hwp5.hwp5odt import main; main()",
                               "--output", str(odt), str(path)], folder)
                intermediate = read_output(odt, "odt")
            except PreviewError:
                intermediate = None
        if intermediate is not None:
            if target == "odt":
                return intermediate
            return office_step("odt", target, intermediate, folder)
        data = hangul_step("hwp", "hwpx", data, folder)
    docx = validated("docx", word_output(hangul_blocks(data), folder))
    return docx if target == "docx" else word_office_step("docx", target, docx, folder)


def write_delimited(rows, target):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=SEPARATORS[target], quoting=csv.QUOTE_ALL)
    writer.writerows(rows)
    return validated(target, buffer.getvalue().encode("utf-8"))


def delimited_to_sheet(source, target, data, folder):
    from office_oxide import XlsxWriter

    workbook = XlsxWriter()
    sheet = workbook.add_sheet(TABLE_NAME)
    for row, values in enumerate(records(source, data)):
        if target == "xls" and (row >= 65536 or len(values) > 256):
            raise ValueError("XLS가 지원하는 행 또는 열의 범위를 초과했습니다.")
        for column, value in enumerate(values):
            if value:
                workbook.set_cell(sheet, row, column, value)
    xlsx = validated("xlsx", workbook.to_bytes())
    return xlsx if target == "xlsx" else office_step("xlsx", target, xlsx, folder)


def sheet_to_delimited(source, target, data, sheet):
    from editing import cell_position
    from workbook import read_workbook

    sheets = read_workbook(source, data)
    chosen = next((item for item in sheets if sheet is None or item["name"] == sheet), None)
    if chosen is None:
        raise ValueError("내보낼 시트를 찾을 수 없습니다.")
    values = {}
    for address, (value, _, _, _) in chosen["cells"].items():
        if value is not None:
            row, col = cell_position(address)
            values[row - 1, col - 1] = value
    if not values:
        return write_delimited([[""]], target)
    height = max(row for row, _ in values) + 1
    width = max(col for _, col in values) + 1
    if height * width > MAX_PREVIEW // 3:
        raise ValueError("CSV 또는 TSV로 저장할 셀 범위가 너무 넓습니다.")
    return write_delimited(([values.get((row, col), "") for col in range(width)] for row in range(height)), target)


def convert_format(extension, target, data, *, recalculate_xlsx=False, sheet=None):
    if target == extension or target == "pdf" or target not in export_formats(extension):
        raise ValueError("선택한 형식으로 변환할 수 없습니다.")
    if target in DELIMITED_EXTENSIONS:
        if extension in DELIMITED_EXTENSIONS:
            return write_delimited(records(extension, data), target)
        return sheet_to_delimited(extension, target, data, sheet)
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        if extension in DELIMITED_EXTENSIONS:
            return delimited_to_sheet(extension, target, data, folder)
        if extension == "pdf" or extension in HANGUL_FORMATS and target in HANGUL_FORMATS:
            return hangul_step(extension, target, data, folder)
        if extension in HANGUL_FORMATS:
            return hangul_to_word(extension, target, data, folder)
        if target in HANGUL_FORMATS:
            from desktop.word_hangul import hangul_output, word_blocks

            docx = data if extension in ("docx", "docm") else office_step(extension, "docx", data, folder)
            hwpx = validated("hwpx", hangul_output(word_blocks(docx), folder, scaffold))
            return hwpx if target == "hwpx" else hangul_step("hwpx", "hwp", hwpx, folder)
        if target == "doc":
            return word_office_step(extension, target, data, folder)
        return office_step(extension, target, data, folder, recalculate_xlsx=recalculate_xlsx)


def convert_for_edit(extension, target, data):
    """Use the existing format filters, guarding content a round trip would discard."""
    if extension in ODF_MIMETYPES:
        with ZipFile(io.BytesIO(data)) as package:
            if any(name.startswith(("Basic/", "Scripts/")) or
                   name.lower().startswith("meta-inf/") and "signatures" in name.lower()
                   for name in package.namelist()):
                raise ValueError("매크로 또는 서명이 포함된 문서는 원래 편집기에서 수정하세요.")
    if extension in ("ppt", "xls") and data.startswith(OLE):
        with olefile.OleFileIO(io.BytesIO(data)) as container:
            if any(part.lower() in ("vba", "_vba_project_cur", "_vba_project", "macros", "digitalsignature")
                   for path in container.listdir(storages=True) for part in path):
                raise ValueError("매크로 또는 서명이 포함된 문서는 원래 편집기에서 수정하세요.")
    try:
        return convert_format(extension, target, data,
                              recalculate_xlsx=extension == "xlsx" and target in ("xls", "ods"))
    except PreviewError as error:
        raise ValueError(f"{extension.upper()} 문서를 {target.upper()} 형식으로 변환할 수 없습니다. "
                         "LibreOffice 설치와 원본 파일을 확인하세요.") from error


def write_export(path, data, *, overwrite=True):
    path = Path(path)
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    staged = Path(temporary.name)
    try:
        with temporary:
            temporary.write(data)
        if overwrite:
            staged.replace(path)
        else:
            os.link(staged, path)
    finally:
        staged.unlink(missing_ok=True)
