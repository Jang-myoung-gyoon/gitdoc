"""Bridge coverage for edits sent by the native table-cell widget."""

import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from lxml import etree

import store
from qa.engine_contracts.document_repository import document_repository
from desktop import docx_table_cells
from desktop.bridge import CanvasSession, detail, register
from desktop.paged_editor import PagedEditor
from editing import open_package, parse_part, rewrite_package
from workflow import review_revision
from test_docx_editor_selection import PART, W, add, fixture as word_fixture, run


def word_document():
    with open_package(word_fixture()) as archive:
        root = parse_part(archive, PART)
        body = root.find(W + "body")
        for item in list(body):
            if item.tag != W + "sectPr":
                body.remove(item)
        section = body.find(W + "sectPr")
        for _ in range(2):
            paragraph = etree.Element(W + "p")
            run(paragraph, "Adjacent body text")
            section.addprevious(paragraph)
            table = etree.Element(W + "tbl")
            section.addprevious(table)
            grid = add(table, "tblGrid")
            for _ in range(3):
                add(grid, "gridCol", w="2200")
            for _ in range(2):
                row = add(table, "tr")
                for column in range(3):
                    cell = add(row, "tc")
                    paragraph = add(cell, "p")
                    if column < 2:
                        run(paragraph, "ABC")
                        run(paragraph, "DEF", "i")
        return rewrite_package(archive, {PART: root})


def cell_map(page):
    return {(tuple(table["address"]), tuple(cell["coordinate"])): cell.get("inline", {}).get("text")
            for table in page["tables"] for cell in table.get("cells", [])}


class DocumentCellChecks:
    def check_document(self, folder, path, filled, blank, replacement, changes):
        original = path.read_bytes()
        extension = path.suffix[1:]
        canvas = CanvasSession()
        self.addCleanup(canvas.close)
        with patch.object(store, "DATABASE", folder / f"direct-{extension}.sqlite3"), document_repository():
            store.set_desktop_review(True)
            doc = register(str(path), f"Synthetic cell editing {extension}")
            base = detail(doc, "main")["branch"]["head_id"]
            initial = canvas.open(doc, "main", base, 1)
            self.assertEqual(len(initial["tables"]), 2)
            table = initial["tables"][1]
            address = tuple(table["address"])
            before = cell_map(initial)
            edit = {"address": list(address), "coordinate": list(filled),
                    "digest": initial["edit_digest"], "text": replacement, "changes": changes}
            self.assertTrue(before[address, filled])
            self.assertEqual(before[address, blank], "")
            for invalid in ({"digest": "stale"}, {"coordinate": [False, 0]}, {"changes": [[99, 100, "X"]]}):
                with self.assertRaises(ValueError):
                    canvas.page(number=1, operation="edit_inline_cell", value=dict(edit, **invalid))
            edited = canvas.page(number=1, operation="edit_inline_cell", value=edit)
            self.assertTrue(edited["dirty"])
            self.assertEqual(edited["table_selection"], {"address": list(address), "coordinate": list(filled)})
            expected = dict(before)
            expected[address, filled] = replacement
            self.assertEqual(cell_map(edited), expected)
            self.assertEqual(cell_map(canvas.page(number=1, operation="undo")), before)
            redone = canvas.page(number=1, operation="redo")
            self.assertEqual(cell_map(redone), expected)
            typed = canvas.page(number=1, operation="edit_inline_cell", value=dict(
                edit, digest=redone["edit_digest"], coordinate=list(blank), text="한글 A",
                changes=[[0, 0, "한글 A"]]))
            expected[address, blank] = "한글 A"
            self.assertEqual(cell_map(typed), expected)
            proposed = canvas.save("Edit two exact table cells", 1)
            with store.database(readonly=True) as db:
                saved = store.find_version(db, doc, proposed["id"], "content, extension")
                base_bytes = store.find_version(db, doc, base, "content")["content"]
            self.assertEqual(sha256(base_bytes).digest(), sha256(original).digest())
            self.assertEqual(saved["extension"], extension)
            self.saved = saved["content"]
            review_revision(doc, proposed["id"], "approve", base)
            reopened = canvas.open(doc, "main", proposed["id"], 1)
            self.assertEqual(cell_map(reopened), expected)
            self.assertTrue(Path(reopened["image"]).read_bytes().startswith(b"\x89PNG"))
            self.assertEqual(path.read_bytes(), original)


class InlineTableCellTests(unittest.TestCase):
    def test_docx_mixed_run_replacement_changes_only_the_selected_cell(self):
        source = word_document()

        def cells(data):
            with open_package(data) as archive:
                root = parse_part(archive, PART)
            return [cell for table in root.findall(f"{W}body/{W}tbl") for cell in table.iter(W + "tc")]

        before = cells(source)
        after = cells(docx_table_cells.replace(source, 1, (1, 1), "ABCDEF", [(2, 5, "한글")]))
        # Two 2x3 tables: the second table's row 1, column 1 is cell 10 in document order.
        changed = [index for index, pair in enumerate(zip(before, after, strict=True))
                   if etree.tostring(pair[0]) != etree.tostring(pair[1])]
        self.assertEqual(changed, [10])
        styled = after[10].findall(f"{W}p/{W}r")
        self.assertEqual([node.findtext(W + "t") for node in styled], ["AB한글", "F"])
        self.assertIsNotNone(styled[0].find(f"{W}rPr/{W}b"))
        self.assertIsNotNone(styled[1].find(f"{W}rPr/{W}i"))

    def test_docx_refuses_complex_or_write_protected_cells(self):
        for barrier in ("gridSpan", "vMerge", "nested", "sdt", "writeProtection"):
            with self.subTest(barrier=barrier), open_package(word_document()) as archive:
                root = parse_part(archive, PART)
                cell = root.find(f"{W}body/{W}tbl/{W}tr/{W}tc")
                parts = {PART: root}
                if barrier == "nested":
                    add(cell, "tbl")
                elif barrier == "sdt":
                    add(cell.find(W + "p"), barrier)
                elif barrier == "writeProtection":
                    settings = etree.Element(W + "settings")
                    add(settings, barrier)
                    parts["word/settings.xml"] = settings
                else:
                    add(add(cell, "tcPr"), barrier, val="2")
                data = rewrite_package(archive, parts, add_parts=True)
                with self.assertRaises(ValueError):
                    docx_table_cells.replace(data, 0, (0, 0), "ABCDEF", [(0, 1, "X")])
                if barrier in ("nested", "sdt"):
                    self.assertNotEqual(docx_table_cells.replace(data, 0, (0, 1), "ABCDEF",
                                                                 [(0, 1, "X")]), data)


class DocxInlineCellRenderingChecks(DocumentCellChecks):
    """Cell boxes need a real page; office_regressions runs these outside the product guard."""

    def test_docx_distinct_cells_mixed_runs_and_empty_save(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "synthetic.docx"
            path.write_bytes(word_document())
            self.check_document(folder, path, (1, 1), (0, 2), "AB한글F", [[2, 5, "한글"]])
            with open_package(self.saved) as archive:
                root = parse_part(archive, PART)
            target = root.findall(f"{W}body/{W}tbl")[1].findall(W + "tr")[1].findall(W + "tc")[1]
            styled = target.findall(f"{W}p/{W}r")
            self.assertEqual([node.findtext(W + "t") for node in styled], ["AB한글", "F"])
            self.assertIsNotNone(styled[0].find(f"{W}rPr/{W}b"))
            self.assertIsNotNone(styled[1].find(f"{W}rPr/{W}i"))
            self.assertEqual([paragraph.findtext(f"{W}r/{W}t")
                              for paragraph in root.findall(f"{W}body/{W}p")],
                             ["Adjacent body text", "Adjacent body text"])

    def test_newly_inserted_table_has_editable_empty_cells(self):
        from blank_documents import blank_bytes

        for extension in ("docx",):
            with self.subTest(extension=extension):
                editor = PagedEditor(extension, blank_bytes(extension))
                try:
                    page = editor.page(1)
                    body = page["objects"][0]
                    inserted = editor.page(1, operation="table", value=[1, 2],
                                           target={"id": body["id"]}, selection=[0, 0])
                    (table,) = inserted["tables"]
                    self.assertEqual(cell_map(inserted), {
                        (tuple(table["address"]), (0, 0)): "",
                        (tuple(table["address"]), (0, 1)): "",
                    })
                    edited = editor.page(1, operation="edit_inline_cell", value={
                        "address": table["address"], "coordinate": [0, 1],
                        "digest": inserted["edit_digest"], "text": "입력 A", "changes": [[0, 0, "입력 A"]],
                    })
                    self.assertEqual(cell_map(edited)[tuple(table["address"]), (0, 1)], "입력 A")
                    self.assertEqual(cell_map(editor.page(1, operation="undo")), cell_map(inserted))
                finally:
                    editor.close()
