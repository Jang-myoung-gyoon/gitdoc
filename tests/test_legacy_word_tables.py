from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

from blank_documents import blank_bytes
from desktop import legacy_word_tables as tables
from desktop.bridge import CanvasSession, register, save_file
from desktop.document_objects import word, word_table
from desktop.exporting import convert_format
from editing import open_package, parse_part, rewrite_package
from extract import matches_format
from preview import BUNDLED_BIN, PreviewError, executable
import store
from qa.engine_contracts.document_repository import document_repository


def sample(*, neighbor=False):
    with open_package(blank_bytes("docx")) as package:
        root = parse_part(package, tables.PART)
        body = root.find(tables.W + "body")
        paragraph = body.find(tables.W + "p")
        word(word(paragraph, "r"), "t").text = "Before table"
        table = word_table(3, 3)
        paragraph.addnext(table)
        after = etree.Element(tables.W + "p")
        word(word(after, "r"), "t").text = "After table"
        table.addnext(after)
        if neighbor:
            other = word_table(2, 2)
            cell = other.find(f"{tables.W}tr/{tables.W}tc")
            word(word(cell.find(tables.W + "p"), "r"), "t").text = "Untouched table"
            after.addnext(other)
            end = etree.Element(tables.W + "p")
            word(word(end, "r"), "t").text = "End of document"
            other.addnext(end)
        return rewrite_package(package, {tables.PART: root})


def command(data, operation="doc_table", *, coordinate=(0, 0), **params):
    return tables.apply(data, operation, {"address": [0], "coordinate": list(coordinate), **params})


def grid(data):
    with open_package(data) as package:
        return tables.Grid(tables.word_body_tables(parse_part(package, tables.PART))[0])


def binary_fixture(data):
    try:
        soffice = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
    except PreviewError as error:
        raise unittest.SkipTest(str(error)) from error
    try:
        return convert_format("docx", "doc", data), soffice
    except PreviewError as error:
        cause = error.__cause__
        if isinstance(cause, subprocess.CalledProcessError) and cause.returncode == 71 \
                and b"sandbox_apply" in (cause.stderr or b""):
            raise unittest.SkipTest("LibreOffice cannot start in this environment") from error
        raise


class TableModelTests(unittest.TestCase):
    def test_merge_split_moves_text_in_order_and_keeps_neighbors(self):
        start = command(sample(), change="paste", text="one\ttwo\toutside\nthree\tfour\tother")
        merged = command(start, "edit_table_span", end=[1, 1], change="merge")
        result = grid(merged)
        self.assertEqual(result.spans[0, 0], [2, 2])
        self.assertEqual([tables.paragraph_text(p) for p in result.cells[0, 0].findall(tables.W + "p")],
                         ["one", "two", "three", "four"])
        self.assertEqual(tables.plain_cell(result.cells[1, 2]), "other")
        with self.assertRaises(ValueError):
            command(merged, "edit_table_grid", change="row_below")
        inserted = command(merged, "edit_table_grid", coordinate=(1, 2), change="row_below")
        self.assertEqual(len(grid(inserted).rows), 4)
        split = command(inserted, "edit_table_span", change="split")
        self.assertTrue(grid(split).rectangular)
        self.assertEqual(tables.plain_cell(grid(split).cells[0, 1]), "")
        self.assertEqual(tables.plain_cell(grid(split).cells[1, 2]), "other")
        with self.assertRaises(ValueError):
            command(start, coordinate=(2, 2), change="paste", text="one\ttwo")

    def test_sort_keeps_header_and_rows_together_and_split_keeps_order(self):
        before = command(sample(), change="paste", text="Heading\tLabel\n11\televen\n2\ttwo")
        before = command(before, change="repeat_headers", enabled=True)
        sorted_table = command(before, change="sort")
        sorted_grid = grid(sorted_table)
        self.assertEqual([tables.plain_cell(sorted_grid.cells[r, 1]) for r in range(3)], ["Label", "two", "eleven"])
        split = command(sorted_table, coordinate=(2, 0), change="split_table")
        with open_package(split) as package:
            root = parse_part(package, tables.PART)
        first, second = tables.word_body_tables(root)
        self.assertEqual(tables.plain_cell(tables.Grid(second).cells[0, 1]), "eleven")
        self.assertEqual(first.getnext().tag, tables.W + "p")
        self.assertEqual(tables.paragraph_text(second.getnext()), "After table")

    def test_table_guard_rejects_text_or_geometry_loss(self):
        before = command(sample(), change="paste", text="short\tA much wider second column")
        after = command(before, change="fit_contents")
        result = grid(after)
        earlier = command(sample(), change="fit_contents")
        later = command(earlier, "edit_table_cell", coordinate=(0, 1), text="Grow within the page")
        self.assertGreater(grid(command(later, change="fit_contents")).widths()[1], grid(earlier).widths()[1])
        self.assertGreater(result.widths()[1], result.widths()[0])
        self.assertNotEqual(result.widths(), grid(before).widths())
        with self.assertRaisesRegex(ValueError, tables.ROUND_TRIP):
            tables.verify(after, before, widths=True)
        with self.assertRaisesRegex(ValueError, tables.ROUND_TRIP):
            tables.verify(before, sample())


class LegacyTableBridgeTests(unittest.TestCase):
    def test_desktop_bridge_draft_export_and_independent_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            initial, libreoffice = binary_fixture(sample(neighbor=True))
            original = directory / "original.doc"
            original.write_bytes(initial)
            session = CanvasSession()
            self.addCleanup(session.close)
            with patch.object(store, "DATABASE", directory / "db.sqlite3"), document_repository():
                doc = register(str(original), "Synthetic DOC")
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                page = session.open(doc, "main", base, 1)
                with open_package(session.active().data) as package:
                    neighbor = tables.word_body_tables(parse_part(package, tables.PART))[1]
                    untouched = tables.fingerprint(neighbor)

                def edit(operation="doc_table", **value):
                    nonlocal page
                    params = {"address": [0], "coordinate": [0, 0], "digest": page["edit_digest"], **value}
                    page = session.page(number=1, operation=operation, value=params)

                self.assertTrue(page["tables"][0]["editable_grid"])
                with self.assertRaises(ValueError):
                    edit("edit_table_cell", text="wrong", digest="stale")
                edit("edit_table_cell", coordinate=[2, 2], text="last")
                edit(change="paste", text="one\ta significantly wider value\nthree\t")
                edit("edit_table_grid", coordinate=[2, 0], change="row_below")
                edit("edit_table_grid", coordinate=[2, 0], change="col_right")
                edit("edit_table_grid", coordinate=[0, 1], change="col_delete")
                edit("edit_table_span", coordinate=[2, 0], end=[3, 1], change="merge")
                self.assertEqual(grid(session.active().data).spans[2, 0], [2, 2])
                edit("edit_table_span", coordinate=[2, 0], change="split")
                self.assertTrue(grid(session.active().data).rectangular)
                edit(change="fit_contents")
                edit(change="repeat_headers", enabled=True)
                edit(change="keep_row", coordinate=[1, 0], enabled=True)
                edit(change="shade", coordinate=[1, 1], color="DCE8F8")
                revision = session.save("Synthetic DOC table", 1)["id"]
                output = directory / "edited.doc"
                save_file(doc, revision, str(output), "doc")
                saved = output.read_bytes()
                self.assertTrue(matches_format("doc", saved))
                with open_package(convert_format("doc", "docx", saved)) as package:
                    edited, neighbor = tables.word_body_tables(parse_part(package, tables.PART))
                    self.assertEqual(tables.fingerprint(neighbor), untouched)
                    self.assertEqual(tables.attr(tables.Grid(edited).cells[1, 1], "tcPr/shd", "fill"), "DCE8F8")
                self.assertEqual(original.read_bytes(), initial)
                with store.database(readonly=True) as db:
                    self.assertEqual(store.find_version(db, doc, base, "content")["content"], initial)

            # LibreOffice independently imports the binary DOC into Writer's native ODT model.
            subprocess.run([libreoffice, f"-env:UserInstallation={(directory / 'independent').as_uri()}",
                            "--headless", "--convert-to", "odt:writer8", "--outdir", str(directory), str(output)],
                           check=True, capture_output=True, timeout=45)
            with ZipFile(directory / "edited.odt") as package:
                root = etree.fromstring(package.read("content.xml"))
            table, neighbor = root.findall(".//{*}table")
            self.assertEqual([node.text for node in root.findall(".//{*}text/{*}p")],
                             ["Before table", "After table", "End of document"])
            self.assertEqual(len(table.findall(".//{*}table-row")), 4)
            self.assertIsNotNone(table.find("{*}table-header-rows"))
            self.assertIn("last", "".join(table.itertext()))
            self.assertIn("Untouched table", "".join(neighbor.itertext()))
