from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from desktop import legacy_word_pictures as pictures
from desktop.bridge import CanvasSession, register, save_file
from desktop.document_objects import insert_word_object
from desktop.shape_editor import edit_legacy_shape_color, verify_word_shapes, word_shape_colors
from editing import editable_office_blocks
from extract import matches_format
from test_legacy_word_tables import binary_fixture, sample
import store
from qa.engine_contracts.document_repository import document_repository


class LegacyObjectModelTests(unittest.TestCase):
    def test_embed_replace_resize_position_and_delete_one_picture(self):
        data = sample()
        target = next(block["id"] for block in editable_office_blocks("docx", data)
                      if block["text"] == "Before table")
        with tempfile.TemporaryDirectory() as folder:
            a, b = (Path(folder) / name for name in ("a.png", "b.jpg"))
            Image.new("RGBA", (90, 60), (100, 0, 0, 90)).save(a)
            Image.new("RGB", (90, 60), (0, 100, 0)).save(b)
            for _ in range(2):
                data = pictures.apply(data, {"change": "insert", "file": str(a)}, target)
            before = pictures.signature(data)
            self.assertEqual(before[0], before[1])
            address = [1, 0, 1]
            for change, fields in (("replace", {"file": str(b)}),
                                   ("size", {"width": 30}),
                                   ("crop", {"crop": [10, 12, 10, 12]}),
                                   ("position", {"mode": "square", "xy": [25, 40]})):
                data = pictures.apply(data, {"change": change, "address": address, **fields}, None)
            after = pictures.signature(data)
            self.assertEqual(after[0], before[0])
            self.assertNotEqual(after[1][1], before[1][1])
            self.assertEqual(after[1][-1], (1080000, 720000))
            self.assertEqual(after[1][4][-1], (10000, 12000, 10000, 12000))
            self.assertEqual(after[1][3][0][0], ("page", 900000, None))
            unlinked = pictures.apply(data, {"change": "delete", "address": address}, None)
            self.assertEqual(pictures.signature(unlinked), before[:1])
            with self.assertRaisesRegex(ValueError, pictures.ROUND_TRIP):
                pictures.verify(data, unlinked)

    def test_shape_paint_targets_the_selected_identical_shape(self):
        data = sample()
        target = editable_office_blocks("docx", data)[0]["id"]
        for _ in range(2):
            data = insert_word_object(data, "shape", "triangle", [target], True, legacy=True)
        after = edit_legacy_shape_color(data, [0, 1], {"fill": "D6EDDB", "outline": "1B633D"})
        self.assertEqual(word_shape_colors(after)[0], word_shape_colors(data)[0])
        self.assertEqual(word_shape_colors(after)[1][-1], ["D6EDDB", "1B633D"])
        with self.assertRaises(ValueError):
            verify_word_shapes(after, data)


class LegacyObjectBridgeChecks:
    """Run by qa/engine_contracts/office_regressions on real LibreOffice, outside the product guard."""

    def test_picture_and_shape_edits_survive_native_doc_save_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            png, jpeg = directory / "source.png", directory / "replacement.jpg"
            Image.new("RGBA", (90, 60), (100, 0, 0, 90)).save(png)
            Image.new("RGB", (90, 60), (0, 100, 0)).save(jpeg)
            data = sample()
            target = editable_office_blocks("docx", data)[0]["id"]
            for _ in range(2):
                data = insert_word_object(data, "shape", "triangle", [target], True, legacy=True)
            original = directory / "original.doc"
            initial, _ = binary_fixture(data)
            original.write_bytes(initial)
            session = CanvasSession()
            self.addCleanup(session.close)
            with patch.object(store, "DATABASE", directory / "synthetic.sqlite3"), document_repository():
                doc = register(str(original), "Synthetic DOC pictures and shapes")
                with store.database(readonly=True) as db:
                    base = store.find_document(db, doc)["current_id"]
                page = session.open(doc, "main", base, 1)
                opened_original = session.active().data
                paragraph = next(block for block in page["objects"] if block["text"] == "Before table")

                def edit(operation, target=None, **value):
                    nonlocal page
                    page = session.page(number=1, operation=operation, target=target,
                                        value={"digest": page["edit_digest"], **value})

                for _ in range(3):
                    edit("doc_picture", target={"id": paragraph["id"]}, change="insert", file=str(png))
                untouched, _, _ = pictures.signature(session.active().data)
                verify_word_shapes(opened_original, session.active().data)
                before_shapes = word_shape_colors(session.active().data)
                picture_addresses = [shape["address"] for shape in page["shapes"] if shape["kind"] == "picture"]
                edit("doc_picture", address=picture_addresses[2], change="delete")
                selected = picture_addresses[1]
                edit("doc_picture", address=selected, change="replace", file=str(jpeg))
                edit("doc_picture", address=selected, change="size", width=30)
                edit("doc_picture", address=selected, change="crop", crop=[10, 12, 10, 12])
                edit("doc_picture", address=selected, change="position", mode="square", xy=[25, 40])
                selected_shape = [shape["address"] for shape in page["shapes"] if shape["kind"] == "triangle"][1]
                edit("doc_shape_color", address=selected_shape, colors={"fill": "D6EDDB", "outline": "1B633D"})
                session.page(number=1, operation="undo")
                self.assertEqual(word_shape_colors(session.active().data), before_shapes)
                session.page(number=1, operation="redo")
                intended = session.active().data
                self.assertEqual(pictures.signature(intended)[0], untouched)
                self.assertEqual(word_shape_colors(intended)[0], before_shapes[0])

                revision = session.save("Test picture and RGB editing", 1)["id"]
                output = directory / "edited.doc"
                save_file(doc, revision, str(output), "doc")
                self.assertEqual(original.read_bytes(), initial)
                saved = output.read_bytes()
                self.assertTrue(matches_format("doc", saved))
                reopened_doc = register(str(output), "Reopen edited synthetic DOC")
                with store.database(readonly=True) as db:
                    reopened_base = store.find_document(db, reopened_doc)["current_id"]
                    self.assertEqual(store.find_version(db, doc, base, "content")["content"], initial)
                page = session.open(reopened_doc, "main", reopened_base, 1)
                self.assertEqual([shape["kind"] for shape in page["shapes"]].count("picture"), 2)
                self.assertEqual(len(page["tables"]), 1)
                reopened = session.active().data
                pictures.verify(intended, reopened)
                verify_word_shapes(intended, reopened)
                self.assertEqual(word_shape_colors(reopened)[0][-1], word_shape_colors(opened_original)[0][-1])
                self.assertEqual(word_shape_colors(reopened)[1][-1], ["D6EDDB", "1B633D"])
