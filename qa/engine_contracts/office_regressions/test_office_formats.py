"""Real LibreOffice side of the office converter contract and the legacy format round trip.

Run in the isolated engine job, outside the product guard:
    python -B -m unittest qa.engine_contracts.office_regressions.test_office_formats -v
Product checks run the same contract cases against OfficeConverterDouble.
"""

import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from office_oxide import XlsxWriter

import gitdoc_src  # noqa: F401
import store
from blank_documents import blank_bytes
from desktop.bridge import edit, edit_contents, open_worksheet, register, save_file, save_worksheet, view
from desktop.exporting import convert_for_edit
from editing import modify_document
from extract import matches_format
from mcp_server import server
from preview import BUNDLED_BIN, executable, run_converter
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.office_converter import expected, load_contract, mismatches, observe
from uploads import MAX_FILE
from workbook import read_workbook


class RealOfficeConverterContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # An engine contract must not pass by skipping when LibreOffice is missing.
        cls.soffice = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        with tempfile.TemporaryDirectory(prefix="gitdoc-office-contract-") as folder:
            version = run_converter([cls.soffice, "--version"], folder).decode(errors="replace").strip()
        print(json.dumps({"engine": "soffice", "path": cls.soffice, "version": version},
                         ensure_ascii=False), file=sys.stderr)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(store, "DATABASE", Path(directory.name) / "formats.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        self.enterContext(document_repository())

    def test_contract_cases_match_on_real_libreoffice(self):
        for case in load_contract()["cases"]:
            with self.subTest(case=case["id"]):
                observed = observe(case)
                print(json.dumps(observed, ensure_ascii=False), file=sys.stderr)
                self.assertEqual(observed, expected(case))

    def test_mutated_contract_fails_on_the_case_it_changes(self):
        cases = copy.deepcopy(load_contract()["cases"])
        mutated = next(case for case in cases if case["id"] == "xlsx-ods-cell")
        mutated["expect"]["content"] = {"Sheet1": {"A1": "변이된 기대값"}}
        self.assertEqual(mismatches(cases), ["xlsx-ods-cell"])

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

    def test_libreoffice_formats_create_edit_and_reopen(self):
        # Moved from tests/test_additional_formats.py, which now runs the flow on the double.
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

    def test_binary_workbook_reads_saved_values_and_merges(self):
        # Moved from tests/test_document_read_boundaries.py: the BIFF input needs a real XLS writer.
        workbook = XlsxWriter()
        sheet = workbook.add_sheet("매출")
        workbook.set_cell(sheet, 0, 0, "항목 Header")
        workbook.merge_cells(sheet, 0, 0, 1, 2)
        path = Path(store.DATABASE).parent / "synthetic.xls"
        path.write_bytes(convert_for_edit("xlsx", "xls", workbook.to_bytes()))
        doc = register(str(path), "Synthetic binary workbook")
        with store.database(readonly=True) as db:
            version = store.find_document(db, doc)["current_id"]
        response = self.call("read_document", document_id=doc, version_id=version,
                             scope={"kind": "sheet", "name": "매출"})
        table, = response["blocks"]
        self.assertEqual(table["kind"], "table")
        self.assertEqual(table["data"]["cells"][0]["value"], "항목 Header")
        self.assertTrue(any(region["range"].startswith("A1:") for region in table["data"]["merges"]))

    def test_xls_and_ods_expose_and_preserve_formulas_through_round_trip(self):
        # Moved from tests/test_worksheet_desktop.py, which now runs the flow on the double.
        def cell(sheet, address, kind, value):
            return {"sheet": sheet, "cell": address, "value_kind": kind, "value": value}

        folder = Path(store.DATABASE).parent
        source = blank_bytes("xlsx")
        for change in (cell("Sheet1", "A1", "number", "7"), cell("Sheet1", "A2", "formula", "=A1*2")):
            source = modify_document("xlsx", source, change, MAX_FILE)
        for extension in ("xls", "ods"):
            with self.subTest(extension=extension):
                original = folder / f"source.{extension}"
                original.write_bytes(convert_for_edit("xlsx", extension, source))
                doc = register(str(original), "Synthetic workbook")
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                self.assertEqual(open_worksheet(doc, base)[0]["cells"]["A2"][1], "A1*2")
                version = save_worksheet(doc, "main", base, [
                    cell("Sheet1", "A1", "number", "9"),
                    cell("Sheet1", "B2", "text", "Saved"),
                ])["id"]
                saved = folder / f"saved.{extension}"
                self.assertEqual(save_file(doc, version, saved, extension), extension)
                data = saved.read_bytes()
                self.assertTrue(matches_format(extension, data))
                sheet, = read_workbook(extension, data, for_edit=True)
                self.assertEqual(sheet["cells"]["A2"][1], "A1*2")
                self.assertEqual(float(sheet["cells"]["A2"][0]), 18)
                self.assertEqual(sheet["cells"]["B2"][0], "Saved")


if __name__ == "__main__":
    unittest.main()
