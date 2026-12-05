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
from app import app
from blank_documents import blank_bytes
from delimited import TABLE_NAME
from desktop.bridge import open_worksheet, preview_worksheet, register, save_file, save_worksheet, view
from desktop.exporting import convert_for_edit
from editing import OPC_REL, OPC_TYPE, PLAIN_SHEET, XLSX_RUST_ENV, modify_document, rust_worksheet_result
from extract import matches_format
from formats import MACRO_CONTENT_TYPES
from preview import BUNDLED_BIN, PreviewError, convert_once, executable
from uploads import MAX_FILE
from workbook import read_workbook


def cell(sheet, address, kind, value):
    return {"sheet": sheet, "cell": address, "value_kind": kind, "value": value}


def plain_workbook():
    writer = XlsxWriter()
    index = writer.add_sheet("Inputs")
    for col, value in enumerate((3, "old", "keep")):
        writer.set_cell(index, 0, col, value)
    return writer


WORKBOOK = "xl/workbook.xml"
WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
VISIBLE_SHEET = "xl/worksheets/sheet1.xml"
MANIFEST = "[Content_Types].xml"
VBA_PART = "xl/vbaProject.bin"
VBA_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
VBA_DATA = b"synthetic opaque VBA project\x00\xff"
OFFICE_REGISTRY = "{http://openoffice.org/2001/registry}"


def package_parts(data):
    with ZipFile(io.BytesIO(data)) as package:
        if package.testzip() is not None:
            raise AssertionError("Invalid workbook ZIP CRC")
        parts = {name: package.read(name) for name in package.namelist()}
        if len(parts) != len(package.namelist()):
            raise AssertionError("Duplicate workbook ZIP member")
        return parts


def preservation_fixture(extension):
    writer = XlsxWriter()
    visible = writer.add_sheet("Inputs")
    hidden = writer.add_sheet("Hidden")
    very_hidden = writer.add_sheet("VeryHidden")
    protected = writer.add_sheet("Protected")
    writer.set_cell(visible, 0, 0, 3)
    writer.set_formula(visible, 0, 1, "Hidden!A1+VeryHidden!A1+Protected!A1")
    writer.set_cell(hidden, 0, 0, 6)
    writer.set_cell(very_hidden, 0, 0, 11)
    writer.set_cell(protected, 0, 0, 20)
    parts = package_parts(writer.to_bytes())

    workbook = etree.fromstring(parts[WORKBOOK])
    sheets = workbook.findall("./{*}sheets/{*}sheet")
    sheets[1].set("state", "hidden")
    sheets[2].set("state", "veryHidden")
    parts[WORKBOOK] = etree.tostring(workbook)
    protected_path = "xl/worksheets/sheet4.xml"
    sheet = etree.fromstring(parts[protected_path])
    protection = etree.Element(f"{{{etree.QName(sheet).namespace}}}sheetProtection", sheet="1")
    sheet.find("{*}sheetData").addnext(protection)
    parts[protected_path] = etree.tostring(sheet)

    if extension == "xlsm":
        types = etree.fromstring(parts[MANIFEST])
        main = types.find(f"./{{*}}Override[@PartName='/{WORKBOOK}']")
        main.set("ContentType", MACRO_CONTENT_TYPES[extension])
        etree.SubElement(types, OPC_TYPE + "Default", Extension="bin",
                         ContentType="application/vnd.ms-office.vbaProject")
        parts[MANIFEST] = etree.tostring(types)
        relationships = etree.fromstring(parts[WORKBOOK_RELS])
        etree.SubElement(relationships, OPC_REL + "Relationship",
                         Id="rIdGitDocSyntheticVba", Type=VBA_REL, Target="vbaProject.bin")
        parts[WORKBOOK_RELS] = etree.tostring(relationships)
        parts[VBA_PART] = VBA_DATA

    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        for name, data in parts.items():
            package.writestr(name, data)
    return output.getvalue()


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

    def test_ooxml_roundtrip_preserves_hidden_and_protected_sheets(self):
        for extension in ("xlsx", "xlsm"):
            with self.subTest(extension=extension):
                source = preservation_fixture(extension)
                doc, base = self.register(extension, source)
                original = {sheet["name"]: sheet for sheet in open_worksheet(doc, base)}
                self.assertEqual(list(original), ["Inputs", "Protected"])
                self.assert_visible_sheets(doc, base)
                self.assertEqual(original["Inputs"]["cells"]["A1"][:2], ["3", None])
                self.assertEqual(original["Inputs"]["cells"]["B1"][1],
                                 "Hidden!A1+VeryHidden!A1+Protected!A1")
                self.assertTrue(original["Protected"]["protected"])
                self.assertEqual(original["Protected"]["cells"]["A1"][:2], ["20", None])

                change = cell("Inputs", "A1", "number", "7")
                blocked = cell("Protected", "A1", "number", "8")
                with self.assertRaisesRegex(ValueError, "보호된 시트"):
                    save_worksheet(doc, "main", base, [change, blocked])
                self.assertEqual({sheet["name"]: sheet for sheet in open_worksheet(doc, base)}, original)
                version = save_worksheet(doc, "main", base, [change])["id"]
                self.assertEqual(version, base + 1)

                path = self.folder / f"saved.{extension}"
                self.assertEqual(save_file(doc, version, path, extension), extension)
                reopened = register(str(path), "Reopened synthetic workbook")
                with store.database(readonly=True) as db:
                    reopened_version = store.find_document(db, reopened)["current_id"]
                edited = {sheet["name"]: sheet for sheet in open_worksheet(reopened, reopened_version)}
                self.assert_visible_sheets(reopened, reopened_version)
                self.assertEqual(edited["Inputs"]["cells"]["A1"][:2], ["7", None])
                original["Inputs"]["cells"]["A1"][0] = "7"
                self.assertEqual(edited, original)
                self.assertEqual((self.folder / f"source.{extension}").read_bytes(), source)

                before, after = package_parts(source), package_parts(path.read_bytes())
                self.assertEqual(before.keys(), after.keys())
                for name in before.keys() - {VISIBLE_SHEET}:
                    with self.subTest(part=name):
                        self.assertEqual(after[name], before[name])
                expected_sheet = etree.fromstring(before[VISIBLE_SHEET])
                expected_sheet.find(".//{*}c[@r='A1']/{*}v").text = "7"
                self.assertEqual(etree.tostring(etree.fromstring(after[VISIBLE_SHEET])),
                                 etree.tostring(expected_sheet))

    def assert_visible_sheets(self, doc, version):
        desktop_book, = view(doc, [version])["books"]
        response = app.test_client().get(f"/documents/{doc}/versions/{version}/workbook")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["sheets"], app.json.loads(app.json.dumps(desktop_book)))
        self.assertEqual([sheet["name"] for sheet in desktop_book], ["Inputs", "Protected"])

    def test_xlsm_roundtrip_preserves_vba_bytes_relationship_and_content_types(self):
        source = preservation_fixture("xlsm")
        with (patch("preview.run_office_converter") as preview_converter,
              patch("desktop.exporting.run_office_converter") as export_converter):
            doc, base = self.register("xlsm", source)
            self.assert_visible_sheets(doc, base)
            self.assertEqual(open_worksheet(doc, base)[0]["cells"]["A1"][0], "3")
            version = save_worksheet(doc, "main", base, [cell("Inputs", "A1", "text", "literal")])["id"]
            saved, sheets = self.reopen(doc, version, "xlsm")
        preview_converter.assert_not_called()
        export_converter.assert_not_called()
        self.assertEqual(sheets[0]["cells"]["A1"][:2], ["literal", None])
        original, result = package_parts(source), package_parts(saved)
        self.assertEqual(result[VBA_PART], VBA_DATA)
        self.assertEqual(result[WORKBOOK_RELS], original[WORKBOOK_RELS])
        self.assertEqual(result[MANIFEST], original[MANIFEST])

    def test_xlsm_preview_disables_active_content_in_isolated_converter_profile(self):
        source = self.folder / "source.xlsm"
        source.write_bytes(preservation_fixture("xlsm"))
        with (patch("preview.executable", return_value="soffice"),
              patch("preview.office_replacements", return_value={}),
              patch("preview.font_environment", return_value={}),
              patch("preview.run_office_converter") as convert):
            convert_once(source, source.with_suffix(".pdf"), "xlsm")
        convert.assert_called_once()
        _, args, profile, *_ = convert.call_args.args
        self.assertIn("--headless", args)
        self.assertEqual(Path(args[-1]), source)
        settings = etree.parse(profile / "user/registrymodifications.xcu")
        scripting = settings.find(f"./item[@{OFFICE_REGISTRY}path='/org.openoffice.Office.Common/Security/Scripting']")
        self.assertEqual({prop.get(OFFICE_REGISTRY + "name"): prop.findtext("value") for prop in scripting}, {
            "MacroSecurityLevel": "3", "DisableMacrosExecution": "true", "DisableActiveContent": "true",
        })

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
