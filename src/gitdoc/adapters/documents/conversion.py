"""Export a stored document revision without modifying the repository."""

import io
import os
import tempfile
from pathlib import Path
from zipfile import ZipFile

import olefile

from extract import OLE, matches_format
from gitdoc.domain.formats import FORMAT_FAMILY, ODF_MIMETYPES, export_formats
from gitdoc.adapters.documents.external_tools import (
    BUNDLED_BIN, MAX_PREVIEW, WORKERS, PreviewError, executable, office_profile, run_converter, run_office_converter,
)
from gitdoc.adapters.documents.rhwp import rhwp_command

OFFICE_FORMATS = {
    "doc": {"docx": "Office Open XML Text", "odt": "writer8"},
    "docx": {"odt": "writer8", "doc": "MS Word 97"},
    "odt": {"docx": "Office Open XML Text"},
    "ods": {"xlsx": "Calc MS Excel 2007 XML"},
    "odp": {"pptx": "Impress MS PowerPoint 2007 XML"},
    "ppt": {"pptx": "Impress MS PowerPoint 2007 XML", "odp": "impress8"},
    "pptx": {"ppt": "MS PowerPoint 97", "odp": "impress8"},
    "xls": {"xlsx": "Calc MS Excel 2007 XML", "ods": "calc8"},
    "xlsx": {"xls": "MS Excel 97", "ods": "calc8"},
}
HANCOM_FORMATS = {"hwp": {"hwpx": "export-hwpx"}, "hwpx": {"hwp": "convert"}}


def convert_with_office(source, destination, *, recalculate_xlsx):
    command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
    folder = source.parent
    profile = office_profile(folder, recalculate_xlsx=recalculate_xlsx)
    target = destination.suffix[1:]
    options = OFFICE_FORMATS[source.suffix[1:]][target]
    run_office_converter(command, ["--headless", "--convert-to", f"{target}:{options}",
                                   "--outdir", str(folder), str(source)], profile, folder)


def convert_with_rhwp(source, destination, *, recalculate_xlsx):
    operation = HANCOM_FORMATS[source.suffix[1:]][destination.suffix[1:]]
    args = [rhwp_command(), operation, str(source), str(destination), "--verify-pages"]
    run_converter(args, source.parent, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))


CONVERSION_ENGINES = {
    "word": convert_with_office,
    "hangul": convert_with_rhwp,
    "presentation": convert_with_office,
    "spreadsheet": convert_with_office,
    "odf": convert_with_office,
}


def convert_format(extension, target, data, *, recalculate_xlsx=False):
    if target in (extension, "pdf", "txt") or target not in export_formats(extension):
        raise ValueError("선택한 형식으로 변환할 수 없습니다.")
    with WORKERS, tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        source = folder / f"document.{extension}"
        destination = folder / f"document.{target}"
        source.write_bytes(data)
        engine = CONVERSION_ENGINES[FORMAT_FAMILY[extension]]
        engine(source, destination, recalculate_xlsx=recalculate_xlsx)
        if not destination.is_file() or not 0 < destination.stat().st_size <= MAX_PREVIEW:
            raise PreviewError("변환한 문서를 만들 수 없거나 파일 크기 한도를 초과했습니다.")
        output = destination.read_bytes()
        if matches_format(target, output):
            return output
        raise PreviewError("변환한 문서의 형식이 올바르지 않습니다.")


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
