import tempfile
import unittest
from pathlib import Path

from desktop.paged_editor import PagedEditor, rhwp
from editing import open_package, parse_part
from preview import PreviewError, rhwp_command
from test_inline_table_cells import DocumentCellChecks, cell_map
from qa.engine_contracts.hangul_regressions import test_hangul_table_cells


class HangulInlineCellTests(DocumentCellChecks, unittest.TestCase):
    def test_hwp_and_hwpx_distinct_cells_and_empty_save(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            test_hangul_table_cells.HangulTableCellTests().fixture(folder, cell_text="ABC한글")
            rhwp(["edit", "apply-char-format-in-cell", "source.hwp", "--table", "1", "--row", "1",
                  "--col", "1", "--start", "3", "--end", "5", "--props", '{"bold":true}',
                  "-o", "styled.hwp"], folder)
            rhwp(["export-hwpx", "styled.hwp", "styled.hwpx"], folder)
            for extension in ("hwp", "hwpx"):
                with self.subTest(extension=extension):
                    self.check_document(folder, folder / f"styled.{extension}", (1, 1), (0, 2),
                                        "AB새한글", [[2, 3, "새"]])
                    output = folder / f"saved.{extension}"
                    output.write_bytes(self.saved)
                    if extension == "hwp":
                        rhwp(["export-hwpx", output.name, "saved.hwpx"], folder)
                    with open_package((folder / "saved.hwpx").read_bytes()) as archive:
                        root = parse_part(archive, "Contents/section0.xml")
                    cells = root.findall(".//{*}tbl")[1].findall("{*}tr")[1].findall("{*}tc")
                    runs = cells[1].findall("{*}subList/{*}p/{*}run")
                    self.assertEqual([run.findtext("{*}t") for run in runs], ["AB새", "한글"])
                    self.assertNotEqual(runs[0].get("charPrIDRef"), runs[1].get("charPrIDRef"))

    def test_newly_inserted_hangul_table_has_editable_empty_cells(self):
        from blank_documents import blank_bytes

        for extension in ("hwp", "hwpx"):
            with self.subTest(extension=extension):
                rhwp_command()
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
