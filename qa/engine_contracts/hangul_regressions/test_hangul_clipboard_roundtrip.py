import re
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from lxml import etree

from desktop import object_move, table_clipboard
from desktop.document_objects import HANGUL
from desktop.exporting import convert_format
from desktop.hangul_format import HEADER, HH
from desktop.paged_editor import PagedEditor, rhwp
from editing import open_package, parse_part, rewrite_package
from extract import matches_format
from preview import PreviewError, rhwp_command

SECTION = "Contents/section0.xml"


def fill_cells(table, prefix, border=None):
    for index, cell in enumerate(table.iter(HANGUL + "tc")):
        paragraph = cell.find(f"{HANGUL}subList/{HANGUL}p")
        object_move.remove_line_segments(paragraph)
        run = paragraph.find(HANGUL + "run")
        if run is None:
            run = etree.Element(HANGUL + "run", charPrIDRef="0")
            paragraph.insert(0, run)
        text = run.find(HANGUL + "t")
        if text is None:
            text = etree.SubElement(run, HANGUL + "t")
        text.text = f"{prefix}{index + 1}"
        if border is not None:
            cell.set("borderFillIDRef", border)


def synthetic_tables(folder):
    """A body with two native tables whose sizes, cell text and cell borders differ."""
    rhwp(["gen-table"], folder)
    rhwp(["edit", "delete-table", "output/gen_table.hwp", "--table", "0", "-o", "blank.hwp"], folder)
    rhwp(["edit", "insert-text", "blank.hwp", "--text", "GitDoc object demo", "-o", "sample.hwp"], folder)
    rhwp(["export-hwpx", str(folder / "sample.hwp"), str(folder / "sample.hwpx")], folder)
    base = (folder / "sample.hwpx").read_bytes()
    editor = PagedEditor("hwpx", base)
    try:
        editor.page(1)
        for shape in ([2, 3], [3, 2]):
            item = next(item for item in editor.page_objects if "GitDoc" in item["text"])
            offset = len(item["text"])
            editor.page(1, operation="table", value=shape, target={"id": item["id"]}, selection=[offset, offset])
        inserted = editor.data
    finally:
        editor.close()
    with open_package(base) as archive:
        first = deepcopy(parse_part(archive, SECTION)[0])
    with open_package(inserted) as archive:
        root = parse_part(archive, SECTION)
        fills = [node.get("id") for node in parse_part(archive, HEADER).iter(HH + "borderFill")]
        small, large = sorted((deepcopy(node) for node in root.iter(HANGUL + "tbl")),
                              key=lambda node: node.get("rowCnt"))
        current = next(small.iter(HANGUL + "tc")).get("borderFillIDRef")
        fill_cells(small, "A")
        fill_cells(large, "B", next((fill for fill in fills if fill != current), None))
        small.set("id", "7001")
        large.set("id", "7002")
        for child in list(root):
            root.remove(child)
        root.append(first)
        style = first.find(HANGUL + "run").get("charPrIDRef")
        for index, content in enumerate((small, "Between", large, "Tail"), 1):
            paragraph = etree.SubElement(root, HANGUL + "p", {
                "id": str(index), "paraPrIDRef": first.get("paraPrIDRef", "0"),
                "styleIDRef": first.get("styleIDRef", "0"), "pageBreak": "0", "columnBreak": "0", "merged": "0"})
            run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef=style)
            if isinstance(content, str):
                etree.SubElement(run, HANGUL + "t").text = content
            else:
                run.append(content)
        return rewrite_package(archive, {SECTION: root})


def hwpx_form(extension, data):
    return convert_format("hwp", "hwpx", data) if extension == "hwp" else data


def table_structure(table):
    def attributes(node):
        return dict(node.attrib) if node is not None else {}

    cells = tuple(
        (attributes(cell.find(HANGUL + "cellAddr")), attributes(cell.find(HANGUL + "cellSpan")),
         attributes(cell.find(HANGUL + "cellSz")), attributes(cell.find(HANGUL + "cellMargin")),
         cell.get("borderFillIDRef"), "".join(node.text or "" for node in cell.iter(HANGUL + "t")))
        for cell in table.iter(HANGUL + "tc"))
    shape = tuple(attributes(table.find(HANGUL + name)) for name in ("sz", "pos", "outMargin", "inMargin"))
    return ((int(table.get("rowCnt")), int(table.get("colCnt"))),
            {key: value for key, value in table.attrib.items() if key != "id"}, shape, cells)


def body(extension, data):
    """Top-level paragraphs in order: body text, or the full structure of a table."""
    with open_package(hwpx_form(extension, data)) as archive:
        root = parse_part(archive, SECTION)
    items = []
    for paragraph in root.findall(HANGUL + "p"):
        table = paragraph.find(f"{HANGUL}run/{HANGUL}tbl")
        if table is not None:
            items.append(("table", table_structure(table)))
        else:
            items.append(("text", "".join(node.text or "" for node in paragraph.findall(f"{HANGUL}run/{HANGUL}t"))))
    return items


class HangulTableClipboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            rhwp_command()
        except PreviewError as error:
            raise unittest.SkipTest(str(error)) from error
        staging = tempfile.TemporaryDirectory()
        cls.addClassCleanup(staging.cleanup)
        hwpx = synthetic_tables(Path(staging.name))
        cls.documents = {"hwpx": hwpx, "hwp": convert_format("hwpx", "hwp", hwpx)}

    def open(self, extension, data=None):
        editor = PagedEditor(extension, data or self.documents[extension])
        self.addCleanup(editor.close)
        return editor, editor.page(1)

    @staticmethod
    def table_moves(page):
        return [move["address"] for move in page["object_moves"]
                if move["kind"] == "table" and not move.get("reason")]

    @staticmethod
    def paragraph_id(editor, text):
        return next(item["id"] for item in editor.page_objects if item["text"] == text)

    @staticmethod
    def selected(editor, action, page, address):
        return editor.page(1, operation="table_clipboard", value={
            "action": action, "kind": "table", "address": address,
            "digest": page["edit_digest"], "layout": page["move_layout"]})

    @staticmethod
    def paste(editor, page, clipboard, destination):
        return editor.page(1, operation="table_clipboard", value={
            "action": "paste", "clipboard": clipboard, "digest": page["edit_digest"],
            "destination": destination})

    def test_native_shortcuts_copy_cut_and_paste_whole_tables(self):
        for extension in ("hwpx", "hwp"):
            with self.subTest(extension=extension):
                self.check_clipboard(extension)

    def check_clipboard(self, extension):
        editor, page = self.open(extension)
        original = editor.data
        initial = body(extension, original)
        self.assertEqual([kind for kind, _ in initial], ["text", "table", "text", "table", "text"])
        small, large = initial[1][1], initial[3][1]
        self.assertEqual((small[0], large[0]), ((2, 3), (3, 2)))
        self.assertNotEqual(small[3], large[3])
        first, second = self.table_moves(page)

        copied = self.selected(editor, "copy", page, first)
        text = copied["table_clipboard"]["text"]
        self.assertRegex(text, r"\AA1\tA2\tA3\nA4\tA5\tA6\n\[GitDoc 표 조각 [0-9a-f]{16}\]\Z")
        self.assertIn(extension.upper(), copied["table_clipboard"]["message"])
        self.assertEqual((editor.data, editor.position, copied["dirty"]), (original, 0, False))
        tail = self.paragraph_id(editor, "Tail")
        token = re.search(r"([0-9a-f]{16})\]\Z", text)[1]
        for clipboard, destination, message in (
                ("external text", {"id": tail, "offset": 4}, table_clipboard.EXTERNAL),
                (text.replace(token, "0" * 16), {"id": tail, "offset": 4}, table_clipboard.STALE),
                (text, {"id": tail, "offset": 2}, table_clipboard.BOUNDARY)):
            with self.assertRaisesRegex(ValueError, re.escape(message)):
                self.paste(editor, copied, clipboard, destination)
        self.assertEqual((editor.data, editor.position), (original, 0))

        # Windows clipboards may return CRLF line endings for the same fragment.
        pasted = self.paste(editor, copied, text.replace("\n", "\r\n"), {"id": tail, "offset": 4})
        after_paste = initial + [("table", small)]
        self.assertEqual(body(extension, editor.data), after_paste)
        self.assertEqual(len(self.table_moves(pasted)), 3)
        with self.assertRaisesRegex(ValueError, re.escape(object_move.STALE)):
            self.paste(editor, copied, text, {"id": tail, "offset": 4})
        self.assertEqual(body(extension, editor.data), after_paste)
        editor.page(1, operation="undo")
        self.assertEqual(body(extension, editor.data), initial)
        redone = editor.page(1, operation="redo")
        self.assertEqual(body(extension, editor.data), after_paste)

        pasted_data = editor.data
        with patch.object(table_clipboard.CLIPBOARD, "keep", side_effect=OSError("clipboard store")):
            with self.assertRaises(OSError):
                self.selected(editor, "cut", redone, second)
        self.assertEqual((editor.data, editor.position), (pasted_data, 1))
        cut = self.selected(editor, "cut", redone, second)
        after_cut = [item for index, item in enumerate(after_paste) if index != 3]
        self.assertEqual(body(extension, editor.data), after_cut)
        with self.assertRaisesRegex(ValueError, re.escape(object_move.STALE)):
            self.selected(editor, "cut", redone, second)
        self.assertEqual(body(extension, editor.data), after_cut)

        between = self.paragraph_id(editor, "Between")
        moved = self.paste(editor, cut, cut["table_clipboard"]["text"], {"id": between, "offset": 0})
        final = after_cut[:2] + [("table", large)] + after_cut[2:]
        self.assertEqual(body(extension, editor.data), final)
        self.assertEqual(len(self.table_moves(moved)), 3)
        for operation, expected in (("undo", after_cut), ("undo", after_paste), ("redo", after_cut),
                                    ("redo", final)):
            editor.page(1, operation=operation)
            self.assertEqual(body(extension, editor.data), expected, operation)

        saved = editor.final_data()
        self.assertTrue(matches_format(extension, saved))
        self.assertEqual(body(extension, saved), final)
        reopened, page = self.open(extension, saved)
        self.assertEqual(body(extension, reopened.data), final)
        self.assertEqual(len(self.table_moves(page)), 3)

    def test_cross_format_and_style_mismatch_are_rejected(self):
        editor, page = self.open("hwpx")
        copied = self.selected(editor, "copy", page, self.table_moves(page)[0])
        text = copied["table_clipboard"]["text"]
        other, _ = self.open("hwp")
        original = other.data
        with self.assertRaisesRegex(ValueError, re.escape(table_clipboard.FORMAT)):
            self.paste(other, other.page(1), text, {"id": self.paragraph_id(other, "Tail"), "offset": 4})
        self.assertEqual(other.data, original)
        with open_package(self.documents["hwpx"]) as archive:
            restyled = rewrite_package(archive, {HEADER: archive.read(HEADER) + b"\n<!-- other styles -->"})
        different, page = self.open("hwpx", restyled)
        with self.assertRaisesRegex(ValueError, re.escape(table_clipboard.STYLES)):
            self.paste(different, page, text, {"id": self.paragraph_id(different, "Tail"), "offset": 4})
        self.assertEqual(different.data, restyled)

    def test_protected_cells_are_not_copied_as_tables(self):
        with open_package(self.documents["hwpx"]) as archive:
            root = parse_part(archive, SECTION)
            large = next(node for node in root.iter(HANGUL + "tbl") if node.get("rowCnt") == "3")
            next(large.iter(HANGUL + "tc")).set("protect", "1")
            protected = rewrite_package(archive, {SECTION: root})
        editor, page = self.open("hwpx", protected)
        address = next(move["address"] for move in page["object_moves"]
                       if move["kind"] == "table" and move["address"][1] == 3)
        with self.assertRaisesRegex(ValueError, re.escape(table_clipboard.UNSUPPORTED)):
            self.selected(editor, "copy", page, address)
        self.assertEqual(editor.data, protected)


if __name__ == "__main__":
    unittest.main()
