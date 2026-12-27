import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import olefile
from PIL import ImageChops

import store
from blank_documents import blank_bytes
from desktop.bridge import CanvasSession
from desktop.document_objects import HANGUL
from desktop.hangul_format import HEADER, HH, format_paragraph, property_signature
from desktop.paged_editor import PagedEditor, hangul_insert_order, rhwp
from desktop.exporting import convert_format
from editing import open_package, parse_part
from preview import PreviewError, rhwp_command
from workflow import review_revision
from mcp_server import register_document, render_document_page
from test_document_objects import DocumentObjectChecks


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
