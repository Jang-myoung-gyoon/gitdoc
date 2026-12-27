import io
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from office_oxide import XlsxWriter

import store
from qa.engine_contracts.document_repository import document_repository
from app import app
from blank_documents import blank_bytes
from delimited import TABLE_NAME
from desktop.bridge import open_worksheet, preview_worksheet, register, save_file, save_worksheet, view
from desktop.exporting import convert_for_edit
from editing import (
    OPC_REL, OPC_TYPE, PLAIN_SHEET, XLSX_RUST_ENV, modify_document, rust_worksheet_result,
    verify_workbook_preservation,
)
from extract import matches_format
from formats import MACRO_CONTENT_TYPES
from preview import convert_once, executable
from qa.engine_contracts.office_converter import SYNTHETIC_SOFFICE, office_converter_double
from uploads import MAX_FILE
from workbook import ODS_DIRECT_READ_ENV, active_sheet, read_workbook


SHEET_PART = "xl/worksheets/sheet1.xml"
STYLES_PART = "xl/styles.xml"
TABLE_PART = "xl/tables/table1.xml"
RELATIONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORKBOOK = "xl/workbook.xml"
WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
MANIFEST = "[Content_Types].xml"
VBA_PART = "xl/vbaProject.bin"
VBA_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
VBA_DATA = b"synthetic opaque VBA project\x00\xff"
OFFICE_REGISTRY = "{http://openoffice.org/2001/registry}"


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


CHART_PART = "xl/charts/chart1.xml"
CHART_DATA = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
              b'<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
              b'<c:chart><c:plotArea><c:layout/></c:plotArea></c:chart></c:chartSpace>')


def active_fixture(active_tab, extension="xlsx", *, vba_target=None):
    """Build a workbook whose stored active tab differs from the first sheet."""
    writer = XlsxWriter()
    inputs = writer.add_sheet("Inputs")
    hidden = writer.add_sheet("Hidden")
    report = writer.add_sheet("Report")
    writer.set_cell(inputs, 0, 0, 3)
    writer.set_formula(inputs, 0, 1, "Hidden!A1*2")
    writer.set_cell(hidden, 0, 0, 5)
    writer.set_cell(report, 0, 0, "Total")
    writer.set_cell(report, 0, 1, 10)
    writer.set_cell(report, 0, 2, "Keep")
    parts = package_parts(writer.to_bytes())

    workbook = etree.fromstring(parts[WORKBOOK])
    ns = f"{{{etree.QName(workbook).namespace}}}"
    sheets = workbook.find(ns + "sheets")
    sheets[1].set("state", "hidden")
    views = workbook.find(ns + "bookViews")
    if views is None:
        views = etree.Element(ns + "bookViews")
        sheets.addprevious(views)
    book_view = views.find(ns + "workbookView")
    if book_view is None:
        book_view = etree.SubElement(views, ns + "workbookView")
    book_view.set("activeTab", str(active_tab))
    parts[WORKBOOK] = etree.tostring(workbook)

    types = etree.fromstring(parts[MANIFEST])
    etree.SubElement(types, OPC_TYPE + "Override", PartName="/" + CHART_PART,
                     ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml")
    if extension == "xlsm":
        main = types.find(f"./{{*}}Override[@PartName='/{WORKBOOK}']")
        main.set("ContentType", MACRO_CONTENT_TYPES[extension])
        etree.SubElement(types, OPC_TYPE + "Default", Extension="bin",
                         ContentType="application/vnd.ms-office.vbaProject")
        relationships = etree.fromstring(parts[WORKBOOK_RELS])
        etree.SubElement(relationships, OPC_REL + "Relationship", Id="rIdGitDocSyntheticVba",
                         Type=VBA_REL, Target=vba_target or "vbaProject.bin")
        parts[WORKBOOK_RELS] = etree.tostring(relationships)
        parts[VBA_PART] = VBA_DATA
    parts[MANIFEST] = etree.tostring(types)
    parts[CHART_PART] = CHART_DATA

    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        for name, data in parts.items():
            package.writestr(name, data)
    return output.getvalue()


@contextmanager
def office_process_record():
    """Record converter discovery, fallback calls and spawned processes during a workbook flow."""
    with ExitStack() as stack:
        record = {
            "discovery": [stack.enter_context(patch(target, wraps=executable))
                          for target in ("preview.executable", "desktop.exporting.executable")],
            "fallback": [stack.enter_context(patch(target))
                         for target in ("preview.run_office_converter", "desktop.exporting.run_office_converter",
                                        "editing.convert_for_edit", "workbook.convert_for_edit",
                                        "workbook.convert_format")],
            "process": stack.enter_context(patch("subprocess.Popen", wraps=subprocess.Popen)),
        }
        yield record


def office_processes(record):
    return [call for call in record["process"].call_args_list
            if any(name in str(call.args[0] if call.args else call.kwargs.get("args")).lower()
                   for name in ("soffice", "libreoffice", "unoconv"))]


class WorksheetDesktopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gitdoc-worksheet-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        database = patch.object(store, "DATABASE", self.folder / "gitdoc-ui-qa.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        self.enterContext(document_repository())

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
                for name in before.keys() - {SHEET_PART}:
                    with self.subTest(part=name):
                        self.assertEqual(after[name], before[name])
                expected_sheet = etree.fromstring(before[SHEET_PART])
                expected_sheet.find(".//{*}c[@r='A1']/{*}v").text = "7"
                self.assertEqual(etree.tostring(etree.fromstring(after[SHEET_PART])),
                                 etree.tostring(expected_sheet))

    def assert_visible_sheets(self, doc, version):
        desktop_book, = view(doc, [version])["books"]
        response = app.test_client().get(f"/documents/{doc}/versions/{version}/workbook")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["sheets"], app.json.loads(app.json.dumps(desktop_book)))
        self.assertEqual([sheet["name"] for sheet in desktop_book], ["Inputs", "Protected"])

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

    def test_active_sheet_follows_stored_tab_and_skips_hidden_sheets(self):
        for tab, expected in ((0, "Inputs"), (1, "Inputs"), (2, "Report"), (9, "Inputs")):
            with self.subTest(tab=tab):
                self.assertEqual(active_sheet("xlsx", active_fixture(tab)), expected)
        self.assertEqual(active_sheet("xlsm", active_fixture(2, "xlsm")), "Report")
        self.assertIsNone(active_sheet("csv", b"a,b\r\n"))
        self.assertIsNone(active_sheet("xlsx", b"not a workbook"))

    def test_ooxml_active_sheet_edit_saves_and_reopens_without_office_converter(self):
        report = "xl/worksheets/sheet3.xml"
        for extension in ("xlsx", "xlsm"):
            with self.subTest(extension=extension), office_process_record() as record:
                source = active_fixture(2, extension)
                path = self.folder / f"active.{extension}"
                path.write_bytes(source)
                doc = register(str(path), "Synthetic active sheet")
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                shown = view(doc, [base])
                self.assertEqual(shown["active_sheet"], "Report")
                self.assertEqual([sheet["name"] for sheet in shown["books"][0]], ["Inputs", "Report"])
                opened = {sheet["name"]: sheet for sheet in open_worksheet(doc, base, pilot=True)["sheets"]}
                self.assertEqual(opened["Report"]["cells"]["B1"][:2], ["10", None])

                version = save_worksheet(doc, "main", base, [cell("Report", "B1", "number", "12")])["id"]
                saved, sheets = self.reopen(doc, version, extension)
                reopened = register(str(self.folder / f"saved.{extension}"), "Reopened active sheet")
                with store.database(readonly=True) as db:
                    head = store.find_document(db, reopened)["current_id"]
                after = view(reopened, [head])
                self.assertEqual(after["active_sheet"], "Report")

            for mock in record["discovery"] + record["fallback"]:
                mock.assert_not_called()
            self.assertEqual(office_processes(record), [])
            by_name = {sheet["name"]: sheet for sheet in sheets}
            self.assertEqual(by_name["Report"]["cells"]["B1"][:2], ["12", None])
            self.assertEqual(by_name["Report"]["cells"]["C1"], opened["Report"]["cells"]["C1"])
            self.assertEqual(by_name["Inputs"]["cells"]["B1"][1], "Hidden!A1*2")
            self.assertEqual(by_name["Hidden"]["cells"]["A1"][:2], ["5", None])
            self.assertEqual(path.read_bytes(), source)

            before, result = package_parts(source), package_parts(saved)
            self.assertEqual(list(before), list(result))
            self.assertLessEqual({name for name in before if before[name] != result[name]}, {report, WORKBOOK})
            self.assertEqual(result[CHART_PART], CHART_DATA)
            for node in ("{*}sheets", "{*}bookViews"):
                self.assertEqual(etree.tostring(etree.fromstring(result[WORKBOOK]).find(node), method="c14n"),
                                 etree.tostring(etree.fromstring(before[WORKBOOK]).find(node), method="c14n"))
            if extension == "xlsm":
                self.assertEqual(result[VBA_PART], VBA_DATA)
                self.assertEqual(result[WORKBOOK_RELS], before[WORKBOOK_RELS])
                self.assertEqual(result[MANIFEST], before[MANIFEST])

    def test_xlsm_with_broken_vba_relationship_is_not_saved(self):
        for label, target in (("missing", "missingProject.bin"), ("outside", "../outside/vbaProject.bin")):
            with self.subTest(target=target):
                source = active_fixture(2, "xlsm", vba_target=target)
                path = self.folder / f"broken-{label}.xlsm"
                path.write_bytes(source)
                doc = register(str(path), "Broken VBA link")
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                with self.assertRaisesRegex(ValueError, "VBA 프로젝트 관계"):
                    save_worksheet(doc, "main", base, [cell("Report", "B1", "number", "12")])
                with store.database(readonly=True) as db:
                    self.assertEqual(store.find_document(db, doc)["current_id"], base)
                self.assertEqual(path.read_bytes(), source)

    def test_preservation_gate_rejects_changes_outside_edited_parts(self):
        source = active_fixture(2, "xlsm")
        parts = package_parts(source)
        for name, data in ((CHART_PART, CHART_DATA.replace(b"layout", b"Layout")),
                           (VBA_PART, VBA_DATA[::-1]),
                           (WORKBOOK, parts[WORKBOOK].replace(b'state="hidden"', b""))):
            with self.subTest(part=name):
                tampered = io.BytesIO()
                with ZipFile(tampered, "w") as package:
                    for part, content in parts.items():
                        package.writestr(part, data if part == name else content)
                with ZipFile(io.BytesIO(source)) as original, self.assertRaisesRegex(ValueError, "보존할 수 없어"):
                    verify_workbook_preservation(original, tampered.getvalue(), {"xl/worksheets/sheet3.xml", WORKBOOK}
                                                 if name == WORKBOOK else {"xl/worksheets/sheet3.xml"})
        with ZipFile(io.BytesIO(source)) as original:
            verify_workbook_preservation(original, source, set())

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
        # The soffice child is a double here. The recalculated value and the stored XLS
        # BIFF read run on real LibreOffice in qa/engine_contracts/office_regressions.
        self.enterContext(patch.dict(os.environ, {ODS_DIRECT_READ_ENV: ""}))
        converter = self.enterContext(office_converter_double())
        source = blank_bytes("xlsx")
        for edit in (cell("Sheet1", "A1", "number", "7"), cell("Sheet1", "A2", "formula", "=A1*2")):
            source = modify_document("xlsx", source, edit, MAX_FILE)
        edits = [cell("Sheet1", "A1", "number", "9"), cell("Sheet1", "B2", "text", "Saved")]
        with self.subTest(extension="ods"):
            doc, base = self.register("ods", convert_for_edit("xlsx", "ods", source))
            self.assertEqual(open_worksheet(doc, base)[0]["cells"]["A2"][1], "A1*2")
            start = len(converter.calls)
            version = save_worksheet(doc, "main", base, edits)["id"]
            _, (sheet,) = self.reopen(doc, version, "ods")
            self.assertEqual(sheet["cells"]["A2"][1], "A1*2")
            self.assertEqual(sheet["cells"]["B2"][0], "Saved")
            saves = [call for call in converter.calls[start:] if call.source == "xlsx"]
            self.assertTrue(saves)
            self.assertEqual({(call.target, call.recalculate) for call in saves}, {("ods", True)})
        with self.subTest(extension="xls"):
            data = convert_for_edit("xlsx", "xls", source)
            self.assertTrue(matches_format("xls", data))
            self.assertEqual(read_workbook("xls", data, for_edit=True)[0]["cells"]["A2"][1], "A1*2")
            start = len(converter.calls)
            for edit in edits:
                data = modify_document("xls", data, edit, MAX_FILE)
            sheet = read_workbook("xls", data, for_edit=True)[0]
            self.assertEqual(sheet["cells"]["A2"][1], "A1*2")
            self.assertEqual(sheet["cells"]["B2"][0], "Saved")
            saves = [call for call in converter.calls[start:] if call.source == "xlsx"]
            self.assertEqual({(call.target, call.recalculate) for call in saves}, {("xls", True)})
        self.assertEqual(converter.unsupported, [])
        self.assertEqual({call.command for call in converter.calls}, {SYNTHETIC_SOFFICE})
