import asyncio
import codecs
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

import store
from blank_documents import blank_bytes
from delimited import TABLE_NAME, table_rows
from desktop.bridge import content as version_content, edit, edit_contents, register, save_file, view
from editing import modify_document, parse_part, rewrite_package
from extract import matches_format
from mcp_server import server
from preview import BUNDLED_BIN, PreviewError, executable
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
            ("docm", True), ("pptm", True), ("xlsm", False), ("csv", False), ("tsv", False), ("odt", True),
        )):
            with self.subTest(extension=extension):
                self.check_round_trip(extension, text_format=is_text, via_mcp=index % 2 == 0)

    def test_libreoffice_formats_create_edit_and_reopen(self):
        try:
            executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError:
            self.skipTest("LibreOffice is unavailable")
        for extension, is_text in (
            ("ppt", True), ("odp", True), ("xls", False), ("ods", False),
        ):
            with self.subTest(extension=extension):
                self.check_round_trip(extension, text_format=is_text, via_mcp=extension in ("ppt", "odp", "ods"))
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

    def test_workbook_add_sheet_saves_and_reopens_without_touching_existing_sheets(self):
        for extension in ("xlsx", "xlsm"):
            with self.subTest(extension=extension):
                data = blank_bytes(extension)
                for address, kind, value in (("A1", "number", "7"), ("B1", "formula", "=A1*2")):
                    data = modify_document(extension, data, {
                        "operation": "edit_cell", "sheet": "Sheet1", "cell": address,
                        "value_kind": kind, "value": value,
                    }, MAX_FILE)
                data = modify_document(extension, data, {"operation": "add_sheet"}, MAX_FILE)
                stream = io.BytesIO(data)
                if extension == "xlsm":
                    with ZipFile(stream, "a") as package:
                        package.writestr("xl/vbaProject.bin", b"synthetic opaque VBA")
                data = stream.getvalue()
                source = store.DATABASE.parent / f"source.{extension}"
                source.write_bytes(data)
                doc = register(str(source), "Synthetic workbook")
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                before = view(doc, [base])["books"][0]
                self.assertEqual(before[0]["cells"]["A1"][0], "7")
                self.assertEqual(before[0]["cells"]["B1"][1], "A1*2")
                result = edit(doc, "main", base, {"operation": "add_sheet"}, "Add sheet")
                saved = source.with_stem("saved")
                self.assertEqual(save_file(doc, result["id"], saved, extension), extension)
                updated = saved.read_bytes()
                self.assertTrue(matches_format(extension, updated))
                expected = before + [{"name": "Sheet3", "cells": {}, "merges": []}]
                self.assertEqual(read_workbook(extension, updated), expected)
                self.assertEqual(view(doc, [base, result["id"]])["books"], [before, expected])
                self.assertEqual(source.read_bytes(), data)
                self.assertEqual(version_content(doc, base), data)
                with ZipFile(stream) as original, ZipFile(saved) as after:
                    changed = {path for path in original.namelist() if original.read(path) != after.read(path)}
                    self.assertEqual(changed, {"xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml"})
                    self.assertEqual(set(after.namelist()) - set(original.namelist()),
                                     {"xl/worksheets/sheet3.xml"})

    def test_workbook_add_sheet_avoids_name_id_and_part_collisions_without_resolving_external_target(self):
        workbook_path = "xl/workbook.xml"
        relations_path = "xl/_rels/workbook.xml.rels"
        with ZipFile(io.BytesIO(blank_bytes("xlsx"))) as package:
            workbook = parse_part(package, workbook_path)
            sheet = workbook.find("./{*}sheets/{*}sheet")
            sheet.set("name", "sHeEt1")
            sheet.set("sheetId", "4294967295")
            relations = parse_part(package, relations_path)
            end = etree.SubElement(relations, relations[0].tag, Id="rId77", TargetMode="External",
                                   Type="urn:synthetic-external", Target="https://example.invalid/data.xlsx")
            source = rewrite_package(package, {workbook_path: workbook, relations_path: relations},
                                     additions={"xl/worksheets/_rels/SHEET2.xml.rels": b"opaque orphan"})
        with patch("socket.socket.connect") as connect, patch("socket.getaddrinfo") as resolve, \
                patch("editing.convert_for_edit") as convert_edit, patch("workbook.convert_format") as convert_view:
            self.assertEqual([sheet["name"] for sheet in read_workbook("xlsx", source)], ["sHeEt1"])
            saved = modify_document("xlsx", source, {"operation": "add_sheet"}, MAX_FILE)
            self.assertEqual([sheet["name"] for sheet in read_workbook("xlsx", saved)], ["sHeEt1", "Sheet2"])
            for operation in (connect, resolve, convert_edit, convert_view):
                operation.assert_not_called()
        with ZipFile(io.BytesIO(saved)) as package:
            self.assertIn("xl/worksheets/sheet3.xml", package.namelist())
            updated = parse_part(package, workbook_path)
            self.assertEqual([sheet.get("sheetId") for sheet in updated.findall("./{*}sheets/{*}sheet")],
                             ["4294967295", "1"])
            updated = parse_part(package, relations_path)
            self.assertEqual(updated.find("./{*}Relationship[@Id='rId77']").attrib, end.attrib)
            self.assertEqual(len({entry.get("Id") for entry in updated}), len(updated))

    def test_workbook_add_sheet_rejects_structure_lock_and_unsupported_formats(self):
        path = "xl/workbook.xml"
        with ZipFile(io.BytesIO(blank_bytes("xlsx"))) as package:
            workbook = parse_part(package, path)
            protection = etree.Element(workbook.tag.replace("workbook", "workbookProtection"), lockStructure="1")
            sheets = workbook.find("{*}sheets")
            workbook.insert(workbook.index(sheets), protection)
            source = rewrite_package(package, {path: workbook})
        with self.assertRaisesRegex(ValueError, "통합 문서 구조가 보호"):
            modify_document("xlsx", source, {"operation": "add_sheet"}, MAX_FILE)
        for extension in ("xls", "ods", "csv", "tsv", "docx", "pdf"):
            with self.subTest(extension=extension), self.assertRaisesRegex(ValueError, "XLSX·XLSM"):
                modify_document(extension, b"", {"operation": "add_sheet"}, MAX_FILE)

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
