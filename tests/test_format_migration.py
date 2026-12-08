"""Exercise the same synthetic files against the current and optional baseline engines.

Set GITDOC_FORMAT_BASELINE to a source tree exported from the reference commit
to compare both engines and require all supported formats to run. Each replay
gets its own SQLite repository and temporary output directory.

In an already sandboxed macOS test process that cannot nest sandbox-exec,
GITDOC_FORMAT_TEST_DIRECT_RENDER=1 runs the real converters directly on these
synthetic fixtures. Run the converter sandbox contract tests separately.
"""

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from office_oxide import XlsxWriter, create_from_markdown
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Text
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from desktop.exporting import convert_format, export_formats
from editing import WORD, modify_document, open_package, parse_part, rewrite_package
from formats import EXTENSIONS, MACRO_CONTENT_TYPES, WORKBOOK_EXTENSIONS
from extract import ZIP_MARKERS
from preview import BUNDLED_BIN, PreviewError, executable, rhwp_command, run_converter
from uploads import MAX_FILE

ROOT = Path(__file__).resolve().parents[1]
BEFORE, AFTER, KEEP = "수정전", "수정후", "유지"
CONVERTED = {
    "doc": ("docx", "odt"), "docx": ("odt", "doc"), "odt": ("docx",),
    "hwp": ("hwpx",), "hwpx": ("hwp",), "ppt": ("pptx", "odp"), "pptx": ("ppt", "odp"),
    "odp": ("pptx",), "xls": ("xlsx", "ods"), "xlsx": ("xls", "ods"), "ods": ("xlsx",), "pdf": ("txt",),
}
LEGACY = {"doc": "docx", "odt": "docx", "ppt": "pptx", "odp": "pptx", "xls": "xlsx", "ods": "xlsx"}


@contextmanager
def converter_launch():
    import preview

    with ExitStack() as stack:
        if sys.platform == "darwin" and os.environ.get("GITDOC_FORMAT_TEST_DIRECT_RENDER") == "1":
            # The archived implementation defines the wrapper in preview itself.
            modules = [preview]
            if preview.__name__ != "preview":
                from gitdoc.adapters.documents import external_tools

                modules.append(external_tools)
            for module in modules:
                stack.enter_context(patch.object(module, "converter_args", lambda args, macos_socket=None: args))
        yield


def office_fixture(extension, folder):
    base = LEGACY.get(extension, extension)
    if base in MACRO_CONTENT_TYPES:
        base = base[:3] + "x"
    if base == "docx":
        document = folder / "source.docx"
        create_from_markdown(f"{BEFORE}\n\n**{KEEP}**", "docx", str(document))
        data = document.read_bytes()
    elif base == "pptx":
        slides = Presentation()
        slide = slides.slides.add_slide(slides.slide_layouts[6])
        paragraph = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.paragraphs[0]
        paragraph.add_run().text = BEFORE + " "
        kept = paragraph.add_run()
        kept.text, kept.font.bold = KEEP, True
        output = io.BytesIO()
        slides.save(output)
        data = output.getvalue()
    else:
        book = XlsxWriter()
        sheet = book.add_sheet("Sheet1")
        book.set_cell(sheet, 0, 0, BEFORE)
        book.set_cell_styled(sheet, 0, 1, KEEP, True)
        data = book.to_bytes()

    if extension in MACRO_CONTENT_TYPES:
        with open_package(data) as package:
            manifest = parse_part(package, "[Content_Types].xml")
            part = manifest.find(f"./{{*}}Override[@PartName='/{ZIP_MARKERS[base]}']")
            part.set("ContentType", MACRO_CONTENT_TYPES[extension])
            return rewrite_package(package, {"[Content_Types].xml": manifest})
    return convert_format(base, extension, data) if base != extension else data


def pdf_fixture():
    writer = PdfWriter()
    page = writer.add_blank_page(200, 300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica-Bold")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 18 Tf 45 80 Td (Keep) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_annotation(0, Text(rect=(10, 10, 30, 30), text=BEFORE))
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def hangul_fixture(extension, folder):
    from blank_documents import blank_bytes
    from desktop.hangul_format import format_paragraph

    source = folder / "blank.hwpx"
    source.write_bytes(blank_bytes("hwpx"))
    target = folder / "filled.hwpx"
    run_converter([rhwp_command(), "edit", "insert-text", str(source), "--text", f"{BEFORE} {KEEP}",
                   "-o", str(target)], folder, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
    data = format_paragraph(target.read_bytes(), 0, 0, "bold", None, selection=[4, 6],
                            original=f"{BEFORE} {KEEP}")
    return convert_format("hwpx", "hwp", data) if extension == "hwp" else data


def sample(extension, folder):
    if extension == "pdf":
        return pdf_fixture()
    if extension in ("hwp", "hwpx"):
        return hangul_fixture(extension, folder)
    if extension in ("csv", "tsv"):
        separator = "," if extension == "csv" else "\t"
        return f"edit{separator}keep\r\n{BEFORE}{separator}{KEEP}\r\n".encode()
    return office_fixture(extension, folder)


def assert_bold_keep(extension, data):
    with open_package(data) as package:
        if extension in ("docx", "docm"):
            body = parse_part(package, "word/document.xml")
            assert KEEP in body.xpath("//w:r[w:rPr/w:b]/w:t/text()", namespaces={"w": WORD})
        elif extension in ("pptx", "pptm"):
            slide = parse_part(package, "ppt/slides/slide1.xml")
            assert KEEP in slide.xpath('//*[local-name()="r"][*/@b="1"]/*[local-name()="t"]/text()')
        elif extension == "hwpx":
            section = parse_part(package, "Contents/section0.xml")
            header = parse_part(package, "Contents/header.xml")
            styles = section.xpath('//*[text()=$keep]/../@charPrIDRef', keep=KEEP)
            assert styles
            assert all(header.xpath('//*[@id=$style]/*[local-name()="bold"]', style=style) for style in styles)
        else:
            content = parse_part(package, "content.xml")
            styles = content.xpath('//*[text()=$keep]/@*[local-name()="style-name"]', keep=KEEP)
            assert styles
            assert all(content.xpath(
                '//*[@*[local-name()="name"]=$style]/*/@*[local-name()="font-weight" and .="bold"]',
                style=style) for style in styles)


def xls_keep_weight(data):
    from xlrd import open_workbook

    book = open_workbook(file_contents=data, formatting_info=True)
    try:
        sheet = book.sheet_by_index(0)
        style = book.xf_list[sheet.cell_xf_index(0, 1)]
        return book.font_list[style.font_index].weight
    finally:
        book.release_resources()


def replay(source, output):
    # Import from the selected checkout, including for the script supplied to the baseline.
    import editing
    import store
    from app import app
    from desktop import bridge
    from editing import read_pdf_notes
    from extract import extract, matches_format
    from mcp_server import export_document
    from workbook import read_workbook

    for module in (store, bridge, editing):
        module_path = Path(module.__file__).resolve()
        assert module_path.is_relative_to(Path.cwd().resolve()), module_path
    store.initialize()
    extension = source.suffix[1:]
    document = bridge.register(str(source), "Synthetic format")
    version = bridge.detail(document)["branch"]["head_id"]
    before = source.read_bytes()
    assert bridge.content(document, version) == before
    if extension == "pdf":
        fields = {"operation": "note", "page": 1, "note": AFTER}
    elif extension in WORKBOOK_EXTENSIONS:
        sheet = read_workbook(extension, before)[0]["name"]
        fields = {"operation": "edit_cell", "sheet": sheet, "cell": "A2" if extension in ("csv", "tsv") else "A1",
                  "value_kind": "text", "value": AFTER}
    else:
        fields = {"operation": "replace_text", "find": BEFORE, "replacement": AFTER}
    if extension == "doc":
        canvas = bridge.CanvasSession()
        try:
            page = canvas.open(document, "main", version, 1)
            target, = [item for item in page["objects"] if item["text"] == BEFORE]
            canvas.page(number=1, operation="replace_current", target={"id": target["id"]},
                        value={"find": BEFORE, "replacement": AFTER}, selection=[0, len(BEFORE)])
            edited = canvas.save("Synthetic edit", 1)["id"]
        finally:
            canvas.close()
    else:
        edited = bridge.edit(document, "main", version, fields, "Synthetic edit")["id"]
    page_edit = None
    if extension == "pdf":
        incoming = output / "incoming.pdf"
        writer = PdfWriter()
        writer.add_blank_page(120, 180)
        writer.write(incoming)
        edited = bridge.edit(document, "main", edited, {"operation": "insert", "page": 2},
                             "Synthetic page insert", file=str(incoming))["id"]
        with store.database(readonly=True) as db:
            page_edit = list(db.execute(
                "SELECT page_base_count, page_insert_before, page_insert_count, page_delete_at "
                "FROM versions WHERE id = ?", (edited,),
            ).fetchone())
        assert page_edit == [1, 2, 1, None]
    saved = output / f"reopened.{extension}"
    export_document(document, edited, str(saved))
    data = saved.read_bytes()
    assert matches_format(extension, data)
    assert data == bridge.content(document, edited)
    assert source.read_bytes() == before
    reopened = bridge.register(str(saved), "Reopened format")
    reopened_version = bridge.detail(reopened)["branch"]["head_id"]
    text = "\n".join(extract(extension, bridge.content(reopened, reopened_version)))
    if extension == "pdf":
        assert "Keep" in text
    else:
        assert AFTER in text and KEEP in text and BEFORE not in text

    if extension in ("docx", "docm", "pptx", "pptm", "hwpx", "odt", "odp"):
        assert_bold_keep(extension, data)
    if extension in ("xlsx", "xlsm", "ods", "xls"):
        kept_before = read_workbook(extension, before)[0]["cells"]["B1"]
        kept_after = read_workbook(extension, data)[0]["cells"]["B1"]
        assert kept_before == kept_after
        if extension == "xls":
            # BIFF exporters can encode bold in the font weight independently of the flag.
            assert xls_keep_weight(before) == xls_keep_weight(data) == 700
        else:
            assert kept_after[2]["bold"]

    notes = read_pdf_notes(data, 1) if extension == "pdf" else []
    assert extension != "pdf" or notes == [BEFORE, AFTER]
    preview_url = f"/documents/{reopened}/versions/{reopened_version}/preview"
    client = app.test_client()
    response = client.get(f"{preview_url}/export.pdf")
    assert response.status_code == 200, response.get_data(as_text=True)
    exported_pdf = output / "preview.pdf"
    export_document(reopened, reopened_version, str(exported_pdf))
    assert exported_pdf.read_bytes() == response.data
    pages = PdfReader(io.BytesIO(response.data)).pages
    if extension == "pdf":
        assert [page.mediabox.width for page in pages] == [200, 120]
    preview_text = [page.extract_text() for page in pages]
    images = []
    for number in range(1, len(pages) + 1):
        image = client.get(f"{preview_url}/{number}.png")
        assert image.status_code == 200, image.get_data(as_text=True)
        assert image.data.startswith(b"\x89PNG")
        images.append(sha256(image.data).hexdigest())
    assert images

    targets = CONVERTED.get(extension, ())
    assert set(export_formats(extension)) == {extension, "pdf", *targets}
    compatible_text = {}
    for target in targets:
        compatible = output / f"compatible.{target}"
        export_document(reopened, reopened_version, str(compatible))
        if target == "txt":
            compatible_text[target] = compatible.read_text(encoding="utf-8")
        else:
            exported = compatible.read_bytes()
            assert matches_format(target, exported)
            if (extension, target) in (("doc", "docx"), ("hwp", "hwpx"), ("ppt", "pptx")):
                assert_bold_keep(target, exported)
            compatible_text[target] = "\n".join(extract(target, exported))
    return dict(supported=EXTENSIONS, text=text, notes=notes, page_edit=page_edit, preview_text=preview_text, images=images,
                compatible_text=compatible_text)


def run_replay(engine, source, output):
    output.mkdir()
    env = dict(os.environ, DOCVERS_DB=str(output / "synthetic.sqlite3"), GITDOC_VERSION_READER="python",
               GITDOC_SNAPSHOT_CODEC="python")
    # Run via -c so imports start in the selected engine's working directory.
    code = """
import json
import runpy
import sys
from pathlib import Path

test = runpy.run_path(sys.argv[1])
with test["converter_launch"]():
    print(json.dumps(test["replay"](*map(Path, sys.argv[2:]))))
"""
    script = str(Path(__file__).resolve())
    result = subprocess.run([sys.executable, "-B", "-c", code, script, str(source), str(output)],
                            cwd=engine, env=env, capture_output=True, encoding="utf-8", timeout=90)
    assert result.returncode == 0, f"{engine} / {source.name}:\n{result.stderr}"
    return json.loads(result.stdout)


class FormatMigrationTests(unittest.TestCase):
    def test_real_engine_roundtrip_and_render_export(self):
        baseline = os.environ.get("GITDOC_FORMAT_BASELINE")
        if baseline:
            baseline = Path(baseline).resolve()
            self.assertNotEqual(baseline, ROOT)
            self.assertTrue((baseline / "app.py").is_file(), f"Missing baseline source tree: {baseline}")
        elif sys.platform == "darwin" and os.environ.get("GITDOC_FORMAT_TEST_DIRECT_RENDER") != "1":
            probe = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)", "/usr/bin/true"],
                capture_output=True, timeout=10,
            )
            if probe.returncode:
                self.skipTest("Nested converter sandbox unavailable. See GITDOC_FORMAT_TEST_DIRECT_RENDER.")
        with TemporaryDirectory(prefix="gitdoc-format-migration-") as directory, converter_launch():
            root = Path(directory).resolve()
            try:
                command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
                run_converter([command, "--version"], root)
                office_available = True
            except PreviewError:
                if baseline:
                    raise
                office_available = False
            try:
                rhwp_command(require_current=True)
                hangul_available = True
            except PreviewError:
                if baseline:
                    raise
                hangul_available = False

            fixtures = root / "fixtures" / "formats"
            fixtures.mkdir(parents=True)
            for extension in EXTENSIONS:
                with self.subTest(extension=extension):
                    if extension in ("hwp", "hwpx") and not hangul_available:
                        self.skipTest("External Hangul engine unavailable")
                    if extension not in ("pdf", "hwp", "hwpx") and not office_available:
                        self.skipTest("External Office engine unavailable")
                    source = fixtures / f"sample.{extension}"
                    source.write_bytes(sample(extension, fixtures))
                    actual = run_replay(ROOT, source, root / f"actual-{extension}")
                    if baseline:
                        expected = run_replay(baseline, source, root / f"baseline-{extension}")
                        self.assertEqual(actual, expected)

    def test_mock_route(self):
        from gitdoc.application.use_cases.formats import edit, render_preview
        from gitdoc.domain.formats import FORMAT_FAMILY

        for extension, family in FORMAT_FAMILY.items():
            editors = {key: Mock(return_value=(b"edited", None)) for key in set(FORMAT_FAMILY.values())}
            renderers = {key: Mock() for key in editors}
            assert edit(editors, extension, b"before", {}, MAX_FILE,
                        worksheet_pilot=True, metrics=None) == (b"edited", None)
            editors[family].assert_called_once_with(extension, b"before", {}, MAX_FILE,
                                                    worksheet_pilot=True, metrics=None, source=None)
            destination = Path("preview.pdf")
            render_preview(renderers, extension, b"edited", destination, hangul_editor=False, writer=None)
            renderers[family].assert_called_once_with(extension, b"edited", destination,
                                                     hangul_editor=False, writer=None)

    def test_export_route(self):
        from gitdoc.application.use_cases.formats import edit, export
        from gitdoc.domain.formats import export_formats

        def route(source, target, suffix=None):
            calls = {name: Mock(return_value=f"{name}".encode())
                     for name in ("load", "render", "text", "convert", "write")}
            result = export(source, target, suffix or f".{target}", calls["load"], calls["render"],
                            calls["text"], calls["convert"], calls["write"])
            return result, calls

        for source in EXTENSIONS:
            for target in export_formats(source):
                with self.subTest(source=source, target=target):
                    result, calls = route(source, target)
                    assert result == target
                    if target == source:
                        expected, used = b"load", {"load"}
                    elif target == "pdf":
                        expected, used = b"render", {"render"}
                    elif target == "txt":
                        expected, used = b"text", {"load", "text"}
                        calls["text"].assert_called_once_with(b"load")
                    else:
                        expected, used = b"convert", {"load", "convert"}
                        calls["convert"].assert_called_once_with(source, target, b"load")
                    calls["write"].assert_called_once_with(expected)
                    assert {name for name, call in calls.items() if call.called} == used | {"write"}

        for source, target, suffix in (("docx", "hwp", ".hwp"), ("docx", "pdf", ".docx"), ("pdf", "docx", ".docx")):
            with self.subTest(source=source, target=target, suffix=suffix):
                with self.assertRaisesRegex(ValueError, "저장 형식"):
                    route(source, target, suffix)
        with self.assertRaisesRegex(ValueError, "내장 편집"):
            edit({}, "txt", b"before", {}, MAX_FILE, worksheet_pilot=False, metrics=None)

    def test_compatible_exports_use_the_format_engine(self):
        from gitdoc.adapters.documents.conversion import CONVERSION_ENGINES
        from gitdoc.domain.formats import FORMAT_FAMILY
        from gitdoc.entrypoints.formats import export_version

        def write_converted(source, target, *, recalculate_xlsx):
            assert source.read_bytes() == b"before"
            assert not recalculate_xlsx
            target.write_bytes(b"converted")

        with TemporaryDirectory() as directory:
            for source, targets in CONVERTED.items():
                for target in targets:
                    if target == "txt":
                        continue
                    with self.subTest(source=source, target=target):
                        family = FORMAT_FAMILY[source]
                        converter = Mock(side_effect=write_converted)
                        output = Path(directory) / f"converted.{target}"
                        with patch.dict(CONVERSION_ENGINES, {family: converter}), \
                                patch("gitdoc.adapters.documents.conversion.matches_format", return_value=True):
                            assert export_version(source, target, output, lambda: b"before", Mock(),
                                                  overwrite=True) == target
                        converter.assert_called_once()
                        assert [path.suffix for path in converter.call_args.args] == [f".{source}", f".{target}"]
                        assert output.read_bytes() == b"converted"

    def test_special_edits_use_format_ports(self):
        from gitdoc.adapters.documents.editing import FORMAT_EDITORS, LEGACY_WORD_OPERATION

        cases = (
            ("word", "doc", LEGACY_WORD_OPERATION),
            ("word", "docm", "resolve_docx_tracked_change"),
            ("spreadsheet", "xlsx", "add_sheet"),
        )
        for family, extension, operation in cases:
            with self.subTest(extension=extension, operation=operation):
                editor = Mock(return_value=(b"edited", None))
                fields = {"operation": operation}
                with patch.dict(FORMAT_EDITORS, {family: editor}):
                    assert modify_document(extension, b"before", fields, MAX_FILE) == b"edited"
                editor.assert_called_once_with(extension, b"before", fields, MAX_FILE,
                                               worksheet_pilot=False, metrics=None, source=None)

    def test_revision_pdf_edit_uses_format_port_with_source_and_page_metadata(self):
        from gitdoc.adapters.documents.editing import FORMAT_EDITORS
        from gitdoc.adapters.documents.editor import EditingAdapter

        result = b"edited", (1, 2, 1, None)
        editor = Mock(return_value=result)
        fields = {"operation": "insert", "page": 2}
        with patch.dict(FORMAT_EDITORS, {"pdf": editor}):
            assert EditingAdapter().edit("pdf", b"before", fields, b"incoming", worksheet_pilot=False) == result
        editor.assert_called_once_with("pdf", b"before", fields, MAX_FILE, worksheet_pilot=False, metrics=None,
                                       source=b"incoming")

    def test_worker_contract(self):
        book = XlsxWriter()
        sheet = book.add_sheet("Sheet1")
        book.set_cell(sheet, 0, 0, BEFORE)
        book.set_cell(sheet, 0, 1, KEEP)
        data = book.to_bytes()
        fields = {"operation": "edit_cell", "sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": AFTER}
        metrics = {}
        with patch.dict(os.environ, {"DOCVERS_XLSX_RUST_CELLS": "1"}):
            native = modify_document("xlsx", data, fields, MAX_FILE, worksheet_pilot=True, metrics=metrics)
        fallback_metrics = {}
        with patch.dict(os.environ, {"DOCVERS_XLSX_RUST_CELLS": "0"}):
            fallback = modify_document("xlsx", data, fields, MAX_FILE,
                                       worksheet_pilot=True, metrics=fallback_metrics)
        assert metrics["backend"] == "office_oxide"
        assert fallback_metrics["fallback"] == "out-of-scope"
        with open_package(native) as left, open_package(fallback) as right:
            assert set(left.namelist()) == set(right.namelist())
            assert all(left.read(name) == right.read(name) for name in left.namelist())
        for pilot in (False, True):
            with self.assertRaisesRegex(ValueError, "셀 주소"):
                modify_document("xlsx", data, dict(fields, cell="invalid"), MAX_FILE, worksheet_pilot=pilot)
