"""DOCX canvas navigation and range color fixtures exercise the native Word XML."""
from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lxml import etree

from blank_documents import blank_bytes
from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.paged_editor import PagedEditor, color_docx_span, docx_navigation_blocks
from editing import WORD, XML_SPACE, open_package, parse_part, rewrite_package
import store


W = f"{{{WORD}}}"
PART = "word/document.xml"
LEFT = "Left 한글 Alpha"
RIGHT = "Right 한글 Bravo"
WRAPPED = " ".join(f"token{i:02d}" for i in range(30))


def add(parent, name, **attributes):
    return etree.SubElement(parent, W + name, {W + key: value for key, value in attributes.items()})


def run(paragraph, value, mark="b", rgb="24548F"):
    node = add(paragraph, "r")
    props = add(node, "rPr")
    add(props, mark)
    add(props, "color", val=rgb, themeColor="accent1")
    add(props, "sz", val="22")
    text = add(node, "t")
    text.set(XML_SPACE, "preserve")
    text.text = value
    return node


def fixture():
    with open_package(blank_bytes("docx")) as archive:
        root = parse_part(archive, PART)
        body = root.find(W + "body")
        section = body.find(W + "sectPr")
        for node in tuple(body):
            if node != section:
                body.remove(node)
        wrapped, short, empty, manual, following = [etree.Element(W + "p") for _ in range(5)]
        for paragraph in (wrapped, short, empty, manual, following):
            section.addprevious(paragraph)
        add(add(wrapped, "pPr"), "ind", right="3500")
        run(wrapped, WRAPPED)
        run(short, "tiny")
        add(add(empty, "pPr"), "spacing", before="0", after="0")
        run(manual, LEFT[:7])
        first = run(manual, LEFT[7:], "i", "654094")
        add(first, "br")
        tail = add(first, "t")
        tail.text = RIGHT[:7]
        run(manual, RIGHT[7:], "i", "225544")
        run(following, "following paragraph")
        table = etree.Element(W + "tbl")
        section.addprevious(table)
        grid = add(table, "tblGrid")
        for _ in range(2):
            add(grid, "gridCol", w="3500")
        for number in range(2):
            row = add(table, "tr")
            for side in ("left", "right"):
                cell = add(row, "tc")
                add(add(cell, "tcPr"), "tcW", w="3500", type="dxa")
                run(add(cell, "p"), f"{side} cell {number}")
        new_page = etree.Element(W + "p")
        section.addprevious(new_page)
        add(add(new_page, "pPr"), "pageBreakBefore")
        run(new_page, "Second page text")
        return rewrite_package(archive, {PART: root})


def package_content(data):
    with open_package(data) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def text_properties(data):
    """Flatten source characters without depending on how XML runs are split."""
    with open_package(data) as archive:
        root = parse_part(archive, PART)
        chars = []
        for node in root.iter(W + "t"):
            props = node.getparent().find(W + "rPr")
            color = props.find(W + "color")
            other = [etree.tostring(child) for child in props if child is not color]
            chars.extend((char, dict(color.attrib), other) for char in node.text or "")
        paragraph_props = [etree.tostring(node) for node in root.iter(W + "pPr")]
        breaks = [node.get(W + "type") for node in root.iter(W + "br")]
        return chars, paragraph_props, breaks


class DocxEditorSelectionTests(unittest.TestCase):
    def assert_only_recolored(self, before, after, start, end):
        old, old_paragraph_props, old_breaks = text_properties(before)
        new, paragraph_props, breaks = text_properties(after)
        self.assertEqual(len(old), len(new))
        self.assertEqual(old_paragraph_props, paragraph_props)
        self.assertEqual(old_breaks, breaks)
        for index, ((letter, color, style), actual) in enumerate(zip(old, new, strict=True)):
            expected = {W + "val": "CE2B38"} if start <= index < end else color
            self.assertEqual(actual, (letter, expected, style), index)
        self.assertEqual({k: v for k, v in package_content(before).items() if k != PART},
                         {k: v for k, v in package_content(after).items() if k != PART})

    def test_collapsed_color_is_rejected_and_single_range_keeps_mixed_runs(self):
        original = fixture()
        blocks = docx_navigation_blocks(original)
        target = {"id": next(block["id"] for block in blocks if block["text"] == LEFT)}
        with closing(PagedEditor("docx", original)) as editor:
            with self.assertRaisesRegex(ValueError, "먼저 선택"):
                editor.apply(original, "color", None, target, "CE2B38", [3, 3])
            with self.assertRaisesRegex(ValueError, "먼저 선택"):
                editor.apply(original, "color", None, target, "CE2B38")
            colored = editor.apply(original, "color", None, target, "CE2B38", [5, 10])
        start = len(WRAPPED) + len("tiny")
        self.assert_only_recolored(original, colored, start + 5, start + 10)

    def test_reverse_multiblock_color_updates_only_selected_characters(self):
        original = fixture()
        blocks = docx_navigation_blocks(original)
        ids = {block["text"]: block["id"] for block in blocks}
        endpoints = [[ids["following paragraph"], 4], [ids[LEFT], 5]]
        colored = color_docx_span(original, [blocks], endpoints, "CE2B38")
        start = len(WRAPPED) + len("tiny")
        end = start + len(LEFT) + len(RIGHT) + 4
        self.assert_only_recolored(original, colored, start + 5, end)
        with self.assertRaises(ValueError):
            color_docx_span(original, [blocks], [[ids[LEFT], -1], endpoints[0]], "CE2B38")
        with self.assertRaises(ValueError):
            color_docx_span(original, [[block for block in blocks if block["id"] != ids[RIGHT]]],
                            endpoints, "CE2B38")

    @unittest.skipUnless(os.getenv("DOCVERS_QA_RENDER_WORD"), "requires Word renderer")
    def test_render_and_save_reopen_keeps_native_range_and_prior_version(self):
        original = fixture()
        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), closing(CanvasSession()) as canvas:
            folder = Path(directory)
            store.initialize()
            store.set_desktop_review(False)
            source = folder / "selection.docx"
            source.write_bytes(original)
            doc = register(str(source), "Synthetic DOCX caret and color")
            base = detail(doc, "main")["branch"]["head_id"]
            opened = canvas.open(doc, "main", base, 1)
            objects = {item["text"]: item for item in opened["objects"]}
            self.assertGreater(len(objects[WRAPPED]["word_rows"]), 1)
            self.assertTrue(objects[""]["blank_caret"])
            self.assertEqual(len(objects[LEFT]["word_rows"]), 1)
            self.assertEqual(len(objects[RIGHT]["word_rows"]), 1)
            self.assertIn("left cell 1", objects)
            self.assertEqual(opened["count"], 2)
            next_page = canvas.page(number=2)
            self.assertTrue(any(item["text"] == "Second page text" for item in next_page["objects"]))
            canvas.page(number=1)
            first, last = objects[LEFT]["id"], objects["following paragraph"]["id"]
            canvas.page(number=1, operation="color", target={"id": last}, value="CE2B38",
                        text_span=[[first, 5], [last, 4]])
            colored = canvas.active().data
            self.assertEqual(canvas.page(number=1, operation="undo")["dirty"], False)
            self.assertEqual(canvas.active().data, original)
            canvas.page(number=1, operation="redo")
            self.assertEqual(canvas.active().data, colored)
            saved = canvas.save("Synthetic selection color", 1)
            target = folder / "reopened.docx"
            save_file(doc, saved["id"], str(target), "docx", overwrite=False)
            self.assertEqual(target.read_bytes(), colored)
            reopened = register(str(target), "Reopened synthetic DOCX")
            canvas.open(reopened, "main", detail(reopened, "main")["branch"]["head_id"], 1)
            self.assertEqual(canvas.active().data, colored)
            prior = folder / "prior.docx"
            save_file(doc, base, str(prior), "docx", overwrite=False)
            self.assertEqual(prior.read_bytes(), original)
        first_offset = len(WRAPPED) + len("tiny") + 5
        self.assert_only_recolored(original, colored, first_offset,
                                   first_offset - 5 + len(LEFT) + len(RIGHT) + 4)


if __name__ == "__main__":
    unittest.main()
