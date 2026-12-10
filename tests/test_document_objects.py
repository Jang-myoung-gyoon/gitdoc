import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import olefile
from lxml import etree
from PIL import Image, ImageChops
from pypdfium2 import PdfDocument, raw

import store
from blank_documents import blank_bytes
from desktop import object_move
from desktop.bridge import CanvasSession
from desktop.document_objects import DRAWING, HANGUL, WORD_SHAPES, WORD_TAG, word, word_shape, word_table
from desktop.exporting import convert_format
from desktop.hangul_cells import xml_signature
from desktop.hangul_format import HEADER, HH, format_paragraph, property_signature
from desktop.paged_editor import PagedEditor, hangul_insert_order, normalized, rhwp
from editing import open_package, parse_part, rewrite_package
from extract import matches_format
from mcp_server import get_preview_info, register_document, render_document_page
from preview import BUNDLED_BIN, PreviewError, executable, office_profile, preview_path, rhwp_command, run_office_converter
from workflow import review_revision


def inline_state(data, extension):
    if extension == "hwp":
        data = convert_format("hwp", "hwpx", data)
    with open_package(data) as archive:
        header = parse_part(archive, HEADER)
        body = parse_part(archive, "Contents/section0.xml")
    styles = {node.get("id"): property_signature(node) for node in header.iter(HH + "charPr")}
    paragraphs, geometry = [], []
    for paragraph in body.findall(HANGUL + "p"):
        text = []
        for run in paragraph.findall(HANGUL + "run"):
            for node in run:
                if node.tag == HANGUL + "t":
                    text.extend((char, styles[run.get("charPrIDRef")]) for char in node.text or "")
                elif node.tag == HANGUL + "rect":
                    geometry.append((len(text), node.get("instid"), property_signature(node)))
        paragraphs.append(text)
    return paragraphs, geometry


class ObjectBoundaryTests(unittest.TestCase):
    def test_docx_shape_moves_within_a_styled_run_without_moving_its_text(self):
        tag = WORD_TAG
        with open_package(blank_bytes("docx")) as archive:
            part, root, layout = object_move.source_body(archive)
            paragraph = layout.parent.find(tag + "p")
            paragraph.clear()
            mixed = word(paragraph, "r")
            word(word(mixed, "rPr"), "b")
            word(mixed, "t").text = "AB"
            control = word_shape("rectangle", 1, False)[0][0]
            mixed.append(control)
            word(mixed, "t").text = "CD"
            signature = xml_signature(control)
            source = rewrite_package(archive, {part: root})

        moved, address, _, _ = object_move.reorder(source, "shape", [0, 0, 0], [0], "text", offset=3)
        self.assertEqual(address, (0, 0, 0))
        with open_package(moved) as archive:
            _, _, layout = object_move.source_body(archive)
            runs = layout.parent.find(tag + "p").findall(tag + "r")
            self.assertEqual(
                ["".join(t.text for t in run.findall(tag + "t")) for run in runs],
                ["ABC", "", "D"],
            )
            self.assertTrue(all(run.find(f"{tag}rPr/{tag}b") is not None for run in runs))
            self.assertEqual(xml_signature(runs[1][-1]), signature)

    def test_wrapped_line_drop_splits_the_native_runs_and_preserves_the_table(self):
        tag = WORD_TAG
        first, second = "Bold opening ", "Italic ending"
        original = blank_bytes("docx")
        with open_package(original) as archive:
            _, root, layout = object_move.source_body(archive)
            body = layout.parent
            paragraph = body.find(tag + "p")
            paragraph.clear()
            bold = word(paragraph, "r")
            word(word(bold, "rPr"), "b")
            word(bold, "t").text = first
            italic = word(paragraph, "r")
            word(word(italic, "rPr"), "i")
            word(italic, "t").text = second
            table = word_table(2, 2)
            table.find(f".//{tag}tc/{tag}p").append(etree.Element(tag + "r"))
            word(table.find(f".//{tag}tc/{tag}p/{tag}r"), "t").text = "Cell data"
            paragraph.addnext(table)
            original_signature = xml_signature(table)
            document = rewrite_package(archive, {"word/document.xml": root})
        boxes = {("paragraph", (0,)): [.1, .1, .4, .35],
                 ("table", (0,)): [.1, .3, .4, .4]}
        lines = [
            [[char, [.1 + i*.02, y, .11 + i*.02, y+.02]]
             for i, char in enumerate(value) if not char.isspace()]
            for value, y in ((first, .11), (second, .16), ("Cell data", .31))
        ]
        with open_package(document) as archive:
            _, _, layout = object_move.source_body(archive)
            rows = object_move.rendered_text_rows(layout, boxes, lines, normalized)
            move, = object_move.page_moves(layout, boxes, rows)
        line = next(target for target in move["targets"] if target["edge"] == "text" and "line" in target)
        self.assertEqual(line["offset"], len(first))
        moved, _, _, _ = object_move.reorder(document, "table", [0], [0], "text", offset=line["offset"])
        with open_package(moved) as archive:
            _, _, layout = object_move.source_body(archive)
            left, middle, right, _ = layout.parent
            self.assertEqual(xml_signature(middle), original_signature)
            self.assertEqual((left.findtext(f"{tag}r/{tag}t"), right.findtext(f"{tag}r/{tag}t")), (first, second))
            self.assertIsNotNone(left.find(f"{tag}r/{tag}rPr/{tag}b"))
            self.assertIsNotNone(right.find(f"{tag}r/{tag}rPr/{tag}i"))

        resized, _ = object_move.page_resize(moved, "table", [0], (12, 8), 36)
        with open_package(resized) as archive:
            _, _, layout = object_move.source_body(archive)
            left, middle, right, _ = layout.parent
            self.assertEqual([int(column.get(tag + "w")) for column in
                              middle.findall(f"{tag}tblGrid/{tag}gridCol")], [4500, 4740])
            self.assertEqual(middle.find(f".//{tag}trHeight").get(tag + "hRule"), "atLeast")
            self.assertEqual(middle.findtext(f".//{tag}tc/{tag}p/{tag}r/{tag}t"), "Cell data")
            self.assertEqual((left.findtext(f"{tag}r/{tag}t"), right.findtext(f"{tag}r/{tag}t")), (first, second))
        with self.assertRaisesRegex(ValueError, object_move.SIZE):
            object_move.page_resize(moved, "table", [0], (-300, 0), 36)


def hangul_boundary_package():
    """Two tables and several paragraphs, one with an editor Enter stored as hp:lineBreak."""
    section = etree.Element("{http://www.hancom.co.kr/hwpml/2011/section}sec")

    def paragraph(index, *parts):
        node = etree.SubElement(section, HANGUL + "p", id=str(index), paraPrIDRef="0")
        text = etree.SubElement(etree.SubElement(node, HANGUL + "run", charPrIDRef="0"), HANGUL + "t")
        text.text = parts[0]
        for part in parts[1:]:
            etree.SubElement(text, HANGUL + "lineBreak").tail = part
        return node

    def table(index, value):
        node = etree.SubElement(section, HANGUL + "p", id=str(index), paraPrIDRef="0")
        grid = etree.SubElement(etree.SubElement(node, HANGUL + "run", charPrIDRef="0"), HANGUL + "tbl",
                                rowCnt="1", colCnt="1")
        etree.SubElement(grid, HANGUL + "sz", width="8000", widthRelTo="ABSOLUTE",
                         height="1000", heightRelTo="ABSOLUTE", protect="0")
        etree.SubElement(grid, HANGUL + "pos", treatAsChar="1")
        cell = etree.SubElement(etree.SubElement(grid, HANGUL + "tr"), HANGUL + "tc")
        sublist = etree.SubElement(cell, HANGUL + "subList")
        inner = etree.SubElement(etree.SubElement(etree.SubElement(sublist, HANGUL + "p", id="0"),
                                                  HANGUL + "run", charPrIDRef="0"), HANGUL + "t")
        inner.text = value
        for name in ("cellAddr", "cellSpan", "cellSz"):
            etree.SubElement(cell, HANGUL + name)

    paragraph(0, "Intro")
    table(1, "Other table")
    paragraph(2, "Alpha")
    paragraph(3, "Line one", "Line two")
    paragraph(4, "Omega")
    table(5, "Moving table")
    paragraph(6, "Tail")
    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("mimetype", "application/hwp+zip")
        package.writestr("Contents/content.hpf", "<package/>")
        package.writestr(HEADER, etree.tostring(etree.Element(HH + "head")))
        package.writestr("Contents/section0.xml", etree.tostring(section))
    return output.getvalue()


def hangul_page_break_shape_package():
    """An inline rectangle in the paragraph that starts page 2, as GitDoc inserts it."""
    section = etree.Element("{http://www.hancom.co.kr/hwpml/2011/section}sec")
    core = "{http://www.hancom.co.kr/hwpml/2011/core}"

    def paragraph(index, text, **attributes):
        node = etree.SubElement(section, HANGUL + "p", id=str(index), paraPrIDRef="0", **attributes)
        run = etree.SubElement(node, HANGUL + "run", charPrIDRef="0")
        etree.SubElement(run, HANGUL + "t").text = text
        return run

    paragraph(0, "Intro")
    run = paragraph(1, "AB", pageBreak="1")
    # rhwp writes an empty control wrapper ahead of the text of a page-break paragraph.
    run.insert(0, etree.Element(HANGUL + "ctrl"))
    rect = etree.SubElement(run, HANGUL + "rect", id="7", lock="0", groupLevel="0")
    size = {"width": "9070", "height": "4252"}
    etree.SubElement(rect, HANGUL + "sz", widthRelTo="ABSOLUTE", heightRelTo="ABSOLUTE", protect="0", **size)
    etree.SubElement(rect, HANGUL + "pos", treatAsChar="1", holdAnchorAndSO="0")
    for tag in ("orgSz", "curSz"):
        etree.SubElement(rect, HANGUL + tag, **size)
    etree.SubElement(rect, HANGUL + "flip", horizontal="0", vertical="0")
    etree.SubElement(rect, HANGUL + "rotationInfo", angle="0", centerX="4535", centerY="2126")
    matrices = etree.SubElement(rect, HANGUL + "renderingInfo")
    for name in ("transMatrix", "scaMatrix", "rotMatrix"):
        etree.SubElement(matrices, core + name, e1="1", e2="0", e3="0", e4="0", e5="1", e6="0")
    for index, (x, y) in enumerate(((0, 0), (9070, 0), (9070, 4252), (0, 4252))):
        etree.SubElement(rect, f"{core}pt{index}", x=str(x), y=str(y))
    etree.SubElement(run, HANGUL + "t").text = "CD"
    paragraph(2, "Tail")
    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("mimetype", "application/hwp+zip")
        package.writestr("Contents/content.hpf", "<package/>")
        package.writestr(HEADER, etree.tostring(etree.Element(HH + "head")))
        package.writestr("Contents/section0.xml", etree.tostring(section))
    return output.getvalue()


class HangulPageBreakShapeTests(unittest.TestCase):
    boxes = {
        ("paragraph", (0, 0)): [.1, .10, .8, .12],
        ("paragraph", (0, 1)): [.1, .10, .8, .16],
        ("shape", (0, 1, 0)): [.2, .10, .4, .16],
        ("paragraph", (0, 2)): [.1, .20, .8, .22],
    }

    def paragraphs(self, data):
        with open_package(data) as archive:
            root = parse_part(archive, "Contents/section0.xml")
        return [(node.get("pageBreak", "0"), "".join(node.itertext()),
                 [child.tag.removeprefix(HANGUL) for run in node for child in run])
                for node in root.findall(HANGUL + "p")]

    def test_inline_shape_in_page_break_paragraph_takes_canvas_handles(self):
        data = hangul_page_break_shape_package()
        with open_package(data) as archive:
            _, _, body = object_move.source_body(archive, 0)
            shape, = body.inline
            self.assertEqual((shape.kind, shape.address), ("shape", (0, 1, 0)))
            self.assertTrue(body.allowed(shape))
            # The host paragraph itself still cannot move across its page break.
            self.assertFalse(body.allowed(body.blocks[1]))
            move = next(move for move in object_move.page_moves(body, self.boxes) if move["kind"] == "shape")
        self.assertNotIn("reason", move)
        self.assertTrue(move["resize"])
        self.assertIn(([0, 2], "after"), [(t["address"], t["edge"]) for t in move["targets"]])

    def test_moving_and_resizing_keep_one_page_break_on_the_host(self):
        data = hangul_page_break_shape_package()
        before = self.paragraphs(data)
        self.assertEqual(before[1], ("1", "ABCD", ["ctrl", "t", "rect", "t"]))

        within, address, _, _ = object_move.reorder(data, "shape", [0, 1, 0], [0, 1], "text",
                                                    section=0, offset=1)
        self.assertEqual(address, (0, 1, 0))
        host = self.paragraphs(within)[1]
        self.assertEqual(host[:2], ("1", "ABCD"))
        self.assertEqual(host[2].count("rect"), 1)
        self.assertEqual(host[2][0], "ctrl")

        out, address, _, _ = object_move.reorder(data, "shape", [0, 1, 0], [0, 2], "after", section=0)
        moved = self.paragraphs(out)
        self.assertEqual(address, (0, 3))
        self.assertEqual([page_break for page_break, _, _ in moved], ["0", "1", "0", "0"])
        self.assertEqual(moved[1], ("1", "ABCD", ["ctrl", "t", "t"]))
        self.assertEqual(moved[3][2], ["rect"])

        resized, _ = object_move.page_resize(data, "shape", [0, 1, 0], (12 * 72 / 25.4, 0), 15, section=0)
        with open_package(resized) as archive:
            root = parse_part(archive, "Contents/section0.xml")
        rect = root.find(f".//{HANGUL}rect")
        self.assertEqual(round(int(rect.find(HANGUL + "sz").get("width")) * 25.4 / 7200), 44)
        self.assertEqual(self.paragraphs(resized)[1][:2], ("1", "ABCD"))


class HangulParagraphBoundaryTests(unittest.TestCase):
    boxes = {
        ("paragraph", (0, 0)): [.1, .10, .8, .12],
        ("table", (0, 1, 0)): [.1, .14, .6, .18],
        ("paragraph", (0, 2)): [.1, .21, .8, .23],
        ("paragraph", (0, 3)): [.1, .26, .8, .31],
        ("paragraph", (0, 4)): [.1, .34, .8, .36],
        ("table", (0, 5, 0)): [.1, .39, .6, .45],
        ("paragraph", (0, 6)): [.1, .48, .8, .50],
    }

    def test_line_break_paragraph_keeps_boundaries_and_each_gap_is_one_band(self):
        data = hangul_boundary_package()
        with open_package(data) as archive:
            _, _, body = object_move.source_body(archive, 0)
            self.assertTrue(body.allowed(body.blocks[3]))
            moves = object_move.page_moves(body, self.boxes)
        move = next(move for move in moves if move["address"] == [0, 5, 0])
        lines = [target for target in move["targets"] if "line" in target and target["edge"] != "text"]
        # The Enter-made line break no longer ends the walk toward earlier paragraphs.
        self.assertIn(([0, 2], "before"), [(t["address"], t["edge"]) for t in lines])
        # One target per source boundary; "after A" never duplicates "before B".
        bands = [tuple(target["band"]) for target in lines if "band" in target]
        self.assertEqual(len(bands), len(set(bands)))
        self.assertEqual(len({target["line"][1] for target in lines}), len(lines))
        expected = {(.31, .34), (.23, .26), (.18, .21)}
        self.assertTrue(expected <= {tuple(round(v, 4) for v in band) for band in bands}, bands)
        for target in lines:
            if "band" in target:
                self.assertAlmostEqual(target["line"][1], sum(target["band"]) / 2)
        tail = next(target for target in lines if target["address"] == [0, 6])
        self.assertNotIn("band", tail)

    def test_drop_into_gap_reorders_only_the_moving_table(self):
        data = hangul_boundary_package()
        with open_package(data) as archive:
            _, root, _ = object_move.source_body(archive, 0)
            other = xml_signature(root[1])
            moving = xml_signature(root[5])
            broken = xml_signature(root[3])
        moved, address, _, order = object_move.reorder(data, "table", [0, 5, 0], [0, 2], "before", section=0)
        self.assertEqual(order, [0, 1, 5, 2, 3, 4, 6])
        self.assertEqual(address, (0, 2, 0))
        with open_package(moved) as archive:
            root = parse_part(archive, "Contents/section0.xml")
        self.assertEqual([xml_signature(root[i]) for i in (1, 2, 4)], [other, moving, broken])
        self.assertEqual(root[4].find(f"{HANGUL}run/{HANGUL}t").text, "Line one")
        self.assertEqual(root[4].find(f".//{HANGUL}lineBreak").tail, "Line two")


class DocumentObjectChecks:
    @classmethod
    def setUpClass(cls):
        staging = tempfile.TemporaryDirectory()
        cls.addClassCleanup(staging.cleanup)
        cls.folder = folder = Path(staging.name)
        database = patch.object(store, "DATABASE", folder / "objects.sqlite3")
        database.start()
        cls.addClassCleanup(database.stop)
        store.initialize()
        store.set_desktop_review(True)
        cls.prepare_samples(folder)

    def test_paged_canvas_find_and_replace_keep_pending_text_and_undo(self):
        for extension in self.extensions:
            with self.subTest(extension=extension):
                editor = PagedEditor(extension, (self.folder / f"sample.{extension}").read_bytes())
                self.addCleanup(editor.close)
                initial = editor.page(1)
                original = editor.data
                target = {"id": next(item["id"] for item in initial["objects"] if item["text"] == "GitDoc object demo")}
                found = editor.page(1, operation="find", value={"find": "object"})
                self.assertEqual((found["selected"], found["text_selection"]), (target, [7, 13]))
                self.assertFalse(found["dirty"])
                edit = {"target": target, "text": "object object", "undo": []}
                with self.assertRaisesRegex(ValueError, "찾을 문구가 없습니다"):
                    editor.page(1, operation="find", value={"find": "missing"}, text_edit=edit)
                self.assertEqual(editor.data, original)
                found = editor.page(1, operation="find", value={"find": "object"}, text_edit=edit)
                self.assertEqual(found["text_selection"], [0, 6])
                next_hit = editor.page(1, operation="find", value={"find": "object", "after": found["find_hit"]})
                self.assertEqual(next_hit["text_selection"], [7, 13])
                replaced = editor.page(1, operation="replace_all", value={"find": "object", "replacement": "본문"})
                self.assertTrue(replaced["replace_applied"])
                self.assertTrue(any(item["text"] == "본문 본문" for item in replaced["objects"]))
                undone = editor.page(1, operation="undo")
                self.assertTrue(any(item["text"] == "object object" for item in undone["objects"]))

    def test_native_objects_save_reopen_and_render(self):
        for extension in self.extensions:
            with self.subTest(extension=extension):
                self.check_format(extension)

    def insert(self, session, extension, operation, value, offset=None):
        options = {}
        if extension in ("hwp", "hwpx"):
            item = next(item for item in session.working.page_objects if "GitDoc" in item["text"])
            if offset is None:
                offset = len(item["text"])
            options = {"target": {"id": item["id"]}, "selection": [offset, offset]}
        return session.page(number=1, operation=operation, value=value, **options)

    def check_format(self, extension):
        path = self.folder / f"sample.{extension}"
        original = path.read_bytes()
        version = register_document(str(path), path.name)["version"]
        document_id, base = version["document_id"], version["id"]
        session = CanvasSession()
        self.addCleanup(session.close)
        opened = session.open(document_id, "main", base, 1)
        initial_image = self.image(opened)
        with self.assertRaises(ValueError):
            session.page(number=1, operation="table", value=[0, 3])
        self.assertEqual(session.working.position, 0)
        inserted = self.insert(session, extension, "table", [2, 3])
        self.assertIsNotNone(ImageChops.difference(self.image(inserted), initial_image).getbbox())
        self.assertFalse(session.page(number=1, operation="undo")["dirty"])
        redo = session.page(number=1, operation="redo")
        self.assertTrue(redo["dirty"])
        previous_image = self.image(redo)
        for shape in WORD_SHAPES:
            edited = self.insert(session, extension, "shape", shape)
            changed_image = self.image(edited)
            self.assertIsNotNone(ImageChops.difference(previous_image, changed_image).getbbox(), shape)
            previous_image = changed_image
        result = session.save("Insert native objects", 1)
        self.assertEqual(result["status"], "pending")
        with store.database(readonly=True) as db:
            before = store.find_version(db, document_id, base, "content")
            after = store.find_version(db, document_id, result["id"], "content, extension, filename")
            self.assertEqual(before["content"], original)
            self.assertEqual(after["extension"], extension)
            self.assertEqual(after["filename"], path.name)
            self.assertTrue(matches_format(extension, after["content"]))
            self.assertEqual(store.find_branch(db, document_id, "main")["head_id"], base)
        self.check_objects(extension, after["content"])
        preview = get_preview_info(document_id, result["id"], base)
        self.assertEqual(preview["page_counts"], [1, 1])
        _, image = render_document_page(document_id, result["id"])
        self.assertEqual(image.to_image_content().mimeType, "image/png")
        self.assertTrue(image.data.startswith(b"\x89PNG"))

    def test_delete_selected_existing_table(self):
        for extension in self.extensions:
            with self.subTest(extension=extension):
                path = self.folder / f"sample.{extension}"
                version = register_document(str(path), f"Existing table {extension}")["version"]
                document_id, base = version["document_id"], version["id"]
                session = CanvasSession()
                self.addCleanup(session.close)
                session.open(document_id, "main", base, 1)
                first = self.insert(session, extension, "table", [2, 3])
                stale = {"address": first["tables"][0]["address"], "digest": first["edit_digest"]}
                self.insert(session, extension, "table", [3, 4])
                added = session.save("Create two tables", 1)["id"]
                review_revision(document_id, added, "approve", base)
                existing = session.open(document_id, "main", added, 1)
                self.assertEqual(len(existing["tables"]), 2)
                with self.assertRaises(ValueError):
                    session.page(number=1, operation="delete_table", value=stale)
                chosen = next(table for table in existing["tables"] if table["rows"] == 2)
                action = {"address": chosen["address"], "digest": existing["edit_digest"]}
                before_image = self.image(existing)
                updated = session.page(number=1, operation="delete_table", value=action)
                self.assertIsNotNone(ImageChops.difference(self.image(updated), before_image).getbbox())
                self.assertEqual([(table["rows"], table["columns"]) for table in updated["tables"]], [(3, 4)])
                self.assertEqual(len(session.page(number=1, operation="undo")["tables"]), 2)
                self.assertEqual(len(session.page(number=1, operation="redo")["tables"]), 1)
                result = session.save("Delete the selected table", 1)
                self.assertEqual(result["status"], "pending")
                with store.database(readonly=True) as db:
                    old = store.find_version(db, document_id, added, "content")
                    new = store.find_version(db, document_id, result["id"], "content, extension")
                self.assertEqual(new["extension"], extension)
                self.assertCountEqual(self.table_sizes(extension, old["content"]), [(2, 3), (3, 4)])
                self.assertEqual(self.table_sizes(extension, new["content"]), [(3, 4)])
                self.assertEqual(get_preview_info(document_id, result["id"], added)["page_counts"], [1, 1])

    def test_existing_adjacent_shapes_are_edited_by_source_address(self):
        for extension in self.extensions:
            with self.subTest(extension=extension):
                self.check_shape_edits(extension)

    def test_move_existing_page_objects_through_the_bridge(self):
        for extension in self.extensions:
            if extension == "doc":
                continue
            for kind in ("shape", "table"):
                with self.subTest(extension=extension, kind=kind):
                    self.check_page_object_move(extension, kind)

    def check_page_object_move(self, extension, kind):
        path = self.folder / f"sample.{extension}"
        version = register_document(str(path), f"Move {kind} in {extension}")["version"]
        document, original = version["document_id"], version["id"]
        session = CanvasSession()
        self.addCleanup(session.close)
        session.open(document, "main", original, 1)
        self.insert(session, extension, "table", [2, 3])
        for _ in range(2):
            self.insert(session, extension, "shape", "rectangle")
        base = session.save("Create adjacent native objects", 1)["id"]
        review_revision(document, base, "approve", original)
        page = session.open(document, "main", base, 1)
        source = session.working.data
        matches = [obj for obj in page["object_moves"] if obj["kind"] == kind]
        self.assertEqual(len(matches), 2 if kind == "shape" else 1)
        move = matches[-1]
        destination = move["targets"][0]
        request = dict(digest=page["edit_digest"], layout=page["move_layout"], kind=kind,
                       address=move["address"], destination=destination["address"], edge=destination["edge"])

        def drop(value, number=1):
            return session.page(number=number, operation="move_page_object", value=value)

        with self.assertRaises(ValueError):
            drop(request, 2)
        with self.assertRaises(ValueError):
            drop(dict(request, destination=[999]))
        refreshed = session.page(number=1)
        with self.assertRaises(ValueError):
            drop(request)
        self.assertEqual(session.working.data, source)
        self.assertFalse(refreshed["undo"])
        request["layout"] = refreshed["move_layout"]
        if extension == "hwpx" and kind == "shape":
            # A drop can be structurally valid but lose the exact source address
            # when the candidate is paginated. Keep the previous page and undo state.
            with patch("desktop.paged_editor.object_move.page_moves", return_value=[]):
                with self.assertRaisesRegex(ValueError, "문단 경계"):
                    drop(request)
            self.assertEqual(session.working.data, source)
            self.assertEqual(session.working.position, 0)
            self.assertEqual(session.working.current_key, refreshed["edit_digest"])
            self.assertEqual(session.working.move_layout, refreshed["move_layout"])
        before_png = self.image(refreshed)
        moved = drop(request)
        self.assertTrue(moved["undo"])
        self.assertNotEqual(moved["edit_digest"], refreshed["edit_digest"])
        self.assertIsNotNone(ImageChops.difference(before_png, self.image(moved)).getbbox())
        self.assertEqual(session.working.position, 1)
        undo = session.page(number=1, operation="undo")
        self.assertEqual(undo["edit_digest"], page["edit_digest"])
        self.assertEqual(session.working.data, source)
        self.assertEqual(session.page(number=1, operation="redo")["edit_digest"], moved["edit_digest"])
        revision = session.save("Move the selected native object", 1)
        review_revision(document, revision["id"], "approve", base)
        reopened = session.open(document, "main", revision["id"], 1)
        self.assertEqual(reopened["edit_digest"], moved["edit_digest"])
        self.assertEqual(reopened["object_moves"], moved["object_moves"])
        with store.database(readonly=True) as db:
            saved = store.find_version(db, document, revision["id"], "content, extension")
            unchanged = store.find_version(db, document, base, "content")
            original_record = store.find_version(db, document, original, "content")
        self.assertEqual(saved["extension"], extension)
        self.assertTrue(matches_format(extension, saved["content"]))
        self.assertEqual(unchanged["content"], source)
        self.assertEqual(original_record["content"], path.read_bytes())
        self.assertEqual(self.table_sizes(extension, saved["content"]), [(2, 3)])
        before = self.native_body_signature(extension, source)
        after = self.native_body_signature(extension, saved["content"])
        self.assertNotEqual(before, after)
        self.assertCountEqual(before, after)

    def test_move_existing_objects_to_text_and_resize_through_the_bridge(self):
        for extension in ("docx", "hwp", "hwpx"):
            if extension not in self.extensions:
                continue
            for kind in ("shape", "table"):
                with self.subTest(extension=extension, kind=kind):
                    self.check_text_drop_and_resize(extension, kind)

    def check_text_drop_and_resize(self, extension, kind):
        path = self.folder / f"sample.{extension}"
        original = register_document(str(path), f"Character drop and resize of {kind} in {extension}")["version"]
        document, base = original["document_id"], original["id"]
        canvas = CanvasSession()
        self.addCleanup(canvas.close)
        canvas.open(document, "main", base, 1)
        self.insert(canvas, extension, kind, "rectangle" if kind == "shape" else [2, 3])
        prepared = canvas.save("Create a native object", 1)["id"]
        review_revision(document, prepared, "approve", base)
        page = canvas.open(document, "main", prepared, 1)
        before = canvas.working.data
        move = next(move for move in page["object_moves"] if move["kind"] == kind)

        def drag(page, address, **request):
            return canvas.page(number=1, operation="move_page_object", value={
                "digest": page["edit_digest"], "layout": page["move_layout"],
                "kind": kind, "address": address, **request,
            })

        if extension == "docx":
            with open_package(before) as archive:
                root = parse_part(archive, "word/document.xml")
                paragraphs = root.findall(f"{WORD_TAG}body/{WORD_TAG}p")
                paragraph_address = [next(index for index, paragraph in enumerate(paragraphs)
                                          if "GitDoc object demo" in "".join(paragraph.itertext()))]
        else:
            paragraph_address = [0, 0]
        target = next(target for target in move["targets"]
                      if target.get("stops") and target["address"] == paragraph_address)
        self.assertIn(7, [offset for offset, _ in target["stops"]])
        with self.assertRaises(ValueError):
            drag(page, move["address"], destination=target["address"], edge="text", offset=999)
        self.assertTrue(canvas.working.data == before)
        before_image = self.image(page)
        moved = drag(page, move["address"], destination=target["address"], edge="text", offset=7)
        self.assertEqual(canvas.working.position, 1)
        moved_image = self.image(moved)
        self.assertIsNotNone(ImageChops.difference(before_image, moved_image).getbbox())
        address = next(move["address"] for move in moved["object_moves"] if move["kind"] == kind)
        if kind == "shape":
            self.assertEqual(len(address), 3)
        else:
            self.assertCountEqual([item["text"].strip() for item in moved["objects"]
                                   if item.get("text", "").strip() in {"GitDoc", "object demo"}],
                                  ["GitDoc", "object demo"])
        with self.assertRaises(ValueError):
            drag(moved, address, size_delta=[-0.9, 0.0])
        self.assertEqual(canvas.working.position, 1)

        resized = drag(moved, address, size_delta=[-.016, .01])
        self.assertEqual(canvas.working.position, 2)
        resized_image = self.image(resized)
        self.assertIsNotNone(ImageChops.difference(moved_image, resized_image).getbbox())
        self.assertEqual(canvas.page(number=1, operation="undo")["edit_digest"], moved["edit_digest"])
        self.assertEqual(canvas.page(number=1, operation="undo")["edit_digest"], page["edit_digest"])
        self.assertTrue(canvas.working.data == before)
        self.assertEqual(canvas.page(number=1, operation="redo")["edit_digest"], moved["edit_digest"])
        self.assertEqual(canvas.page(number=1, operation="redo")["edit_digest"], resized["edit_digest"])
        saved = canvas.save("Place inside text and resize", 1)["id"]
        review_revision(document, saved, "approve", prepared)
        reopened = canvas.open(document, "main", saved, 1)
        self.assertEqual(reopened["object_moves"], resized["object_moves"])
        self.assertIsNone(ImageChops.difference(resized_image, self.image(reopened)).getbbox())
        if kind == "table":
            self.check_resized_table_cell_edit(canvas, reopened, address)
        with store.database(readonly=True) as db:
            revision = store.find_version(db, document, saved, "content, extension")
            self.assertEqual(revision["extension"], extension)
            self.assertTrue(matches_format(extension, revision["content"]))
            self.assertTrue(store.find_version(db, document, prepared, "content")["content"] == before)
            self.assertTrue(store.find_version(db, document, base, "content")["content"] == path.read_bytes())

    def check_resized_table_cell_edit(self, canvas, page, address):
        table = next(table for table in page["tables"] if table["address"] == address)
        chosen = next(cell for cell in table["cells"] if cell["coordinate"] == [0, 0])
        neighbor = next(cell for cell in table["cells"] if cell["coordinate"] == [0, 1])
        self.assertEqual(chosen["inline"]["text"], "")

        def edit(page, text, changes):
            return canvas.page(number=1, operation="edit_inline_cell", value={
                "address": address, "coordinate": [0, 0], "digest": page["edit_digest"],
                "text": text, "changes": changes,
            })

        typed = edit(page, "한글 A", [[0, 0, "한글 A"]])
        deleted = edit(typed, "한글", [[2, 4, ""]])
        after = next(table for table in deleted["tables"] if table["address"] == address)
        values = {tuple(cell["coordinate"]): cell["inline"]["text"] for cell in after["cells"]}
        self.assertEqual(values[0, 0], "한글")
        self.assertEqual(values[0, 1], neighbor["inline"]["text"])

    @staticmethod
    def native_body_signature(extension, data):
        if extension == "hwp":
            data = convert_format("hwp", "hwpx", data)
        with open_package(data) as archive:
            if extension == "docx":
                body = parse_part(archive, "word/document.xml").find(WORD_TAG + "body")
            else:
                body = parse_part(archive, "Contents/section0.xml")
            return [xml_signature(node, skip=frozenset({HANGUL + "linesegarray"}),
                                  synthetic_ids=extension == "hwp") for node in body]

    def check_shape_edits(self, extension):
        path = self.folder / f"sample.{extension}"
        version = register_document(str(path), f"Adjacent shapes {extension}")["version"]
        document, original = version["document_id"], version["id"]
        session = CanvasSession()
        self.addCleanup(session.close)
        session.open(document, "main", original, 1)
        self.insert(session, extension, "table", [2, 3])
        for kind in ("rectangle", "rectangle", "arrow"):
            self.insert(session, extension, "shape", kind)
        base = session.save("Create a table and three adjacent shapes", 1)["id"]
        review_revision(document, base, "approve", original)
        before = session.open(document, "main", base, 1)
        if extension == "doc" and len(before["shapes"]) != 3:
            with open_package(session.working.data) as archive:
                root = parse_part(archive, "word/document.xml")
                xml = "".join(etree.tostring(paragraph, encoding="unicode", with_tail=False)
                              for paragraph in root.findall(f"{WORD_TAG}body/{WORD_TAG}p"))
            self.fail(f"Expected three existing shapes, got {before['shapes']}. "
                      f"Converted synthetic DOC body paragraphs: {xml}")
        self.assertEqual(len(before["shapes"]), 3)
        old_image = self.image(before)
        rectangles = [item for item in before["shapes"] if item["kind"] == "rectangle"]
        self.assertEqual(len(rectangles), 2)
        self.assertEqual(rectangles[0]["size"], rectangles[1]["size"])

        def action(result, address, operation, **extra):
            return session.page(number=1, operation=operation,
                                value={"digest": result["edit_digest"], "address": address, **extra})

        first, second = [item["address"] for item in rectangles]
        with self.assertRaises(ValueError):
            action(before, second, "shape_size", size=[40, 900])
        size = [45, 22]
        resized = action(before, second, "shape_size", size=size)
        edits = {item["address"][1]: item["size"] for item in resized["shapes"]}
        self.assertEqual((edits[first[1]], edits[second[1]]), (rectangles[0]["size"], size))
        self.assertIsNotNone(ImageChops.difference(self.image(resized), old_image).getbbox())
        with self.assertRaises(ValueError):
            action(before, second, "delete_shape")

        moved = action(resized, second, "shape_up")
        self.assertEqual(next(item["address"] for item in moved["shapes"] if item["size"] == size), first)
        undone = session.page(number=1, operation="undo")
        self.assertEqual(next(item["address"] for item in undone["shapes"] if item["size"] == size), second)
        redone = session.page(number=1, operation="redo")
        self.assertEqual(redone["shapes"], moved["shapes"])
        updated = session.save("Resize and move the chosen rectangle", 1)["id"]
        review_revision(document, updated, "approve", base)
        reopened = session.open(document, "main", updated, 1)
        self.assertEqual(next(item["address"] for item in reopened["shapes"] if item["size"] == size), first)
        unchanged = [item for item in reopened["shapes"] if item["address"] != first]
        removed = action(reopened, first, "delete_shape")
        self.assertEqual([(item["kind"], item["size"]) for item in unchanged],
                         [(item["kind"], item["size"]) for item in removed["shapes"]])
        saved = session.save("Remove the chosen rectangle", 1)
        self.assertEqual(saved["status"], "pending")
        review_revision(document, saved["id"], "approve", updated)
        self.assertEqual(session.open(document, "main", saved["id"], 1)["shapes"], removed["shapes"])

        with store.database(readonly=True) as db:
            source = store.find_version(db, document, original, "content")
            base_record = store.find_version(db, document, base, "content, extracted")
            final = store.find_version(db, document, saved["id"], "content, extension, extracted")
        self.assertEqual(source["content"], path.read_bytes())
        self.assertEqual(final["extension"], extension)
        self.assertEqual(self.table_sizes(extension, base_record["content"]), [(2, 3)])
        self.assertEqual(self.table_sizes(extension, final["content"]), [(2, 3)])
        self.assertIn("GitDoc object demo", final["extracted"])
        self.assertEqual(get_preview_info(document, saved["id"], base)["page_counts"], [1, 1])
        _, page = render_document_page(document, saved["id"])
        self.assertEqual(page.to_image_content().mimeType, "image/png")

    @staticmethod
    def table_sizes(extension, data):
        if extension in ("hwp", "hwpx"):
            hwpx = convert_format("hwp", "hwpx", data) if extension == "hwp" else data
            with open_package(hwpx) as archive:
                root = parse_part(archive, "Contents/section0.xml")
                return [(int(node.get("rowCnt")), int(node.get("colCnt"))) for node in root.iter(HANGUL + "tbl")]
        docx = convert_format("doc", "docx", data) if extension == "doc" else data
        with open_package(docx) as archive:
            root = parse_part(archive, "word/document.xml")
            return [(len(table.findall(WORD_TAG + "tr")),
                     len(table.findall(f"{WORD_TAG}tblGrid/{WORD_TAG}gridCol")))
                    for table in root.iter(WORD_TAG + "tbl")]

    @staticmethod
    def image(page):
        return Image.open(io.BytesIO(Path(page["image"]).read_bytes())).convert("RGB")

    def check_objects(self, extension, data):
        if extension in ("doc", "docx"):
            saved_as_docx = convert_format("doc", "docx", data) if extension == "doc" else data
            with open_package(saved_as_docx) as archive:
                root = parse_part(archive, "word/document.xml")
                table = root.find(f".//{WORD_TAG}tbl")
                rows = table.findall(WORD_TAG + "tr")
                self.assertEqual([len(row.findall(WORD_TAG + "tc")) for row in rows], [3, 3])
                self.assertFalse(any(path.startswith("word/media/") for path in archive.namelist()))
                if extension == "docx":
                    self.assertCountEqual([node.get("prst") for node in root.iter(f"{{{DRAWING}}}prstGeom")],
                                          WORD_SHAPES.values())
                else:
                    with open_package(convert_format("doc", "odt", data)) as odt:
                        root = parse_part(odt, "content.xml")
                    geometry = root.findall(".//{*}enhanced-geometry")
                    draw = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"
                    types = {node.get(draw + "type") for node in geometry}
                    self.assertTrue({"rectangle", "ellipse", "isosceles-triangle", "right-arrow"} <= types)
            pdf = preview_path(extension, hashlib.sha256(data).hexdigest(), lambda: data)
            with PdfDocument(pdf) as reopened:
                coordinates = []
                for shape in reopened[0].get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]):
                    left, bottom, right, top = shape.get_bounds()
                    if 70 <= right - left <= 115 and 25 <= top - bottom <= 55:
                        coordinates.append((bottom + top) / 2)
                coordinates.sort()
                # Fill and outline usually produce separate path objects at the same position.
                visible_shapes = bool(coordinates) + sum(y - previous > 20
                                                        for previous, y in zip(coordinates, coordinates[1:]))
                self.assertEqual(visible_shapes, 4)
            return
        saved_as_hwpx = convert_format("hwp", "hwpx", data) if extension == "hwp" else data
        with open_package(saved_as_hwpx) as archive:
            root = parse_part(archive, "Contents/section0.xml")
            table = root.find(f".//{HANGUL}tbl")
            self.assertEqual((table.get("rowCnt"), table.get("colCnt")), ("2", "3"))
            self.assertEqual(len(root.findall(f".//{HANGUL}rect")), 1)
            self.assertEqual(len(root.findall(f".//{HANGUL}ellipse")), 1)
            polygons = [node.findall("{*}pt") for node in root.iter(HANGUL + "polygon")]
            self.assertCountEqual([len(points) for points in polygons], [4, 8])
            for points in polygons:
                self.assertEqual(points[0].attrib, points[-1].attrib)
            for kind in ("rect", "ellipse", "polygon"):
                for shape in root.iter(HANGUL + kind):
                    paragraph = next(shape.iterancestors(HANGUL + "p"))
                    self.assertEqual("".join(node.text or "" for node in paragraph.iter(HANGUL + "t")), "")
            self.assertIsNone(root.find(f".//{HANGUL}pic"))


class WordDocumentObjectTests(DocumentObjectChecks, unittest.TestCase):
    extensions = ("doc", "docx")

    @staticmethod
    def prepare_samples(folder):
        try:
            soffice = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError as error:
            raise unittest.SkipTest(str(error)) from error
        source = folder / "sample.txt"
        source.write_text("GitDoc object demo\nSecond paragraph\n", encoding="utf-8")
        profile = office_profile(folder)
        run_office_converter(soffice, ["--headless", "--convert-to", "docx",
                                       "--outdir", str(folder), str(source)], profile, folder)
        docx = (folder / "sample.docx").read_bytes()
        (folder / "sample.doc").write_bytes(convert_format("docx", "doc", docx))

    def test_docx_table_width_options_round_trip_as_native_properties(self):
        version = register_document(str(self.folder / "sample.docx"), "Word table width options")["version"]
        document_id, base = version["document_id"], version["id"]
        session = CanvasSession()
        self.addCleanup(session.close)
        session.open(document_id, "main", base, 1)
        for mode, width in (("window", None), ("contents", None), ("fixed", 22)):
            page = session.page(number=1, operation="table", value={
                "dimensions": [2, 2], "fit": mode, "width_mm": width,
            })
            self.assertTrue(page["image"])
        with self.assertRaisesRegex(ValueError, "너비"):
            session.page(number=1, operation="table", value={
                "dimensions": [2, 2], "fit": "fixed", "width_mm": 0,
            })
        updated = session.save("Set three table width behaviors", 1)["id"]
        with store.database(readonly=True) as db:
            saved = store.find_version(db, document_id, updated, "content, extension")
            self.assertEqual(saved["extension"], "docx")
            self.assertEqual(store.find_version(db, document_id, base, "content")["content"],
                             (self.folder / "sample.docx").read_bytes())
        with open_package(saved["content"]) as archive:
            root = parse_part(archive, "word/document.xml")
        tables = root.findall(f".//{WORD_TAG}tbl")
        actual = {}
        for table in tables:
            width = table.find(f"{WORD_TAG}tblPr/{WORD_TAG}tblW")
            kind = width.get(WORD_TAG + "type")
            layout = table.find(f"{WORD_TAG}tblPr/{WORD_TAG}tblLayout")
            grid = table.findall(f"{WORD_TAG}tblGrid/{WORD_TAG}gridCol")
            cells = table.findall(f".//{WORD_TAG}tcW")
            actual[kind] = (width.get(WORD_TAG + "w"),
                            None if layout is None else layout.get(WORD_TAG + "type"),
                            [column.get(WORD_TAG + "w") for column in grid],
                            [cell.get(WORD_TAG + "type") for cell in cells])
        self.assertEqual(len(tables), 3)
        self.assertEqual(actual["pct"], ("5000", None, ["4500"] * 2, ["dxa"] * 4))
        self.assertEqual(actual["auto"], ("0", "autofit", ["360"] * 2, ["dxa"] * 4))
        self.assertEqual(actual["dxa"], ("2494", "fixed", ["1247"] * 2, ["dxa"] * 4))
        review_revision(document_id, updated, "approve", base)
        self.assertTrue(session.open(document_id, "main", updated, 1)["image"])

    def test_adjacent_tables_stay_distinct_in_saved_doc(self):
        path = self.folder / "sample.doc"
        version = register_document(str(path), "Adjacent Word tables")["version"]
        document_id, base = version["document_id"], version["id"]
        session = CanvasSession()
        self.addCleanup(session.close)
        session.open(document_id, "main", base, 1)
        for size in ([2, 3], [3, 4]):
            session.page(number=1, operation="table", value=size)
        updated = session.save("Add two tables", 1)["id"]
        with store.database(readonly=True) as db:
            saved = store.find_version(db, document_id, updated, "content")["content"]
        with open_package(convert_format("doc", "docx", saved)) as archive:
            root = parse_part(archive, "word/document.xml")
            tables = root.findall(f".//{WORD_TAG}tbl")
            self.assertEqual([len(node.findall(WORD_TAG + "tr")) for node in tables], [2, 3])


class HangulDocumentObjectTests(DocumentObjectChecks, unittest.TestCase):
    extensions = ("hwp", "hwpx")

    @staticmethod
    def prepare_samples(folder):
        try:
            rhwp_command()
        except PreviewError as error:
            raise unittest.SkipTest(str(error)) from error
        rhwp(["gen-table"], folder)
        rhwp(["edit", "delete-table", "output/gen_table.hwp", "--table", "0", "-o", "blank.hwp"], folder)
        rhwp(["edit", "insert-text", "blank.hwp", "--text", "GitDoc object demo",
              "-o", "sample.hwp"], folder)
        rhwp(["export-hwpx", str(folder / "sample.hwp"), str(folder / "sample.hwpx")], folder)

    def test_hangul_objects_insert_at_the_middle_of_rendered_text(self):
        text = "앞문장ABC뒷문장" + " 한글과 Latin 글자가 함께 있는 문장" * 8
        rhwp(["edit", "insert-text", "blank.hwp", "--text", text, "-o", "caret.hwp"], self.folder)
        rhwp(["export-hwpx", "caret.hwp", "caret.hwpx"], self.folder)
        for extension in ("hwp", "hwpx"):
            path = self.folder / f"caret.{extension}"
            original = path.read_bytes()
            cases = (("table", [2, 3], "tbl", 0), ("table", [2, 3], "tbl", 6),
                     ("shape", "arrow", "polygon", 6))
            for operation, value, kind, offset in cases:
                with self.subTest(extension=extension, operation=operation, offset=offset):
                    entry = register_document(str(path), f"Caret {extension} {operation} {offset}")["version"]
                    doc, base = entry["document_id"], entry["id"]
                    canvas = CanvasSession()
                    self.addCleanup(canvas.close)
                    initial = canvas.open(doc, "main", base, 1)
                    original_image = self.image(initial)
                    paragraph = next(item for item in initial["objects"] if item["text"] == text)
                    boxes = paragraph["glyph_boxes"]
                    self.assertTrue({0, 3, 4, 5, 6}.issubset(index for index, _ in boxes))
                    self.assertGreater(boxes[-1][1][1], boxes[0][1][1])
                    target = {"id": paragraph["id"]}
                    for selection in (None, [2, 5]):
                        with self.assertRaisesRegex(ValueError, "커서"):
                            canvas.page(number=1, operation=operation, value=value, target=target, selection=selection)
                        self.assertEqual(canvas.working.data, original)
                    with patch.dict(paragraph, glyph_boxes=[]):
                        with self.assertRaisesRegex(ValueError, "글자 위치"):
                            canvas.page(number=1, operation=operation, value=value,
                                        target=target, selection=[offset, offset])
                        self.assertEqual(canvas.working.data, original)
                    changed = canvas.page(number=1, operation=operation, value=value,
                                          target=target, selection=[offset, offset])
                    inserted_image = self.image(changed)
                    self.assertIsNotNone(ImageChops.difference(original_image, inserted_image).getbbox())
                    self.assertFalse(canvas.page(number=1, operation="undo")["dirty"])
                    self.assertEqual(canvas.working.data, original)
                    self.assertTrue(canvas.page(number=1, operation="redo")["dirty"])
                    proposal = canvas.save("Insert at the caret", 1)["id"]
                    with store.database(readonly=True) as db:
                        before = store.find_version(db, doc, base, "content")["content"]
                        saved = store.find_version(db, doc, proposal, "content, extension")
                    self.assertEqual(before, original)
                    self.assertEqual(saved["extension"], extension)
                    package = saved["content"]
                    if extension == "hwp":
                        package = convert_format("hwp", "hwpx", package)
                    with open_package(package) as archive:
                        body = parse_part(archive, "Contents/section0.xml")
                    parts = [node for paragraph in body.findall(HANGUL + "p")
                             for run in paragraph.findall(HANGUL + "run") for node in run]
                    objects = [index for index, node in enumerate(parts) if node.tag == HANGUL + kind]
                    self.assertEqual(len(objects), 1)
                    before_text = "".join(node.text or "" for node in parts[:objects[0]] if node.tag == HANGUL + "t")
                    after_text = "".join(node.text or "" for node in parts[objects[0]+1:] if node.tag == HANGUL + "t")
                    self.assertEqual((before_text, after_text), (text[:offset], text[offset:]))
                    review_revision(doc, proposal, "approve", base)
                    reopened = canvas.open(doc, "main", proposal, 1)
                    if operation == "table":
                        self.assertEqual(len(reopened["tables"]), 1)
                    self.assertIsNone(ImageChops.difference(self.image(reopened), inserted_image).getbbox())

    def test_hangul_insertion_preserves_multiline_draft_and_restores_caret(self):
        text = "첫째 줄\n둘째 줄"
        for extension in ("hwp", "hwpx"):
            original = blank_bytes(extension)
            cases = (("table", [2, 2], "tbl", 7, text, text[7:], 0),
                     ("table", [2, 2], "tbl", 0, text, text, 0),
                     ("shape", "rectangle", "rect", 7, text, text, 7),
                     ("table", [2, 2], "tbl", 0, "", None, None),
                     ("shape", "rectangle", "rect", 0, "", None, None))
            for operation, value, tag, offset, draft, restored, caret in cases:
                with self.subTest(extension=extension, operation=operation, offset=offset, draft=bool(draft)):
                    with tempfile.TemporaryDirectory(dir=self.folder) as cache:
                        path = Path(cache) / f"insertion.{extension}"
                        path.write_bytes(original)
                        version = register_document(str(path), "Hangul insertion")["version"]
                        doc, base = version["document_id"], version["id"]
                        canvas = CanvasSession()
                        try:
                            initial = canvas.open(doc, "main", base, 1)
                            target = {"id": next(item["id"] for item in initial["objects"] if item["text"] == "")}
                            edit = {"target": target, "text": draft} if draft else None
                            changed = canvas.page(number=1, operation=operation, value=value, target=target,
                                                  selection=[offset, offset], text_edit=edit)
                            if restored is not None:
                                self.assertEqual(changed["hangul_selection"], [caret, caret])
                                identity = changed["selected"]["id"]
                                self.assertEqual(next(item["text"] for item in changed["objects"]
                                                      if item["id"] == identity), restored)
                            self.assertFalse(canvas.page(number=1, operation="undo")["dirty"])
                            self.assertEqual(canvas.working.data, original)
                            self.assertTrue(canvas.page(number=1, operation="redo")["dirty"])
                            proposal = canvas.save("Insert Hangul object", 1)["id"]
                            with store.database(readonly=True) as db:
                                saved = store.find_version(db, doc, proposal, "content, extension")
                            self.assertEqual(saved["extension"], extension)
                            package = saved["content"]
                            if extension == "hwp":
                                package = convert_format("hwp", "hwpx", package)
                            self.assertEqual(hangul_insert_order(package, 0)[:2], (draft, [(offset, tag)]))
                            review_revision(doc, proposal, "approve", base)
                            reopened = canvas.open(doc, "main", proposal, 1)
                            if operation == "table":
                                self.assertEqual(len(reopened["tables"]), 1)
                            self.assertTrue(Path(reopened["image"]).is_file())
                        finally:
                            canvas.close()

    def test_hangul_undo_keeps_typing_boundaries_after_leaving_the_paragraph(self):
        for extension in ("hwp", "hwpx"):
            with self.subTest(extension=extension):
                original = blank_bytes(extension)
                editor = PagedEditor(extension, original)
                self.addCleanup(editor.close)
                page = editor.page(1)
                target = {"id": next(item["id"] for item in page["objects"] if item["text"] == "")}
                editor.page(1, text_edit={"target": target, "text": "첫째 둘째\n셋째",
                                          "undo": ["첫째 ", "첫째 둘째", "첫째 둘째\n"]})
                for expected in ("첫째 둘째\n", "첫째 둘째", "첫째 ", ""):
                    page = editor.page(1, operation="undo")
                    self.assertEqual(next(item["text"] for item in page["objects"] if item["id"] == target["id"]),
                                     expected)
                self.assertFalse(page["dirty"])
                self.assertEqual(editor.data, original)
                for expected in ("첫째 ", "첫째 둘째", "첫째 둘째\n", "첫째 둘째\n셋째"):
                    page = editor.page(1, operation="redo")
                    self.assertEqual(next(item["text"] for item in page["objects"] if item["id"] == target["id"]),
                                     expected)
                editor.page(1, operation="undo")
                edited = editor.page(1, text_edit={"target": target, "text": "새 편집"})
                self.assertFalse(edited["redo"])

    def test_move_and_resize_the_selected_hangul_inline_shape(self):
        text = "앞문장한ABC 뒷문장"
        rhwp(["edit", "insert-text", "blank.hwp", "--text", text, "-o", "inline.hwp"], self.folder)
        rhwp(["edit", "insert-text", "inline.hwp", "--para", "1", "--text", "다른 문단",
              "-o", "styled-source.hwp"], self.folder)
        rhwp(["export-hwpx", "styled-source.hwp", "styled-source.hwpx"], self.folder)
        source = format_paragraph((self.folder/"styled-source.hwpx").read_bytes(), 0, 0, "color", "1852A3",
                                  selection=[2, 5], original=text)
        editor = PagedEditor("hwpx", source)
        self.addCleanup(editor.close)
        page = editor.page(1)
        for offset in (3, 4):
            target = next({"id": obj["id"]} for obj in page["objects"] if obj["text"] == text)
            page = editor.page(1, operation="shape", value="rectangle", target=target, selection=[offset, offset])
        fixture = editor.data
        for extension in ("hwp", "hwpx"):
            with self.subTest(extension=extension):
                native = convert_format("hwpx", "hwp", fixture) if extension == "hwp" else fixture
                path = self.folder / f"two-inline-shapes.{extension}"
                path.write_bytes(native)
                version = register_document(str(path), f"Two inline shapes {extension}")["version"]
                doc, base = version["document_id"], version["id"]
                canvas = CanvasSession()
                self.addCleanup(canvas.close)
                initial = canvas.open(doc, "main", base, 1)
                raster = self.image(initial)
                shapes = initial["shapes"]
                left, right = [shape["address"] for shape in shapes]
                self.assertEqual([shape["character"] for shape in shapes], [3, 4])
                self.assertEqual(shapes[0]["size"], shapes[1]["size"])
                original_text, original_geometry = inline_state(native, extension)

                def edit(snapshot, operation, **extra):
                    return canvas.page(number=1, operation=operation,
                                       value={"address": right, "digest": snapshot["edit_digest"], **extra})

                with self.assertRaisesRegex(ValueError, "본문 영역"):
                    edit(initial, "shape_size", size=[160, 30])
                self.assertEqual(canvas.working.data, native)
                moved = edit(initial, "shape_up")
                self.assertEqual(moved["shape_selection"], right)
                self.assertEqual([shape["character"] for shape in moved["shapes"]], [3, 3])
                self.assertIsNotNone(ImageChops.difference(raster, self.image(moved)).getbbox())
                self.assertFalse(moved["shapes"][1]["move_up"])
                moved_native = canvas.working.data
                with self.assertRaisesRegex(ValueError, "같은 본문 문단"):
                    edit(moved, "shape_up")
                with self.assertRaisesRegex(ValueError, "다시 선택"):
                    edit(initial, "shape_size", size=[22, 10])
                self.assertEqual(canvas.working.data, moved_native)

                moved_forward = edit(moved, "shape_down")
                self.assertEqual([shape["character"] for shape in moved_forward["shapes"]], [3, 4])
                self.assertEqual(canvas.page(number=1, operation="undo")["shapes"], moved["shapes"])
                resized = edit(moved, "shape_size", size=[22, 10])
                self.assertEqual(resized["shape_selection"], right)
                self.assertEqual(resized["shapes"][0]["size"], shapes[0]["size"])
                self.assertEqual(resized["shapes"][1]["size"], [22, 10])
                self.assertEqual(resized["shapes"][0]["address"], left)
                self.assertEqual(canvas.page(number=1, operation="undo")["shapes"], moved["shapes"])
                self.assertEqual(canvas.page(number=1, operation="redo")["shapes"], resized["shapes"])
                result = canvas.save("Move and resize the second inline shape", 1)
                review_revision(doc, result["id"], "approve", base)
                with store.database(readonly=True) as db:
                    self.assertEqual(store.find_version(db, doc, base, "content")["content"], native)
                    saved = store.find_version(db, doc, result["id"], "content, extension")
                self.assertEqual(saved["extension"], extension)
                text_after, geometry_after = inline_state(saved["content"], extension)
                self.assertEqual(text_after, original_text)
                self.assertEqual(geometry_after[0], original_geometry[0])
                self.assertEqual(geometry_after[1][:2], (3, original_geometry[1][1]))
                self.assertNotEqual(geometry_after[1][2], original_geometry[1][2])
                reopened = canvas.open(doc, "main", result["id"], 1)
                self.assertEqual(reopened["shapes"], resized["shapes"])
                item = next(obj for obj in reopened["objects"] if obj["text"] == text)
                self.assertIn(3, [offset for offset, _ in item["glyph_boxes"]])
                _, preview = render_document_page(doc, result["id"])
                self.assertTrue(preview.data.startswith(b"\x89PNG"))

    def test_resize_of_a_natively_inserted_hwp_shape_patches_only_its_section(self):
        # rhwp writes the inserted shape directly. The HWPX converter serializes the other
        # streams differently, so a resize must keep them from the current HWP bytes.
        text = "앞문장한ABC 뒷문장"
        rhwp(["edit", "insert-text", "blank.hwp", "--text", text, "-o", "native-inline.hwp"], self.folder)
        editor = PagedEditor("hwp", (self.folder / "native-inline.hwp").read_bytes())
        self.addCleanup(editor.close)
        page = editor.page(1)
        target = next({"id": obj["id"]} for obj in page["objects"] if obj["text"] == text)
        inserted = editor.page(1, operation="shape", value="rectangle", target=target, selection=[3, 3])
        before = editor.data
        shape = next(shape for shape in inserted["shapes"] if len(shape["address"]) == 3)
        resized = editor.page(1, operation="shape_size", value={
            "address": shape["address"], "digest": inserted["edit_digest"], "size": [22, 10]})
        self.assertEqual(next(item for item in resized["shapes"]
                              if item["address"] == shape["address"])["size"], [22, 10])
        section = ["BodyText", f"Section{shape['address'][0]}"]
        with olefile.OleFileIO(io.BytesIO(before)) as old, olefile.OleFileIO(io.BytesIO(editor.data)) as new:
            self.assertEqual(old.listdir(streams=True, storages=True), new.listdir(streams=True, storages=True))
            for path in old.listdir():
                if path != section:
                    self.assertEqual(old.openstream(path).read(), new.openstream(path).read(), path)
        text_before, _ = inline_state(before, "hwp")
        text_after, geometry_after = inline_state(editor.data, "hwp")
        self.assertEqual(text_after, text_before)
        self.assertEqual(len(geometry_after), 1)
        editor.page(1, operation="undo")
        self.assertEqual(editor.data, before)
