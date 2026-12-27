"""Test the table clipboard rules on synthetic HWPX without a layout engine."""

from dataclasses import replace
import re
import unittest

from desktop import object_move, table_clipboard
from desktop.document_objects import HANGUL
from editing import open_package, parse_part, rewrite_package
from test_document_objects import hangul_boundary_package

SECTION = "Contents/section0.xml"
TABLE = [0, 5, 0]


def paragraphs(data):
    with open_package(data) as archive:
        return table_clipboard.signatures(parse_part(archive, SECTION), synthetic_ids=False)


class HangulTableClipboardTests(unittest.TestCase):
    def setUp(self):
        self.data = hangul_boundary_package()
        self.convert = lambda *_: self.fail("HWPX clipboard requested an external conversion")

    def test_copy_cut_and_paste_keep_adjacent_paragraphs_and_table_contents(self):
        original = paragraphs(self.data)
        fragment, cut = table_clipboard.cut_table("hwpx", self.data, self.data, TABLE, self.convert)
        self.assertRegex(fragment.text, r"\AMoving table\n\[GitDoc 표 조각 [0-9a-f]{16}\]\Z")
        self.assertEqual(paragraphs(cut), original[:5] + original[6:])
        pasted = table_clipboard.paste_table("hwpx", cut, cut, fragment, 0, 2, "before", self.convert)
        result = paragraphs(pasted)
        self.assertEqual(result[:2] + result[3:], paragraphs(cut))
        reopened = table_clipboard.copy_table("hwpx", pasted, pasted, [0, 2, 0])
        self.assertEqual(reopened.content, fragment.content)

    def test_rejects_cross_format_style_mismatch_and_forbidden_destinations(self):
        fragment = table_clipboard.copy_table("hwpx", self.data, self.data, TABLE)
        for candidate, index, edge, message in (
            (replace(fragment, extension="hwp"), 2, "before", table_clipboard.FORMAT),
            (replace(fragment, styles="different"), 2, "before", table_clipboard.STYLES),
            (fragment, 0, "before", table_clipboard.SECTION_START),
            (fragment, 99, "after", table_clipboard.BOUNDARY),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, re.escape(message)):
                table_clipboard.paste_table("hwpx", self.data, self.data, candidate, 0, index, edge, self.convert)

    def test_rejects_protected_cells(self):
        with open_package(self.data) as archive:
            root = parse_part(archive, SECTION)
            next(root[5].iter(HANGUL + "tc")).set("protect", "1")
            protected = rewrite_package(archive, {SECTION: root})
        with self.assertRaisesRegex(ValueError, re.escape(table_clipboard.SELECT)):
            table_clipboard.copy_table("hwpx", protected, protected, TABLE)
