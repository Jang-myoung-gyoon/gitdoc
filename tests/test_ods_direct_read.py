"""Simple ODS sheets open in the read-only workbook view without LibreOffice."""

import asyncio
import hashlib
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import store
from qa.engine_contracts.document_repository import document_repository
from blank_documents import blank_bytes
from desktop import bridge
from editing import modify_document
from preview import PreviewError
from uploads import MAX_FILE
from workbook import ODS_DIRECT_READ_ENV, read_workbook

NAMESPACES = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'
)
SIMPLE_TABLES = """
<table:table table:name="Alpha">
  <table:table-column table:number-columns-repeated="16384" table:default-cell-style-name="Default"/>
  <table:table-row>
    <table:table-cell office:value-type="string"><text:p>Head<text:s text:c="2"/>er</text:p></table:table-cell>
    <table:table-cell table:number-columns-repeated="2"/>
    <table:table-cell office:value-type="float" office:value="1.5"><text:p>1.5</text:p></table:table-cell>
  </table:table-row>
  <table:table-row table:number-rows-repeated="3"><table:table-cell table:number-columns-repeated="16384"/></table:table-row>
  <table:table-row>
    <table:table-cell office:value-type="string" table:number-columns-spanned="2" table:number-rows-spanned="2">
      <text:p>Merged</text:p>
    </table:table-cell>
    <table:covered-table-cell/>
    <table:table-cell office:value-type="string"><text:p>After</text:p></table:table-cell>
  </table:table-row>
  <table:table-row>
    <table:covered-table-cell table:number-columns-repeated="2"/>
    <table:table-cell office:value-type="boolean" office:boolean-value="true"><text:p>TRUE</text:p></table:table-cell>
  </table:table-row>
  <table:table-row table:number-rows-repeated="2">
    <table:table-cell office:value-type="float" office:value="3" table:number-columns-repeated="2"><text:p>3</text:p></table:table-cell>
  </table:table-row>
  <table:table-row table:number-rows-repeated="1048568"><table:table-cell table:number-columns-repeated="16384"/></table:table-row>
</table:table>
<table:table table:name="Beta"><table:table-column/><table:table-row><table:table-cell/></table:table-row></table:table>
<table:table table:name="감마">
  <table:table-row-group>
    <table:table-row>
      <table:table-cell/>
      <table:table-cell office:value-type="string"><text:p>줄<text:span>1</text:span></text:p><text:p>줄2</text:p></table:table-cell>
    </table:table-row>
  </table:table-row-group>
</table:table>
"""


def cell(value, kind):
    return [value, None, {}, kind]


EXPECTED = [
    {"name": "Alpha", "cells": {
        "A1": cell("Head  er", "text"), "D1": cell("1.5", "number"),
        "A5": cell("Merged", "text"), "C5": cell("After", "text"), "C6": cell("TRUE", "text"),
        "A7": cell("3", "number"), "B7": cell("3", "number"), "A8": cell("3", "number"), "B8": cell("3", "number"),
    }, "merges": ["A5:B6"]},
    {"name": "Beta", "cells": {}, "merges": []},
    {"name": "감마", "cells": {"B1": cell("줄1\n줄2", "text")}, "merges": []},
]
UNSUPPORTED = {
    "formula": '<table:table table:name="S"><table:table-row>'
               '<table:table-cell table:formula="of:=1+1" office:value-type="float" office:value="2"/>'
               '</table:table-row></table:table>',
    "cell style": '<table:table table:name="S"><table:table-row>'
                  '<table:table-cell table:style-name="ce1" office:value-type="float" office:value="2"/>'
                  '</table:table-row></table:table>',
    "date": '<table:table table:name="S"><table:table-row>'
            '<table:table-cell office:value-type="date" office:date-value="2026-01-02"/>'
            '</table:table-row></table:table>',
    "repeated merge": '<table:table table:name="S"><table:table-row table:number-rows-repeated="2">'
                      '<table:table-cell table:number-columns-spanned="2"/><table:covered-table-cell/>'
                      '</table:table-row></table:table>',
}


def ods(tables):
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NAMESPACES} office:version="1.3">'
               f"<office:body><office:spreadsheet>{tables}</office:spreadsheet></office:body>"
               "</office:document-content>")
    manifest = ('<?xml version="1.0" encoding="UTF-8"?>'
                '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" '
                'manifest:version="1.3"><manifest:file-entry manifest:full-path="/" manifest:version="1.3" '
                'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                "</manifest:manifest>")
    stream = io.BytesIO()
    with ZipFile(stream, "w") as package:
        package.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet", compress_type=ZIP_STORED)
        package.writestr("content.xml", content, compress_type=ZIP_DEFLATED)
        package.writestr("META-INF/manifest.xml", manifest, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


class ProcessGuard:
    """Record converter discovery and every external process start while active."""

    def __enter__(self):
        self.stack = ExitStack()
        enter = self.stack.enter_context
        self.discovery = enter(patch("preview.executable", side_effect=PreviewError("soffice not found")))
        self.export_discovery = enter(patch("desktop.exporting.executable", new=self.discovery))
        self.popen = enter(patch.object(subprocess, "Popen", side_effect=AssertionError("process started")))
        self.run = enter(patch.object(subprocess, "run", side_effect=AssertionError("process started")))
        return self

    def __exit__(self, *details):
        return self.stack.__exit__(*details)

    def assert_no_converter(self, test):
        for name, call in (("discovery", self.discovery), ("Popen", self.popen), ("run", self.run)):
            test.assertEqual(call.call_count, 0, name)


class OdsDirectReadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        database = patch.object(store, "DATABASE", self.folder / "ods.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        enabled = patch.dict(os.environ, {ODS_DIRECT_READ_ENV: "1"})
        enabled.start()
        self.addCleanup(enabled.stop)
        self.enterContext(document_repository())

    def test_default_build_keeps_the_converter_until_installed_builds_pass(self):
        data = ods(SIMPLE_TABLES)
        converted = blank_bytes("xlsx")
        with patch.dict(os.environ, {ODS_DIRECT_READ_ENV: ""}), \
                patch("workbook.convert_format", return_value=converted) as convert:
            read_workbook("ods", data)
        convert.assert_called_once_with("ods", "xlsx", data)

    def register(self, data, name="source.ods"):
        path = self.folder / name
        path.write_bytes(data)
        doc = bridge.register(str(path), "Synthetic ODS")
        return path, doc, bridge.detail(doc)["branch"]["head_id"]

    def test_reader_matches_sheets_cells_repeats_and_merges_without_converter(self):
        data = ods(SIMPLE_TABLES)
        with ProcessGuard() as guard, patch("workbook.convert_format") as convert:
            self.assertEqual(read_workbook("ods", data), EXPECTED)
            self.assertEqual(read_workbook("ods", data, visible_only=True), EXPECTED)
        guard.assert_no_converter(self)
        convert.assert_not_called()

    def test_desktop_web_and_mcp_entry_points_share_the_direct_reader(self):
        from app import app
        from mcp_server import server

        original = ods(SIMPLE_TABLES)
        path, doc, base = self.register(original)
        digest = hashlib.sha256(original).hexdigest()
        with ProcessGuard() as guard, patch("workbook.convert_format") as convert:
            self.assertEqual(bridge.view(doc, [base])["books"], [EXPECTED])
            response = app.test_client().get(f"/documents/{doc}/versions/{base}/workbook")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["sheets"], EXPECTED)
            listed = asyncio.run(server.call_tool("inspect_workbook", {"document_id": doc, "version_id": base}))[1]
            self.assertEqual([entry["name"] for entry in listed["sheets"]], ["Alpha", "Beta", "감마"])
            alpha = asyncio.run(server.call_tool("inspect_workbook", {
                "document_id": doc, "version_id": base, "sheet": "Alpha", "limit": 100}))[1]
            self.assertEqual({entry["address"]: entry["values"][0] for entry in alpha["cells"]},
                             EXPECTED[0]["cells"])
            self.assertEqual(alpha["merges"], [["A5:B6"]])
        guard.assert_no_converter(self)
        convert.assert_not_called()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertEqual(bridge.content(doc, base), original)

    def test_unchanged_same_format_save_reopens_with_identical_bytes(self):
        original = ods(SIMPLE_TABLES)
        _, doc, base = self.register(original)
        saved = self.folder / "saved.ods"
        with ProcessGuard() as guard:
            self.assertEqual(bridge.save_file(doc, base, str(saved), "ods"), "ods")
        guard.assert_no_converter(self)
        self.assertEqual(saved.read_bytes(), original)
        _, reopened, head = self.register(saved.read_bytes(), "reopened.ods")
        with ProcessGuard() as guard:
            self.assertEqual(bridge.view(reopened, [head])["books"], [EXPECTED])
        guard.assert_no_converter(self)

    def test_unsupported_inputs_keep_the_existing_converter_path(self):
        converted = modify_document("xlsx", blank_bytes("xlsx"), {
            "sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": "converted"}, MAX_FILE)
        for reason, tables in UNSUPPORTED.items():
            with self.subTest(reason=reason):
                data = ods(tables)
                with patch("workbook.convert_format", return_value=converted) as convert:
                    sheets = read_workbook("ods", data)
                convert.assert_called_once_with("ods", "xlsx", data)
                self.assertEqual(sheets[0]["cells"]["A1"][0], "converted")
        for reason, data in (("not a zip", b"not a package"), ("wrong mimetype", blank_bytes("xlsx"))):
            with self.subTest(reason=reason), patch("workbook.convert_format", return_value=converted) as convert:
                read_workbook("ods", data)
                convert.assert_called_once()

    def test_converter_discovery_failure_is_a_non_destructive_message_only_for_unsupported_input(self):
        unsupported = ods(UNSUPPORTED["formula"])
        with ProcessGuard() as guard:
            self.assertEqual(read_workbook("ods", ods(SIMPLE_TABLES)), EXPECTED)
            guard.assert_no_converter(self)
            with self.assertRaisesRegex(ValueError, "LibreOffice 설치"):
                read_workbook("ods", unsupported)
            self.assertEqual(guard.discovery.call_args.args[0], "soffice")
            self.assertEqual((guard.popen.call_count, guard.run.call_count), (0, 0))

    def test_editing_still_uses_the_existing_conversion(self):
        converted = blank_bytes("xlsx")
        with patch("workbook.convert_for_edit", return_value=converted) as convert:
            read_workbook("ods", ods(SIMPLE_TABLES), for_edit=True)
        convert.assert_called_once()
        self.assertEqual(convert.call_args.args[:2], ("ods", "xlsx"))

    def test_cell_limit_still_applies_to_repeated_values(self):
        tables = ('<table:table table:name="S"><table:table-row table:number-rows-repeated="30000">'
                  '<table:table-cell office:value-type="float" office:value="1"/></table:table-row></table:table>')
        with patch("workbook.convert_format") as convert, self.assertRaisesRegex(ValueError, "셀 한도"):
            read_workbook("ods", ods(tables))
        convert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
