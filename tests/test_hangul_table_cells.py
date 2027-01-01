"""Hangul table cell rules on synthetic HWPX packages without a document engine.

These checks cover which cells GitDoc offers for editing, the package it writes for one cell,
table page mode and repeated header changes, and the tables it refuses. Rendering, binary HWP
writes and canvas save/reopen through rhwp are checked in
``qa/engine_contracts/hangul_regressions/test_hangul_table_cells.py``.
"""

import io
import unittest
from zipfile import ZipFile

from desktop.document_objects import HANGUL
from desktop.hangul_cells import (
    STALE_CELL, TABLE_PAGINATION_ERROR, UNSAFE_SPAN, cell_catalog, grid_cells, replace_cell, set_repeated_header,
    set_table_page_mode, source_table, verify_cell,
)
from desktop.paged_editor import PagedEditor
from editing import open_package, parse_part

SECTION = "Contents/section0.xml"
TEXTS = (("머리 A", "머리 B"), ("값 1", "값 2"))
ADDRESS = (0, 1, 0)


def cell_xml(row, col, text, *, header, protect=False):
    flags = f' header="{int(header)}"' + (' protect="1"' if protect else "")
    return (f'<hp:tc{flags}><hp:subList><hp:p id="0"><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p>'
            f'</hp:subList><hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
            '<hp:cellSz width="7000" height="1000"/></hp:tc>')


def table_package(*, lock="0", header=True, protect=None, page_break="CELL", repeat="0"):
    rows = "".join(
        "<hp:tr>" + "".join(cell_xml(row, col, text, header=header and row == 0, protect=(row, col) == protect)
                            for col, text in enumerate(values)) + "</hp:tr>"
        for row, values in enumerate(TEXTS)
    )
    table = (f'<hp:tbl rowCnt="2" colCnt="2" lock="{lock}" pageBreak="{page_break}" repeatHeader="{repeat}"'
             ' cellSpacing="0"><hp:sz width="14000" widthRelTo="ABSOLUTE" height="2000" heightRelTo="ABSOLUTE"'
             ' protect="0"/><hp:pos treatAsChar="0"/><hp:outMargin/><hp:inMargin/>' + rows + "</hp:tbl>")
    section = ('<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
               f'xmlns:hp="{HANGUL[1:-1]}">'
               '<hp:p id="0"><hp:run charPrIDRef="0"><hp:t>표 주변 본문</hp:t></hp:run></hp:p>'
               f'<hp:p id="1"><hp:run charPrIDRef="0">{table}</hp:run></hp:p>'
               '<hp:p id="2"><hp:run charPrIDRef="0"><hp:t>보호 R78</hp:t></hp:run></hp:p></hs:sec>')
    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("mimetype", "application/hwp+zip")
        package.writestr("Contents/content.hpf", "<package/>")
        package.writestr("Contents/header.xml", "<head/>")
        package.writestr(SECTION, section)
        package.writestr("BinData/synthetic.bin", b"\x00\x01")
    return output.getvalue()


def table_ref(texts=TEXTS):
    return {"section": 0, "paragraph": 1, "control": 0, "rows": 2, "cols": 2,
            "cells": [{"row": row, "col": col, "rowSpan": 1, "colSpan": 1, "text": text}
                      for row, values in enumerate(texts) for col, text in enumerate(values)]}


def table_state(data):
    with open_package(data) as archive:
        root = parse_part(archive, SECTION)
        others = {name: archive.read(name) for name in archive.namelist() if name != SECTION}
    native = source_table(root, table_ref())
    texts = {coordinate: cell.findtext(f"{HANGUL}subList/{HANGUL}p/{HANGUL}run/{HANGUL}t")
             for coordinate, cell in grid_cells(native).items()}
    paragraphs = [paragraph.findtext(f"{HANGUL}run/{HANGUL}t") for paragraph in root.findall(HANGUL + "p")]
    return texts, dict(native.attrib), paragraphs, others


class HangulTableCellTests(unittest.TestCase):
    def test_catalog_offers_ordinary_cells_with_table_modes(self):
        data = table_package()
        supported, grid, splittable, layout, resizable, repeated, mode, inline = cell_catalog(
            data, [table_ref()])[ADDRESS]
        expected = {(row, col): text for row, values in enumerate(TEXTS) for col, text in enumerate(values)}
        self.assertEqual(supported, expected)
        self.assertEqual(inline, expected)
        self.assertTrue(grid)
        self.assertTrue(resizable)
        self.assertEqual(splittable, {})
        self.assertEqual(layout, {coordinate: (1, 1) for coordinate in expected})
        self.assertIs(repeated, False)
        self.assertEqual(mode, "CELL")

    def test_edit_exact_cell_keeps_neighbors_and_other_parts(self):
        data = table_package()
        texts, flags, paragraphs, others = table_state(data)
        edited = replace_cell(data, table_ref(), (1, 0), "변경 값")
        new_texts, new_flags, new_paragraphs, new_others = table_state(edited)
        self.assertEqual(new_texts, {**texts, (1, 0): "변경 값"})
        self.assertEqual((new_flags, new_paragraphs[::2], new_others), (flags, paragraphs[::2], others))
        verify_cell(edited, edited, table_ref(), (1, 0))

        neighbor = replace_cell(edited, table_ref(), (0, 1), "다른 셀")
        with self.assertRaises(ValueError):
            verify_cell(edited, neighbor, table_ref(), (1, 0))
        stale = table_ref((("머리 A", "머리 B"), ("이전 값", "값 2")))
        with self.assertRaisesRegex(ValueError, STALE_CELL):
            replace_cell(data, stale, (1, 0), "변경 값")

    def test_page_mode_and_repeated_header_change_only_their_flags(self):
        data = table_package()
        texts, flags, paragraphs, others = table_state(data)
        self.assertIs(set_table_page_mode(data, table_ref(), "CELL"), data)
        paged = set_table_page_mode(data, table_ref(), "TABLE")
        repeated = set_repeated_header(paged, table_ref(), True)
        new_texts, new_flags, new_paragraphs, new_others = table_state(repeated)
        self.assertEqual(new_flags, {**flags, "pageBreak": "TABLE", "repeatHeader": "1"})
        self.assertEqual((new_texts, new_paragraphs, new_others), (texts, paragraphs, others))
        catalog = cell_catalog(repeated, [table_ref()])[ADDRESS]
        self.assertEqual(catalog[5:7], (True, "TABLE"))
        self.assertEqual(table_state(set_repeated_header(repeated, table_ref(), False))[1]["repeatHeader"], "0")
        with self.assertRaisesRegex(ValueError, TABLE_PAGINATION_ERROR):
            set_table_page_mode(data, table_ref(), "PAGE")

    def test_unsafe_tables_are_blocked_without_a_new_package(self):
        locked = table_package(lock="1")
        self.assertEqual(cell_catalog(locked, [table_ref()]), {})
        for label, call in (
            ("locked cell", lambda: replace_cell(locked, table_ref(), (1, 0), "변경")),
            ("locked mode", lambda: set_table_page_mode(locked, table_ref(), "TABLE")),
            ("no header row", lambda: set_repeated_header(table_package(header=False), table_ref(), True)),
        ):
            with self.subTest(case=label), self.assertRaises(ValueError):
                call()

        protected = table_package(protect=(0, 1))
        supported, grid, *_ = cell_catalog(protected, [table_ref()])[ADDRESS]
        self.assertNotIn((0, 1), supported)
        self.assertFalse(grid)
        with self.assertRaisesRegex(ValueError, STALE_CELL):
            replace_cell(protected, table_ref(), (0, 1), "변경")
        duplicate = [table_ref(), dict(table_ref(), control=1)]
        self.assertEqual(cell_catalog(table_package(), duplicate), {})

    def test_split_of_an_unmerged_cell_reports_the_span_rule(self):
        editor = PagedEditor.__new__(PagedEditor)
        with self.assertRaisesRegex(ValueError, UNSAFE_SPAN):
            editor.change_span(b"", {}, [1, 0], {"span": None}, {"change": "split"})


if __name__ == "__main__":
    unittest.main()
