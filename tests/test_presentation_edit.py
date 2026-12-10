import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageChops
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches

import preview
import store
from qa.engine_contracts.document_repository import document_repository
from desktop.bridge import OPERATIONS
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

    def test_cannot_delete_the_only_slide(self):
        original = self.deck.data
        with self.assertRaisesRegex(ValueError, "마지막 슬라이드"):
            self.deck.page(1, "delete_slide")
        self.assertEqual(self.deck.data, original)
        self.assertEqual(self.deck.position, 0)

    def test_duplicate_preserves_formatted_notes_and_retargets_the_backlink(self):
        original = self.read()
        slide = original.slides[0]
        notes = slide.notes_slide
        run = notes.notes_text_frame.paragraphs[0].add_run()
        run.text = "Notes with a link"
        run.font.italic = True
        run.hyperlink.address = "https://example.org/"
        deck = Deck(save(original))
        self.addCleanup(deck.close)
        with patch.object(deck, "render", return_value={"page": 2, "count": 2}):
            deck.page(1, "duplicate_slide")
        first, copy = Presentation(io.BytesIO(deck.data)).slides
        self.assertIs(copy.notes_slide.part.part_related_by(RT.SLIDE), copy.part)
        self.assertIs(first.notes_slide.part.part_related_by(RT.SLIDE), first.part)
        copy_run = copy.notes_slide.notes_text_frame.paragraphs[0].runs[0]
        self.assertEqual(copy_run.text, run.text)
        self.assertTrue(copy_run.font.italic)
        self.assertEqual(copy_run.hyperlink.address, run.hyperlink.address)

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


class SlideLifecycleTests(unittest.TestCase):
    def test_pptx_slide_lifecycle_saves_and_reopens_through_bridge(self):
        try:
            preview.executable("soffice", "DOCVERS_SOFFICE", preview.BUNDLED_BIN / "soffice")
        except preview.PreviewError as error:
            self.skipTest(str(error))
        if sys.platform == "darwin":
            probe = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", preview.MACOS_CONVERTER_SANDBOX, "/usr/bin/true"],
                capture_output=True, timeout=10,
            )
            if probe.returncode:
                self.skipTest("macOS disallows the converter's nested sandbox")
        with tempfile.TemporaryDirectory(prefix="gitdoc-slides-qa-") as directory:
            folder = Path(directory)
            with (
                patch.object(store, "DATABASE", folder / "synthetic.sqlite3"),
                patch.object(preview, "CACHE", folder / "previews"),
            ):
                try:
                    self.verify_lifecycle(folder)
                finally:
                    OPERATIONS["deck_close"]()

    def verify_lifecycle(self, folder):
        original = Presentation()
        layout = original.slide_layouts[6]
        source, neighbor = [original.slides.add_slide(layout) for _ in range(2)]
        for slide, name in [(source, "Source slide"), (neighbor, "Neighbor slide")]:
            shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
            run = shape.text_frame.paragraphs[0].add_run()
            run.text = name
            run.font.name = "Liberation Serif"
        picture = folder / "picture.png"
        Image.new("RGB", (48, 32), "red").save(picture)
        source.shapes.add_picture(str(picture), Inches(1), Inches(2))
        transition = OxmlElement("p:transition")
        transition.set("advTm", "4000")
        transition.append(OxmlElement("p:fade"))
        source._element.append(transition)
        notes = source.notes_slide.notes_text_frame.paragraphs[0]
        link = notes.add_run()
        link.text = "Styled notes"
        link.font.bold = True
        link.hyperlink.address = "https://example.org/notes"
        notes.add_run().text = " and another run"

        data = save(original)
        input_path = folder / "source.pptx"
        input_path.write_bytes(data)
        self.enterContext(document_repository())
        store.set_desktop_review(False)
        doc = OPERATIONS["register"](file=str(input_path), title="Synthetic slides")
        base = OPERATIONS["detail"](doc=doc)["branch"]["head_id"]
        page = OPERATIONS["deck_open"](doc=doc, branch="main", base=base, number=1)

        def step(operation, count, **kwargs):
            nonlocal page
            page = OPERATIONS["deck_page"](number=page["page"], operation=operation, **kwargs)
            self.assertEqual(page["count"], count)
            return page

        self.assertEqual(step("new_slide", 3)["page"], 2)
        self.assertFalse(step("undo", 2)["dirty"])
        self.assertTrue(step("redo", 3)["dirty"])
        self.assertEqual(step("delete_slide", 2)["page"], 2)
        self.assertTrue(step("undo", 3)["objects"][0]["blank_caret"])
        self.assertEqual(step("redo", 2)["objects"][0]["text"], "Neighbor slide")
        page = OPERATIONS["deck_page"](number=1, operation="duplicate_slide")
        self.assertEqual((page["page"], page["count"]), (2, 3))
        self.assertTrue(step("undo", 2)["redo"])
        step("redo", 3)
        page = OPERATIONS["deck_page"](number=2, operation="page")
        textbox = next(item for item in page["objects"] if item.get("text") == "Source slide")
        with Image.open(page["image"]) as rendered:
            before = rendered.convert("RGB")
        step("page", 3, text_edit={"target": {"id": textbox["id"]}, "text": "Edited copy"})
        self.assertEqual(step("undo", 3)["objects"][0]["text"], "Source slide")
        self.assertEqual(step("redo", 3)["objects"][0]["text"], "Edited copy")
        self.assertEqual(step("delete_slide", 2)["objects"][0]["text"], "Neighbor slide")
        self.assertEqual(step("undo", 3)["objects"][0]["text"], "Edited copy")
        self.assertEqual(step("redo", 2)["objects"][0]["text"], "Neighbor slide")
        self.assertEqual(step("undo", 3)["objects"][0]["text"], "Edited copy")
        version = OPERATIONS["deck_save"](reason="Synthetic slide lifecycle", number=2)
        output = folder / "saved.pptx"
        OPERATIONS["save"](doc=doc, version=version["id"], path=str(output), format="pptx")
        reopened = OPERATIONS["deck_open"](doc=doc, branch="main", base=version["id"], number=2)
        self.assertEqual((reopened["count"], reopened["objects"][0]["text"]), (3, "Edited copy"))
        with Image.open(reopened["image"]) as rendered:
            self.assertIsNotNone(ImageChops.difference(before, rendered.convert("RGB")).getbbox())
        OPERATIONS["deck_close"]()

        restored_base = folder / "base.pptx"
        OPERATIONS["save"](doc=doc, version=base, path=str(restored_base), format="pptx")
        self.assertEqual(restored_base.read_bytes(), data)
        saved = Presentation(str(output))
        first, copy, last = saved.slides
        self.assertEqual((first.slide_id, last.slide_id), (source.slide_id, neighbor.slide_id))
        self.assertEqual(len({slide.slide_id for slide in saved.slides}), 3)
        self.assertEqual([slide.shapes[0].text for slide in saved.slides], [
            "Source slide", "Edited copy", "Neighbor slide",
        ])
        for slide in (first, copy):
            self.assertEqual(slide.shapes[0].text_frame.paragraphs[0].runs[0].font.name, "Liberation Serif")
            self.assertEqual(slide.shapes[1].image.blob, picture.read_bytes())
            self.assertEqual(slide._element.xpath("./p:transition[p:fade]")[0].get("advTm"), "4000")
            note_runs = slide.notes_slide.notes_text_frame.paragraphs[0].runs
            self.assertEqual([run.text for run in note_runs], ["Styled notes", " and another run"])
            self.assertTrue(note_runs[0].font.bold)
            self.assertEqual(note_runs[0].hyperlink.address, "https://example.org/notes")
            self.assertIs(slide.notes_slide.part.part_related_by(RT.SLIDE), slide.part)
        self.assertIs(first.slide_layout, copy.slide_layout)
        self.assertIs(first.notes_slide.part.notes_master, copy.notes_slide.part.notes_master)
        self.assertIsNot(first.notes_slide.part, copy.notes_slide.part)
        self.assertEqual(last.part.blob, neighbor.part.blob)
        with ZipFile(io.BytesIO(data)) as base_zip, ZipFile(output) as result_zip:
            for name in base_zip.namelist():
                if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/media/")):
                    self.assertEqual(result_zip.read(name), base_zip.read(name), name)
