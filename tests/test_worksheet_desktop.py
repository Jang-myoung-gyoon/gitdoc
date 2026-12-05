import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from office_oxide import XlsxWriter

import store
from blank_documents import blank_bytes
from delimited import TABLE_NAME
from desktop.bridge import open_worksheet, preview_worksheet, register, save_file, save_worksheet
from desktop.exporting import convert_for_edit
from editing import PLAIN_SHEET, XLSX_RUST_ENV, modify_document, rust_worksheet_result
from extract import matches_format
from preview import BUNDLED_BIN, PreviewError, executable
from uploads import MAX_FILE
from workbook import read_workbook


SHEET_PART = "xl/worksheets/sheet1.xml"
STYLES_PART = "xl/styles.xml"
TABLE_PART = "xl/tables/table1.xml"
RELATIONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def cell(sheet, address, kind, value):
    return {"sheet": sheet, "cell": address, "value_kind": kind, "value": value}


def plain_workbook():
    writer = XlsxWriter()
    index = writer.add_sheet("Inputs")
    for col, value in enumerate((3, "old", "keep")):
        writer.set_cell(index, 0, col, value)
    return writer


def feature_workbook(*features):
    writer = XlsxWriter()
    writer.add_sheet("Inputs")
    if "font" in features:
        writer.set_cell_styled(0, 0, 0, "Before", True)
    elif "line break" in features:
        writer.set_cell(0, 0, 0, "Before\nEdit")
    elif "format" in features or "formula" in features:
        writer.set_cell(0, 0, 0, 3)
    else:
        writer.set_cell(0, 0, 0, "Before")
    writer.set_cell(0, 0, 2, "Keep")
    if "merge" in features:
        writer.merge_cells(0, 0, 0, 1, 2)
    if "table" in features:
        writer.set_cell(0, 1, 0, "Row")
    if "formula" in features:
        writer.set_formula(0, 0, 1, "A1*2")

    with ZipFile(io.BytesIO(writer.to_bytes())) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    sheet = etree.fromstring(parts[SHEET_PART])
    ns = f"{{{etree.QName(sheet).namespace}}}"
    if "format" in features:
        styles = etree.fromstring(parts[STYLES_PART])
        formats = styles.find(ns + "cellXfs")
        formats.set("count", "2")
        etree.SubElement(formats, ns + "xf", xfId="0", fontId="0", fillId="0",
                         borderId="0", numFmtId="2", applyNumberFormat="1")
        sheet.find(f".//{ns}c[@r='A1']").set("s", "1")
        parts[STYLES_PART] = etree.tostring(styles)
    if "formula" in features:
        formula = sheet.find(f".//{ns}c[@r='B1']")
        cache = formula.find(ns + "v")
        if cache is None:
            cache = etree.SubElement(formula, ns + "v")
        cache.text = "6"
    if "table" in features:
        tables = etree.SubElement(sheet, ns + "tableParts", count="1")
        etree.SubElement(tables, ns + "tablePart", {f"{{{RELATIONS}}}id": "rId1"})
        relationships = etree.Element("{http://schemas.openxmlformats.org/package/2006/relationships}Relationships")
        rel_ns = f"{{{etree.QName(relationships).namespace}}}"
        etree.SubElement(relationships, rel_ns + "Relationship", Id="rId1", Type=RELATIONS + "/table",
                         Target="../tables/table1.xml")
        parts["xl/worksheets/_rels/sheet1.xml.rels"] = etree.tostring(relationships)
        types = etree.fromstring(parts["[Content_Types].xml"])
        type_ns = f"{{{etree.QName(types).namespace}}}"
        etree.SubElement(types, type_ns + "Override", PartName="/" + TABLE_PART,
                         ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.table+xml")
        parts["[Content_Types].xml"] = etree.tostring(types)
        table = etree.Element(ns + "table", id="1", name="Table1", displayName="Table1", ref="A1:A2")
        columns = etree.SubElement(table, ns + "tableColumns", count="1")
        etree.SubElement(columns, ns + "tableColumn", id="1", name="Before")
        parts[TABLE_PART] = etree.tostring(table)
    parts[SHEET_PART] = etree.tostring(sheet)
    result = io.BytesIO()
    with ZipFile(result, "w") as package:
        for name, data in parts.items():
            package.writestr(name, data)
    return result.getvalue()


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

    @patch.dict(os.environ, {XLSX_RUST_ENV: "1"})
    def test_pilot_preview_save_and_reopen_keep_package_parts_and_neighbor(self):
        original = plain_workbook().to_bytes()
        doc, base = self.register("xlsx", original)
        before = open_worksheet(doc, base, pilot=True)
        self.assertEqual(before["pilot_cells"], ["A1", "B1", "C1"])
        changes = [cell("Inputs", "A1", "number", "7"), cell("Inputs", "B1", "text", "=LITERAL")]
        preview = preview_worksheet(doc, base, changes, 7)
        self.assertEqual((preview["generation"], preview["backend"]), (7, "office_oxide"))
        self.assertEqual(preview["values"], {"A1": "7", "B1": "=LITERAL"})
        self.assertEqual(open_worksheet(doc, base)[0]["cells"]["A1"][0], "3")
        with patch("editing.rust_worksheet_result", wraps=rust_worksheet_result) as writer:
            version = save_worksheet(doc, "main", base, changes)["id"]
            writer.assert_called_once()
        updated, (sheet,) = self.reopen(doc, version, "xlsx")
        self.assertEqual(sheet["cells"]["A1"][:2], ["7", None])
        self.assertEqual(sheet["cells"]["B1"][:2], ["=LITERAL", None])
        self.assertEqual(sheet["cells"]["C1"], before["sheets"][0]["cells"]["C1"])
        with ZipFile(io.BytesIO(original)) as first, ZipFile(io.BytesIO(updated)) as second:
            self.assertEqual(first.namelist(), second.namelist())
            self.assertEqual([part for part in first.namelist() if first.read(part) != second.read(part)],
                             [PLAIN_SHEET])
        doc, base = self.register("xlsx", updated)
        self.assertEqual(open_worksheet(doc, base), [sheet])

    @patch.dict(os.environ, {XLSX_RUST_ENV: "1"})
    def test_pilot_routes_unsupported_inputs_to_existing_writer_before_opening_oxide(self):
        formula = plain_workbook()
        formula.set_formula(0, 0, 3, "A1*2")
        multiple = plain_workbook()
        multiple.add_sheet("Notes")
        styled = io.BytesIO()
        with ZipFile(io.BytesIO(plain_workbook().to_bytes())) as before, ZipFile(styled, "w") as after:
            for name in before.namelist():
                data = before.read(name)
                if name == "xl/styles.xml":
                    data = data.replace(b'<sz val="11"/>', b'<sz val="14"/>')
                after.writestr(name, data)
        for name, extension, data in [
            ("formula", "xlsx", formula.to_bytes()),
            ("multiple", "xlsx", multiple.to_bytes()),
            ("style", "xlsx", styled.getvalue()),
            ("macro", "xlsm", blank_bytes("xlsm")),
        ]:
            with self.subTest(name=name), patch("editing.EditableDocument") as engine:
                path = self.folder / f"{name}.{extension}"
                path.write_bytes(data)
                doc = register(str(path), name)
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                opened = open_worksheet(doc, base, pilot=True)
                self.assertEqual(opened["pilot_cells"], [])
                sheet = opened["sheets"][0]["name"]
                version = save_worksheet(doc, "main", base, [cell(sheet, "A1", "number", "7")])["id"]
                self.assertEqual(open_worksheet(doc, version)[0]["cells"]["A1"][0], "7")
                engine.from_bytes.assert_not_called()

    @patch.dict(os.environ, {XLSX_RUST_ENV: "1"})
    def test_pilot_rejects_inexact_round_trip_and_preserves_number_literal(self):
        doc, base = self.register("xlsx", plain_workbook().to_bytes())
        changes = [cell("Inputs", "A1", "number", "7.00")]
        preview = preview_worksheet(doc, base, changes, 1)
        self.assertEqual(preview["backend"], "fallback")
        self.assertEqual(preview["fallback"], "result-mismatch")
        self.assertEqual(preview["values"], {"A1": "7.00"})
        version = save_worksheet(doc, "main", base, changes)["id"]
        self.assertEqual(open_worksheet(doc, version)[0]["cells"]["A1"][0], "7.00")

    @patch.dict(os.environ, {XLSX_RUST_ENV: "1"})
    def test_plain_sheet_uses_existing_writer_for_formula_new_cell_and_disjoint_edits(self):
        doc, base = self.register("xlsx", plain_workbook().to_bytes())
        with patch("editing.EditableDocument") as engine:
            for edits in (
                [cell("Inputs", "B1", "formula", "=A1*2")],
                [cell("Inputs", "D1", "text", "new cell")],
                [cell("Inputs", "A1", "number", "4"), cell("Inputs", "C1", "text", "changed")],
            ):
                with self.subTest(edits=edits):
                    self.assertEqual(preview_worksheet(doc, base, edits, 1)["fallback"], "out-of-scope")
            engine.from_bytes.assert_not_called()

    @patch.dict(os.environ, {XLSX_RUST_ENV: "0"})
    def test_xlsx_features_preserve_structure_on_save_and_reopen(self):
        cases = (
            (("font",), "A1", "text", "After"),
            (("line break",), "A1", "text", "First\nSecond"),
            (("merge",), "A1", "text", "After"),
            (("table",), "A2", "text", "After"),
            (("format",), "A1", "number", "7.25"),
            (("font", "table"), "A2", "text", "After"),
        )
        for features, address, kind, value in cases:
            with self.subTest(features=features):
                source = feature_workbook(*features)
                doc, base = self.register("xlsx", source)
                (before,) = open_worksheet(doc, base)
                if "merge" in features:
                    self.assertEqual(before["merges"], ["A1:B1"])
                    with self.assertRaisesRegex(ValueError, "병합 셀"):
                        save_worksheet(doc, "main", base, [cell("Inputs", "B1", "text", "Invalid")])
                version = save_worksheet(doc, "main", base, [cell("Inputs", address, kind, value)])["id"]
                saved, _ = self.reopen(doc, version, "xlsx")
                reopened_doc, reopened_base = self.register("xlsx", saved)
                (after,) = open_worksheet(reopened_doc, reopened_base)
                expected_cells = dict(before["cells"])
                expected_cells[address] = [value, None, before["cells"][address][2], kind]
                self.assertEqual(after["cells"], expected_cells)
                self.assertEqual(after["merges"], before["merges"])
                if "font" in features:
                    self.assertTrue(after["cells"]["A1"][2]["bold"])
                if "line break" in features:
                    self.assertEqual(before["cells"]["A1"][0], "Before\nEdit")
                if "format" in features:
                    self.assertEqual(after["cells"][address][2]["format"], "2")
                with ZipFile(io.BytesIO(source)) as original, ZipFile(io.BytesIO(saved)) as reopened:
                    self.assertCountEqual(reopened.namelist(), original.namelist())
                    for part in original.namelist():
                        if part != SHEET_PART:
                            self.assertEqual(reopened.read(part), original.read(part), part)
                    original_sheet = etree.fromstring(original.read(SHEET_PART))
                    reopened_sheet = etree.fromstring(reopened.read(SHEET_PART))
                    for root in (original_sheet, reopened_sheet):
                        edited = root.find(f".//{{*}}c[@r='{address}']")
                        edited.getparent().remove(edited)
                    self.assertEqual(etree.tostring(reopened_sheet, method="c14n"),
                                     etree.tostring(original_sheet, method="c14n"))
                    if "table" in features:
                        table = etree.fromstring(reopened.read(TABLE_PART))
                        self.assertEqual(table.get("ref"), "A1:A2")
                        self.assertEqual(table.find("./{*}tableColumns/{*}tableColumn").get("name"), "Before")

    @patch.dict(os.environ, {XLSX_RUST_ENV: "0"})
    def test_xlsx_formula_edit_preserves_reference_and_removes_previous_cache(self):
        for formula, result in (("A1*3", "9"), ('INDIRECT("A1")', "3")):
            with self.subTest(formula=formula):
                doc, base = self.register("xlsx", feature_workbook("formula"))
                self.assertEqual(open_worksheet(doc, base)[0]["cells"]["B1"][:2], ["6", "A1*2"])
                edit = cell("Inputs", "B1", "formula", "=" + formula)
                version = save_worksheet(doc, "main", base, [edit])["id"]
                saved, _ = self.reopen(doc, version, "xlsx")
                reopened_doc, reopened_base = self.register("xlsx", saved)
                (after,) = open_worksheet(reopened_doc, reopened_base)
                self.assertEqual(after["cells"]["A1"][0], "3")
                with ZipFile(io.BytesIO(saved)) as package:
                    sheet = etree.fromstring(package.read(SHEET_PART))
                    edited = sheet.find(".//{*}c[@r='B1']")
                    self.assertEqual(edited.findtext("{*}f"), formula)
                    cache = edited.findtext("{*}v")
                    self.assertIn(cache, (None, result))
                    self.assertEqual(after["cells"]["B1"][:2], [cache, formula])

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
