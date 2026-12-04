import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from office_oxide import XlsxWriter

import store
from blank_documents import blank_bytes
from delimited import TABLE_NAME
from desktop.bridge import open_worksheet, register, save_file, save_worksheet
from desktop.exporting import convert_for_edit
from editing import modify_document
from extract import matches_format
from preview import BUNDLED_BIN, PreviewError, executable
from uploads import MAX_FILE
from workbook import read_workbook


def cell(sheet, address, kind, value):
    return {"sheet": sheet, "cell": address, "value_kind": kind, "value": value}


class WorksheetDesktopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gitdoc-worksheet-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        database = patch.object(store, "DATABASE", self.folder / "gitdoc-ui-qa.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        store.initialize()

    def register(self, extension, source):
        path = self.folder / f"source.{extension}"
        path.write_bytes(source)
        doc = register(str(path), "Synthetic workbook")
        with store.database(readonly=True) as db:
            return doc, store.find_document(db, doc)["current_id"]

    def reopen(self, doc, version, extension):
        path = self.folder / f"saved.{extension}"
        self.assertEqual(save_file(doc, version, path, extension), extension)
        data = path.read_bytes()
        self.assertTrue(matches_format(extension, data))
        return data, read_workbook(extension, data, for_edit=True)

    def test_native_batch_saves_across_sheets_and_keeps_neighbors(self):
        writer = XlsxWriter()
        writer.add_sheet("Inputs")
        writer.add_sheet("Notes")
        source = modify_document("xlsx", writer.to_bytes(), cell("Inputs", "A1", "formula", "=3*2"), MAX_FILE)
        doc, base = self.register("xlsx", source)
        self.assertEqual([sheet["name"] for sheet in open_worksheet(doc, base)], ["Inputs", "Notes"])
        changes = [cell("Inputs", "B1", "number", "7"), cell("Notes", "C1", "text", "Updated")]
        with self.assertRaisesRegex(ValueError, "시트를 찾을 수 없습니다"):
            save_worksheet(doc, "main", base, changes + [cell("Missing", "A1", "text", "invalid")])
        version = save_worksheet(doc, "main", base, changes)["id"]
        self.assertEqual(version, base + 1)
        _, (inputs, notes) = self.reopen(doc, version, "xlsx")
        self.assertEqual(inputs["cells"]["A1"][1], "3*2")
        self.assertEqual(inputs["cells"]["B1"][:2], ["7", None])
        self.assertEqual(notes["cells"]["C1"][0], "Updated")
        self.assertNotIn("B1", open_worksheet(doc, base)[0]["cells"])

    def test_xlsm_save_copies_vba_and_preserves_adjacent_formula(self):
        source = io.BytesIO(blank_bytes("xlsm"))
        with ZipFile(source, "a") as package:
            package.writestr("xl/vbaProject.bin", b"synthetic opaque VBA data")
        source = modify_document("xlsm", source.getvalue(), cell("Sheet1", "A1", "formula", "=3*2"), MAX_FILE)
        doc, base = self.register("xlsm", source)
        version = save_worksheet(doc, "main", base, [cell("Sheet1", "A2", "text", "literal")])["id"]
        saved, (sheet,) = self.reopen(doc, version, "xlsm")
        self.assertEqual(sheet["cells"]["A1"][1], "3*2")
        self.assertEqual(sheet["cells"]["A2"][0], "literal")
        with ZipFile(io.BytesIO(source)) as before, ZipFile(io.BytesIO(saved)) as after:
            self.assertEqual(before.namelist(), after.namelist())
            for path in before.namelist():
                if not path.startswith("xl/worksheets/") and path != "xl/workbook.xml":
                    self.assertEqual(before.read(path), after.read(path))

    def test_csv_and_tsv_save_with_literal_fields_and_same_row_order(self):
        for extension, sep in (("csv", ","), ("tsv", "\t")):
            with self.subTest(extension=extension):
                doc, base = self.register(extension, f"First{sep}7\r\nSecond{sep}8\r\n".encode())
                version = save_worksheet(doc, "main", base, [
                    cell(TABLE_NAME, "B1", "text", '=text"with quotes"'),
                    cell(TABLE_NAME, "B2", "clear", ""),
                ])["id"]
                _, (sheet,) = self.reopen(doc, version, extension)
                self.assertEqual(sheet["cells"]["B1"][:2], ['=text"with quotes"', None])
                self.assertNotIn("B2", sheet["cells"])
                self.assertEqual([sheet["cells"][row][0] for row in ("A1", "A2")], ["First", "Second"])

    def test_xls_and_ods_expose_and_preserve_formulas_through_round_trip(self):
        try:
            executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError:
            self.skipTest("LibreOffice is unavailable")
        source = blank_bytes("xlsx")
        for edit in (cell("Sheet1", "A1", "number", "7"), cell("Sheet1", "A2", "formula", "=A1*2")):
            source = modify_document("xlsx", source, edit, MAX_FILE)
        for extension in ("xls", "ods"):
            with self.subTest(extension=extension):
                doc, base = self.register(extension, convert_for_edit("xlsx", extension, source))
                self.assertEqual(open_worksheet(doc, base)[0]["cells"]["A2"][1], "A1*2")
                version = save_worksheet(doc, "main", base, [
                    cell("Sheet1", "A1", "number", "9"),
                    cell("Sheet1", "B2", "text", "Saved"),
                ])["id"]
                _, (sheet,) = self.reopen(doc, version, extension)
                self.assertEqual(sheet["cells"]["A2"][1], "A1*2")
                self.assertEqual(float(sheet["cells"]["A2"][0]), 18)
                self.assertEqual(sheet["cells"]["B2"][0], "Saved")
