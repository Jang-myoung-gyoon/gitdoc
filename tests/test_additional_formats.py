import asyncio
import codecs
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from lxml import etree

import store
from gitdoc.adapters.documents import legacy_ppt
from gitdoc.adapters.documents.workbook import ODS_DIRECT_READ_ENV
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.office_converter import SYNTHETIC_SOFFICE, office_converter_double
from blank_documents import blank_bytes
from delimited import TABLE_NAME, table_rows
from desktop import bridge
from desktop.bridge import content as version_content, edit, edit_contents, register, save_file, view
from editing import (
    OPC_REL, OPC_TYPE, PACKAGE_SIGNATURE_REL, PACKAGE_SIGNATURE_TYPE, VBA_REL, XML_SIGNATURE,
    modify_document, office_macro_status, parse_part, rewrite_package,
)
from extract import ZIP_MARKERS, matches_format
from mcp_server import server
from uploads import MAX_FILE
from workbook import read_workbook


def macro_package(extension, *, signature_target="vbaProjectSignature.bin", package_signature=None):
    """Synthetic package with linked, opaque VBA and signature placeholders."""
    folder, main = ZIP_MARKERS[extension].split("/")
    with ZipFile(io.BytesIO(blank_bytes(extension))) as source:
        parts = {name: source.read(name) for name in source.namelist()}
    types = ElementTree.fromstring(parts["[Content_Types].xml"])
    project = f"{folder}/vbaProject.bin"
    signature = f"{folder}/vbaProjectSignature.bin"
    for name, kind in ((project, "vbaProject"), (signature, "vbaProjectSignature")):
        ElementTree.SubElement(types, OPC_TYPE + "Override", PartName="/" + name,
                               ContentType="application/vnd.ms-office." + kind)
    parts["[Content_Types].xml"] = ElementTree.tostring(types)
    parts[project] = b"synthetic opaque project"
    parts[signature] = b"synthetic opaque signature"
    main_rels = f"{folder}/_rels/{main}.rels"
    relations = ElementTree.fromstring(parts[main_rels])
    ElementTree.SubElement(relations, OPC_REL + "Relationship", Id="rIdSyntheticVba",
                           Type=VBA_REL, Target="vbaProject.bin")
    parts[main_rels] = ElementTree.tostring(relations)
    relations = ElementTree.Element(OPC_REL + "Relationships")
    ElementTree.SubElement(relations, OPC_REL + "Relationship", Id="rIdSyntheticSignature",
                           Type=VBA_REL + "Signature", Target=signature_target)
    parts[f"{folder}/_rels/vbaProject.bin.rels"] = ElementTree.tostring(relations)
    if package_signature:
        relations = ElementTree.fromstring(parts["_rels/.rels"])
        ElementTree.SubElement(relations, OPC_REL + "Relationship", Id="rIdSyntheticOrigin",
                               Type=PACKAGE_SIGNATURE_REL + "origin", Target="custom/origin.sigs")
        parts["_rels/.rels"] = ElementTree.tostring(relations)
        parts["custom/origin.sigs"] = b""
        ElementTree.SubElement(types, OPC_TYPE + "Default", Extension="sigs",
                               ContentType=PACKAGE_SIGNATURE_TYPE + "origin")
        if package_signature != "wrong_type":
            ElementTree.SubElement(types, OPC_TYPE + "Override", PartName="/custom/signature.xml",
                                   ContentType=PACKAGE_SIGNATURE_TYPE + "xmlsignature+xml")
        parts["[Content_Types].xml"] = ElementTree.tostring(types)
        if package_signature != "origin_only":
            relations = ElementTree.Element(OPC_REL + "Relationships")
            target = {"external": "https://example.invalid/signature.xml",
                      "dangling": "missing.xml"}.get(package_signature, "signature.xml")
            relation = ElementTree.SubElement(relations, OPC_REL + "Relationship", Id="rIdSignature",
                                              Type=PACKAGE_SIGNATURE_REL + "signature", Target=target)
            if package_signature == "external":
                relation.set("TargetMode", "External")
            parts["custom/_rels/origin.sigs.rels"] = ElementTree.tostring(relations)
            signature_xml = ElementTree.Element(XML_SIGNATURE + "Signature")
            ElementTree.SubElement(signature_xml, XML_SIGNATURE + "SignedInfo")
            if package_signature != "missing_value":
                ElementTree.SubElement(signature_xml, XML_SIGNATURE + "SignatureValue").text = "AA=="
            parts["custom/signature.xml"] = (b"<" if package_signature == "malformed"
                                             else ElementTree.tostring(signature_xml))
    result = io.BytesIO()
    with ZipFile(result, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return result.getvalue()


class AdditionalFormatTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(store, "DATABASE", Path(directory.name) / "formats.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        self.enterContext(document_repository())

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
        # The soffice child is a double here. The same flow, the XLS BIFF read and the
        # recalculated values run on real LibreOffice in qa/engine_contracts/office_regressions.
        self.enterContext(patch.dict(os.environ, {legacy_ppt.ENV: "0", ODS_DIRECT_READ_ENV: ""}))
        converter = self.enterContext(office_converter_double())
        for extension, is_text, via_mcp in (
            ("ppt", True, True), ("odp", True, True), ("ods", False, True), ("ods", False, False),
        ):
            with self.subTest(extension=extension, via_mcp=via_mcp):
                self.check_round_trip(extension, text_format=is_text, via_mcp=via_mcp)
        with self.subTest(extension="xls"):
            data = blank_bytes("xls")
            self.assertTrue(matches_format("xls", data))
            self.assertEqual(read_workbook("xls", data, for_edit=True)[0]["cells"], {})
            data = modify_document("xls", data, {"sheet": "Sheet1", "cell": "B2", "value_kind": "text",
                                                 "value": "GitDoc 한글"}, MAX_FILE)
            self.assertTrue(matches_format("xls", data))
            self.assertEqual(read_workbook("xls", data, for_edit=True)[0]["cells"]["B2"][0], "GitDoc 한글")
        for extension in ("xls", "ods"):
            with self.subTest(recalculates=extension):
                start = len(converter.calls)
                data = blank_bytes(extension)
                for cell, kind, value in (("A1", "number", "7"), ("A2", "formula", "=A1*2"),
                                          ("A1", "clear", "")):
                    data = modify_document(extension, data, {
                        "sheet": "Sheet1", "cell": cell, "value_kind": kind, "value": value,
                    }, MAX_FILE)
                cells = read_workbook(extension, data, for_edit=True)[0]["cells"]
                self.assertFalse(cells.get("A1", [""])[0])
                self.assertEqual(cells["A2"][1], "A1*2")
                saves = [call for call in converter.calls[start:] if call.source == "xlsx"]
                # Blank creation and each of the three edits write the workbook back
                # with the profile that asks LibreOffice to recalculate formulas.
                self.assertGreaterEqual(len(saves), 4)
                self.assertEqual({(call.target, call.recalculate) for call in saves}, {(extension, True)})
        # Every request used the registered filter, and no soffice child was started.
        self.assertEqual(converter.unsupported, [])
        self.assertGreater(converter.discoveries, 0)
        self.assertEqual({call.command for call in converter.calls}, {SYNTHETIC_SOFFICE})
        self.assertTrue(all(call.recalculate == (call.source == "xlsx") for call in converter.calls))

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

    def test_macro_signature_inspection_and_same_format_bridge_save(self):
        for extension, part in (("docm", "word/document.xml"), ("pptm", "ppt/slides/slide1.xml"),
                                ("xlsm", "xl/worksheets/sheet1.xml")):
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / f"source.{extension}"
                saved = Path(directory) / f"updated.{extension}"
                original = macro_package(extension)
                source.write_bytes(original)
                doc = bridge.register(str(source), "Synthetic macro package")
                base = bridge.detail(doc)["branch"]["head_id"]
                status = dict(vba_project="present", vba_signature="present_unverified", package_signature="absent")
                self.assertEqual(bridge.macro_status(doc, base), status)
                if extension == "xlsm":
                    fields = {"sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": "Updated"}
                else:
                    block = bridge.edit_contents(doc, base)[0]
                    fields = {"operation": "edit_blocks", "changes": [{"id": block["id"], "text": "Updated"}]}
                version = bridge.edit(doc, "main", base, fields, "Synthetic edit")["id"]
                self.assertEqual(bridge.save_file(doc, version, str(saved), extension), extension)
                reopened = bridge.register(str(saved), "Reopened macro package")
                head = bridge.detail(reopened)["branch"]["head_id"]
                self.assertEqual(bridge.macro_status(reopened, head), status)
                if extension == "xlsm":
                    self.assertEqual(bridge.open_worksheet(reopened, head)[0]["cells"]["A1"][0], "Updated")
                else:
                    self.assertEqual(bridge.edit_contents(reopened, head)[0]["text"], "Updated")
                with ZipFile(source) as before, ZipFile(saved) as after:
                    self.assertEqual(before.namelist(), after.namelist())
                    self.assertEqual([name for name in before.namelist()
                                      if before.read(name) != after.read(name)], [part])
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(bridge.content(doc, base), original)

    def test_macro_signature_status_distinguishes_absent_incomplete_and_unreadable(self):
        for extension in ("docm", "pptm", "xlsm"):
            with self.subTest(extension=extension):
                self.assertEqual(office_macro_status(extension, blank_bytes(extension)), {
                    "vba_project": "absent", "vba_signature": "absent", "package_signature": "absent"})
                for target in ("missing.bin", "https://example.invalid/signature.bin", "vbaProject.bin"):
                    state = office_macro_status(extension, macro_package(extension, signature_target=target))
                    self.assertEqual(state["vba_signature"], "incomplete")
                self.assertEqual(office_macro_status(extension, b"not a package")["vba_signature"], "unreadable")

    def test_macro_status_detects_corrupt_vba_members_after_same_format_save(self):
        for extension in ("docm", "pptm", "xlsm"):
            for field, payload in (("vba_project", b"synthetic opaque project"),
                                   ("vba_signature", b"synthetic opaque signature")):
                with self.subTest(extension=extension, field=field), tempfile.TemporaryDirectory() as directory:
                    original = macro_package(extension, package_signature="linked")
                    damaged = original.replace(payload, b"!" + payload[1:], 1)
                    self.assertNotEqual(original, damaged)
                    source = Path(directory) / f"source.{extension}"
                    saved = Path(directory) / f"saved.{extension}"
                    source.write_bytes(damaged)
                    doc = bridge.register(str(source), "Synthetic damaged VBA member")
                    base = bridge.detail(doc)["branch"]["head_id"]
                    expected = dict(vba_project="present", vba_signature="present_unverified",
                                    package_signature="present_unverified")
                    expected[field] = "unreadable"
                    self.assertEqual(bridge.macro_status(doc, base), expected)
                    self.assertEqual(bridge.save_file(doc, base, str(saved), extension), extension)
                    self.assertEqual(saved.read_bytes(), damaged)
                    reopened = bridge.register(str(saved), "Reopened damaged VBA member")
                    head = bridge.detail(reopened)["branch"]["head_id"]
                    self.assertEqual(bridge.macro_status(reopened, head), expected)
                    self.assertEqual(source.read_bytes(), damaged)

    def test_package_signature_structure_survives_same_format_save_and_blocks_edits(self):
        cases = {"linked": "present_unverified", "origin_only": "incomplete", "dangling": "incomplete",
                 "external": "incomplete", "missing_value": "incomplete", "wrong_type": "incomplete",
                 "malformed": "unreadable"}
        for extension in ("docm", "pptm", "xlsm"):
            for shape, expected in cases.items():
                with self.subTest(extension=extension, shape=shape), tempfile.TemporaryDirectory() as directory:
                    data = macro_package(extension, package_signature=shape)
                    source = Path(directory) / f"source.{extension}"
                    source.write_bytes(data)
                    doc = bridge.register(str(source), "Synthetic package signature")
                    base = bridge.detail(doc)["branch"]["head_id"]
                    status = {"vba_project": "present", "vba_signature": "present_unverified",
                              "package_signature": expected}
                    self.assertEqual(bridge.macro_status(doc, base), status)
                    fields = ({"sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": "Updated"}
                              if extension == "xlsm" else
                              {"operation": "edit_blocks", "changes": [{"id": 1, "text": "Updated"}]})
                    with self.assertRaisesRegex(ValueError, "디지털 서명"):
                        bridge.edit(doc, "main", base, fields, "Synthetic edit")
                    saved = Path(directory) / f"saved.{extension}"
                    self.assertEqual(bridge.save_file(doc, base, str(saved), extension), extension)
                    self.assertEqual(saved.read_bytes(), data)
                    reopened = bridge.register(str(saved), "Reopened package signature")
                    head = bridge.detail(reopened)["branch"]["head_id"]
                    self.assertEqual(bridge.macro_status(reopened, head), status)
                    self.assertEqual(source.read_bytes(), data)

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
