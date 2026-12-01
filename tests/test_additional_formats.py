import asyncio
import codecs
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from office_oxide import XlsxWriter

import store
from blank_documents import blank_bytes
from delimited import TABLE_NAME, table_rows
from desktop.bridge import edit, edit_contents, view
from desktop.exporting import convert_format, export_formats
from desktop.word_hangul import Cell, Paragraph, Style, Table, hangul_blocks, word_blocks, word_output
from editing import modify_document
from extract import matches_format
from mcp_server import server
from preview import BUNDLED_BIN, PreviewError, executable, rhwp_command
from uploads import MAX_FILE
from workbook import read_workbook


class AdditionalFormatTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(store, "DATABASE", Path(directory.name) / "formats.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        store.initialize()

    def call(self, name, **arguments):
        return asyncio.run(server.call_tool(name, arguments))[1]

    def check_round_trip(self, extension, *, text_format, via_mcp):
        initial = self.call("create_blank_document", title="새 문서", extension=extension)
        doc, base = initial["document_id"], initial["version_id"]
        content = "GitDoc 한글"
        if text_format:
            block, = edit_contents(doc, base)
            self.assertEqual(block["text"], "")
            fields = {"operation": "edit_blocks", "changes": [{"id": block["id"], "text": content}]}
        else:
            sheet, = view(doc, [base])["books"][0]
            self.assertEqual(sheet["cells"], {})
            fields = {"operation": "edit_cell", "sheet": sheet["name"], "cell": "B2",
                      "value_kind": "text", "value": content}
        if via_mcp:
            version = self.call("edit_revision", document_id=doc, base_version_id=base,
                                edit=fields, reason="First edit")["version"]
        else:
            version = edit(doc, "main", base, fields, "First edit")
        after = version["id"]
        with store.database(readonly=True) as db:
            version = store.find_version(db, doc, after, "filename, extension, base_id, content")
            self.assertEqual((version["filename"], version["extension"], version["base_id"]),
                             (f"새 문서.{extension}", extension, base))
            self.assertTrue(matches_format(extension, version["content"]))
        if text_format:
            blocks = self.call("list_editable_blocks", document_id=doc, version_id=after)["blocks"]
            self.assertEqual([block["text"] for block in blocks], [content])
        else:
            self.assertEqual(view(doc, [after])["books"][0][0]["cells"]["B2"][0], content)

    def test_direct_formats_create_edit_and_reopen(self):
        for index, (extension, is_text) in enumerate((
            ("docm", True), ("pptm", True), ("xlsm", False), ("csv", False), ("tsv", False),
        )):
            with self.subTest(extension=extension):
                self.check_round_trip(extension, text_format=is_text, via_mcp=index % 2 == 0)

    def test_libreoffice_formats_create_edit_and_reopen(self):
        try:
            executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError:
            self.skipTest("LibreOffice is unavailable")
        for index, (extension, is_text) in enumerate((
            ("ppt", True), ("odt", True), ("odp", True), ("xls", False), ("ods", False),
        )):
            with self.subTest(extension=extension):
                self.check_round_trip(extension, text_format=is_text, via_mcp=index % 2 == 0)
        for extension in ("xls", "ods"):
            with self.subTest(recalculates=extension):
                data = blank_bytes(extension)
                for cell, kind, value in (("A1", "number", "7"), ("A2", "formula", "=A1*2"),
                                          ("A1", "clear", "")):
                    data = modify_document(extension, data, {
                        "sheet": "Sheet1", "cell": cell, "value_kind": kind, "value": value,
                    }, MAX_FILE)
                cells = read_workbook(extension, data)[0]["cells"]
                self.assertFalse(cells.get("A1", [""])[0])
                self.assertEqual(float(cells["A2"][0]), 0)

    def test_mcp_pastes_a_range_in_one_revision_and_keeps_a_workbook_formula_outside_it(self):
        for extension, sheet in (("xlsx", "Sheet1"), ("xlsm", "Sheet1"), ("csv", TABLE_NAME), ("tsv", TABLE_NAME)):
            with self.subTest(extension=extension):
                initial = self.call("create_blank_document", title="Range", extension=extension)
                doc, base = initial["document_id"], initial["version_id"]
                paste = {"operation": "paste_cells", "sheet": sheet, "cell": "B2",
                         "clipboard": '가\t"인용 ""값"""\n\t=1+1'}
                version = self.call("edit_revision", document_id=doc, base_version_id=base,
                                    edit=paste, reason="Paste a range")["version"]
                cells = view(doc, [version["id"]])["books"][0][0]["cells"]
                self.assertEqual(cells["B2"][0], "가")
                self.assertEqual(cells["C2"][0], '인용 "값"')
                self.assertNotIn("B3", cells)
                self.assertEqual(cells["C3"][:2], ["=1+1", None])
                self.assertEqual(version["status"], "pending")
        data = blank_bytes("xlsx")
        data = modify_document("xlsx", data, {"sheet": "Sheet1", "cell": "A1",
                               "value_kind": "formula", "value": "=3*2"}, MAX_FILE)
        edited = modify_document("xlsx", data, paste | {"sheet": "Sheet1"}, MAX_FILE)
        self.assertEqual(read_workbook("xlsx", edited)[0]["cells"]["A1"][1], "3*2")
        with self.assertRaisesRegex(ValueError, "1,000개"):
            modify_document("xlsx", data, paste | {"sheet": "Sheet1", "clipboard": "x\t" * 1000}, MAX_FILE)
        with self.assertRaisesRegex(ValueError, "셀 주소"):
            modify_document("xlsx", data, paste | {"sheet": "Sheet1", "cell": "XFD1048576"}, MAX_FILE)

    def test_macro_files_keep_all_unedited_package_parts(self):
        for extension, part in (("docm", "word/document.xml"), ("pptm", "ppt/slides/slide1.xml"),
                                ("xlsm", "xl/worksheets/sheet1.xml")):
            with self.subTest(extension=extension):
                source = io.BytesIO(blank_bytes(extension))
                with ZipFile(source, "a") as package:
                    package.writestr(part.split("/")[0] + "/vbaProject.bin", b"opaque VBA fixture")
                if extension == "xlsm":
                    fields = {"sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": "Updated"}
                else:
                    fields = {"operation": "edit_blocks", "changes": [{"id": 1, "text": "Updated"}]}
                data = modify_document(extension, source.getvalue(), fields, MAX_FILE)
                with ZipFile(source) as original, ZipFile(io.BytesIO(data)) as updated:
                    self.assertEqual(original.namelist(), updated.namelist())
                    self.assertEqual([name for name in original.namelist()
                                      if original.read(name) != updated.read(name)], [part])

    def test_table_edit_keeps_other_values_and_the_original_encoding(self):
        for extension, data in (
            ("csv", codecs.BOM_UTF16_BE + '한글,"쉼표,포함"\r\n'.encode("utf-16-be")),
            ("tsv", '한글\t"탭\t포함"\r\n'.encode("cp949")),
        ):
            with self.subTest(extension=extension):
                fields = {"sheet": TABLE_NAME, "cell": "A2", "value_kind": "text", "value": "=문자열"}
                edited = modify_document(extension, data, fields, MAX_FILE)
                self.assertEqual(table_rows(extension, edited), [table_rows(extension, data)[0], ["=문자열"]])
                self.assertTrue(edited.startswith(data))
                last = modify_document(extension, blank_bytes(extension),
                                       dict(fields, cell="A1"), MAX_FILE)
                cleared = modify_document(extension, last, dict(fields, cell="A1", value_kind="clear"), MAX_FILE)
                self.assertTrue(matches_format(extension, cleared))
                self.assertEqual(table_rows(extension, cleared), [[""]])
                with self.assertRaisesRegex(ValueError, "셀 한도"):
                    modify_document(extension, edited, dict(fields, cell="A1048576"), MAX_FILE)


class ExportFormatsTests(unittest.TestCase):
    def test_save_choices_cover_compatible_families(self):
        for source in ("hwp", "hwpx", "doc", "docx", "odt"):
            self.assertEqual(set(export_formats(source)), {"hwp", "hwpx", "doc", "docx", "odt", "pdf"})
        self.assertIn("ppt", export_formats("odp"))
        self.assertIn("xls", export_formats("ods"))
        self.assertIn("docx", export_formats("docm"))
        self.assertNotIn("docm", export_formats("docx"))
        self.assertEqual(set(export_formats("pdf")), {"pdf", "hwp", "hwpx"})

    def test_csv_and_tsv_keep_field_boundaries_and_excel_text(self):
        original = '"0042","=A1","탭\t포함","줄\n바꿈"\r\n'.encode()
        tsv = convert_format("csv", "tsv", original)
        self.assertEqual(convert_format("tsv", "csv", tsv), original)
        xlsx = convert_format("csv", "xlsx", original)
        self.assertEqual(convert_format("xlsx", "csv", xlsx), original)

    def test_workbook_exports_the_named_sheet(self):
        book = XlsxWriter()
        book.set_cell(book.add_sheet("First"), 0, 0, "first")
        book.set_cell(book.add_sheet("Current"), 1, 1, "current")
        data = book.to_bytes()
        self.assertEqual(convert_format("xlsx", "csv", data), b'"first"\r\n')
        self.assertEqual(convert_format("xlsx", "tsv", data, sheet="Current"), b'""\t""\r\n""\t"current"\r\n')
        with self.assertRaisesRegex(ValueError, "시트"):
            convert_format("xlsx", "csv", data, sheet="missing")

    def test_word_hangul_roundtrip_keeps_run_formats_and_table_merges(self):
        try:
            rhwp_command(require_current=True)
        except PreviewError:
            self.skipTest("rhwp 0.9.0+ is required")
        text = Paragraph([("첫 문단 ", Style()), ("강조", Style("Arial", 20, "334455", True, True, True))],
                         "center", heading=1)
        table = Table(2, 3, [
            Cell(0, 0, [Paragraph([("병합 표 머리", Style())])], row_span=2, col_span=2),
            Cell(0, 2, [Paragraph([("위쪽", Style())])]),
            Cell(1, 2, [Paragraph([("아래쪽", Style())])]),
        ])
        with tempfile.TemporaryDirectory() as directory:
            docx = word_output([text, table], Path(directory))
        for variant in ("hwpx", "hwp"):
            with self.subTest(variant=variant):
                output = convert_format("docx", variant, docx)
                self.assertTrue(matches_format(variant, output))
                xml = output if variant == "hwpx" else convert_format("hwp", "hwpx", output)
                for document in (hangul_blocks(xml), word_blocks(convert_format(variant, "docx", output))):
                    body = next(item for item in document if isinstance(item, Paragraph) and "첫 문단" in item.text())
                    self.assertEqual(body.align, "center")
                    self.assertEqual(body.heading, 1)
                    value, selected = body.runs[-1]
                    self.assertEqual(value, "강조")
                    self.assertEqual(selected, Style("Arial", 20, "334455", True, True, True))
                    grid = next(item for item in document if isinstance(item, Table))
                    merged = grid.grid()[1, 1]
                    self.assertEqual((merged.row_span, merged.col_span), (2, 2))
                    self.assertEqual(merged.paragraphs[0].text(), "병합 표 머리")
                    self.assertEqual(grid.grid()[1, 2].paragraphs[0].text(), "아래쪽")

    def test_legacy_and_open_document_targets_reopen(self):
        try:
            rhwp_command(require_current=True)
            executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError:
            self.skipTest("LibreOffice and rhwp are required")
        table = Table(2, 2, [
            Cell(0, 0, [Paragraph([("머리말", Style())])], col_span=2),
            Cell(1, 0, [Paragraph([("항목", Style())])]),
            Cell(1, 1, [Paragraph([("0042", Style())])]),
        ])
        with tempfile.TemporaryDirectory() as directory:
            docx = word_output([Paragraph([("Convertible 한글", Style())]), table], Path(directory))
        for source in ("doc", "odt"):
            original = convert_format("docx", source, docx)
            hangul = convert_format(source, "hwpx", original)
            result = convert_format("hwpx", source, hangul)
            self.assertTrue(matches_format(source, result))
            reopened = convert_format(source, "docx", result)
            blocks = word_blocks(reopened)
            self.assertIn("Convertible 한글", [block.text() for block in blocks if isinstance(block, Paragraph)])
            reopened_grid = next(block.grid() for block in blocks if isinstance(block, Table))
            self.assertEqual(reopened_grid[0, 1].col_span, 2)
            self.assertEqual(reopened_grid[1, 1].paragraphs[0].text(), "0042")
