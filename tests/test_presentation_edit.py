import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from desktop.presentation import Deck, save


class PresentationEditorTests(unittest.TestCase):
    def setUp(self):
        original = Presentation()
        slide = original.slides.add_slide(original.slide_layouts[6])
        shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
        paragraph = shape.text_frame.paragraphs[0]
        paragraph.add_run().text = "First "
        second = paragraph.add_run()
        second.text = "second"
        second.font.italic = True
        self.target = {"id": shape.shape_id}
        self.deck = Deck(save(original))
        self.addCleanup(self.deck.close)
        render = patch.object(self.deck, "render", side_effect=lambda deck, index, data=None: {
            "page": min(index + 1, len(deck.slides)), "count": len(deck.slides)})
        render.start()
        self.addCleanup(render.stop)

    def read(self):
        return Presentation(io.BytesIO(self.deck.data))

    def test_typing_and_selection_format_keep_other_runs(self):
        self.deck.page(1, "bold", target=self.target, selection=[0, 2],
                       text_edit={"target": self.target, "text": "First 셋째"})
        runs = self.read().slides[0].shapes[0].text_frame.paragraphs[0].runs
        self.assertEqual([(r.text, r.font.bold, r.font.italic) for r in runs],
                         [("Fi", True, None), ("rst ", None, None), ("셋째", None, True)])
        self.deck.page(1, "undo")
        self.assertEqual(self.read().slides[0].shapes[0].text, "First second")
        self.deck.page(1, "redo")
        self.assertEqual(self.read().slides[0].shapes[0].text, "First 셋째")

    def test_alignment_updates_one_text_box_without_invoking_slide_render(self):
        with patch.object(self.deck, "render", side_effect=AssertionError("whole slide render")):
            result = self.deck.page(1, "align", target=self.target, value="right", patch_text=True)
        self.assertEqual(result["patch"]["id"], self.target["id"])
        self.assertEqual(result["patch"]["align"], ["right"])
        self.assertNotIn("image", result)
        self.assertEqual(self.read().slides[0].shapes[0].text_frame.paragraphs[0].alignment.name, "RIGHT")

    def test_committed_typing_groups_survive_an_alignment_change(self):
        self.deck.page(1, "align", target=self.target, value="right", patch_text=True,
                       text_edit={"target": self.target, "text": "First second third",
                                  "undo": ["First second "]})
        para = self.read().slides[0].shapes[0].text_frame.paragraphs[0]
        self.assertEqual(para.alignment.name, "RIGHT")
        for value in ("First second third", "First second ", "First second"):
            self.deck.page(1, "undo")
            para = self.read().slides[0].shapes[0].text_frame.paragraphs[0]
            self.assertEqual(para.text, value)
            self.assertIsNone(para.alignment)
        for value in ("First second ", "First second third", "First second third"):
            self.deck.page(1, "redo")
            para = self.read().slides[0].shapes[0].text_frame.paragraphs[0]
            self.assertEqual(para.text, value)
        self.assertEqual(para.alignment.name, "RIGHT")

    def test_find_next_wraps_across_slides_and_replacement_is_undoable(self):
        self.deck.page(1, "duplicate_slide")
        first = self.deck.page(1, "find", value={"find": "second"})
        self.assertEqual((first["page"], first["text_selection"]), (1, [6, 12]))
        second = self.deck.page(1, "find", value={"find": "second", "after": first["find_hit"]})
        self.assertEqual((second["page"], second["selected"]), (2, self.target))
        wrapped = self.deck.page(2, "find", value={"find": "second", "after": second["find_hit"]})
        self.assertEqual(wrapped["page"], 1)
        previous = self.deck.page(1, "find", value={
            "find": "second", "after": wrapped["find_hit"], "previous": True,
        })
        self.assertEqual((previous["page"], previous["selected"]), (2, self.target))
        result = self.deck.page(1, "replace_all", value={"find": "second", "replacement": "셋째"},
                                text_edit={"target": self.target, "text": "Draft second", "undo": []})
        self.assertTrue(result["replace_applied"])
        self.assertEqual([slide.shapes[0].text for slide in self.read().slides], ["Draft 셋째", "First 셋째"])
        self.deck.page(1, "undo")
        self.assertEqual([slide.shapes[0].text for slide in self.read().slides], ["Draft second", "First second"])

    def test_enter_preserves_existing_font_runs_and_new_paragraph_inheritance(self):
        slide = self.read()
        first, second = slide.slides[0].shapes[0].text_frame.paragraphs[0].runs
        first.font.name = "Georgia"
        second.font.name = "Courier New"
        deck = Deck(save(slide))
        self.addCleanup(deck.close)
        with patch.object(deck, "render", return_value={"page": 1, "count": 1}):
            deck.page(1, text_edit={"target": self.target, "text": "Fi\nrst second\n"})
            deck.page(1, text_edit={"target": self.target, "text": "Fi\nrst second\nnew"})
        paragraphs = Presentation(io.BytesIO(deck.data)).slides[0].shapes[0].text_frame.paragraphs
        self.assertEqual(
            [[(run.text, run.font.name, run.font.italic) for run in p.runs] for p in paragraphs],
            [[("Fi", "Georgia", None)],
             [("rst ", "Georgia", None), ("second", "Courier New", True)],
             [("new", "Courier New", True)]],
        )

    def test_duplicate_retains_shapes_and_relationships_and_navigation_commits_other_slide(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.png"
            Image.new("RGB", (40, 20), "red").save(path)
            self.deck.page(1, "image", value=str(path))
        clone = self.deck.page(1, "duplicate_slide")
        self.assertEqual((clone["page"], clone["count"]), (2, 2))
        self.deck.page(1, "page", text_page=2,
                       text_edit={"target": self.target, "text": "다른 슬라이드"})
        original, copied = self.read().slides
        self.assertEqual(original.shapes[0].text, "First second")
        self.assertEqual(copied.shapes[0].text, "다른 슬라이드")
        self.assertEqual(original.shapes[1].image.blob, copied.shapes[1].image.blob)

    def test_slide_reorder_preserves_slide_ids_notes_and_undo(self):
        self.deck.page(1, "duplicate_slide")
        original, duplicate = self.read().slides
        with self.assertRaisesRegex(ValueError, "더 이동"):
            self.deck.page(1, "slide_earlier")
        presentation = self.read()
        presentation.slides[0].notes_slide.notes_text_frame.text = "발표자 노트"
        deck = Deck(save(presentation))
        self.addCleanup(deck.close)
        with patch.object(deck, "render", side_effect=lambda document, index, data=None: {
            "page": index + 1, "count": len(document.slides),
        }):
            result = deck.page(1, "slide_later")
            self.assertEqual(result["page"], 2)
            moved = Presentation(io.BytesIO(deck.data))
            self.assertEqual([slide.slide_id for slide in moved.slides], [duplicate.slide_id, original.slide_id])
            self.assertEqual(moved.slides[1].notes_slide.notes_text_frame.text, "발표자 노트")
            deck.page(2, "undo")
            restored = Presentation(io.BytesIO(deck.data))
            self.assertEqual(restored.slides[0].slide_id, original.slide_id)
            deck.page(2, "redo")
            self.assertEqual(Presentation(io.BytesIO(deck.data)).slides[1].slide_id, original.slide_id)
            deck.page(2, "slide_earlier")
            self.assertEqual(Presentation(io.BytesIO(deck.data)).slides[0].slide_id, original.slide_id)

    def test_move_object_to_front_and_back(self):
        middle = self.deck.page(1, "shape", value="triangle")["selected"]["id"]
        last = self.deck.page(1, "shape", value="rectangle")["selected"]["id"]
        self.deck.page(1, "front", target=self.target)
        self.assertEqual([shape.shape_id for shape in self.read().slides[0].shapes],
                         [middle, last, self.target["id"]])
        self.deck.page(1, "back", target=self.target)
        self.assertEqual([shape.shape_id for shape in self.read().slides[0].shapes],
                         [self.target["id"], middle, last])

    def test_group_ungroup_and_table_cell_edit(self):
        box = self.deck.page(1, "shape", value="triangle")["selected"]
        group = self.deck.page(1, "group", ids=[self.target["id"], box["id"]])["selected"]
        self.assertEqual(len(self.read().slides[0].shapes[0].shapes), 2)
        self.deck.page(1, "ungroup", target=group)
        self.assertEqual(len(self.read().slides[0].shapes), 2)
        table = self.deck.page(1, "table", value=[2, 3])["selected"]
        self.deck.page(1, text_edit={"target": dict(table, cell=[1, 2]), "text": "셀 수정"})
        self.assertEqual(self.read().slides[0].shapes[-1].table.cell(1, 2).text, "셀 수정")
