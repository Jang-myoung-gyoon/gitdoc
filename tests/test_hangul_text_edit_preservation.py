"""Check Hangul range editing and save/reopen with a synthetic layout."""

from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.hangul_format import formatting_catalog
from desktop.paged_editor import PagedEditor, hwp_id, hwp_paragraphs
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.hwpx_ranges import characters, hwpx_sample
import store


class HangulRangePreservationTests(unittest.TestCase):
    def test_size_on_later_part_of_same_line(self):
        self.check_range("size", "   ")

    def test_size_on_other_line(self):
        self.check_range("size", "\n")

    def test_color_on_later_part_of_same_line(self):
        self.check_range("color", "   ")

    def test_color_on_other_line(self):
        self.check_range("color", "\n")

    def check_range(self, operation, separator):
        original = hwpx_sample(separator)
        before = characters(original)
        expected = before.copy()
        value = f"기준 A12{separator}대상 B34 / C56"
        self.assertEqual("".join(char for char, *_ in before), value)
        start = value.index("B34")
        end = start + len("B34")
        identity = hwp_id(0, 0)
        target = {"id": identity}

        rendered = []

        def capture(editor, data, number, **_):
            self.assertEqual(number, 1)
            rendered.append(characters(data))
            address = (0, 0)
            formatting, _, _ = formatting_catalog(data)
            editor.texts = dict(hwp_paragraphs(data))
            editor.page_objects = [dict(target, text=editor.texts[address],
                                        hangul_format=address in formatting)]
            return {"page": number}

        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.dict(os.environ, DOCVERS_REQUIRE_NATIVE_HANGUL="0"), patch.object(
            PagedEditor, "render", autospec=True, side_effect=capture
        ), closing(CanvasSession()) as canvas, document_repository():
            store.set_desktop_review(False)
            path = Path(directory) / "mixed-runs.hwpx"
            path.write_bytes(original)
            doc = register(str(path), "Synthetic Hangul range")
            base = detail(doc, "main")["branch"]["head_id"]
            canvas.open(doc, "main", base, 1)
            if operation == "size":
                draft = {"target": target, "text": value, "sizes": [[start, end, 27]]}
                canvas.page(number=1, text_edit=draft)
            else:
                response = canvas.page(number=1, operation="color", target=target, value="C53140",
                                       selection=[start, end])
                self.assertEqual(response["hangul_selection"], [start, end])
            canvas.page(number=1, operation="undo")
            canvas.page(number=1, operation="redo")
            saved = canvas.save("Synthetic Hangul range preservation", 1)
            exported = Path(directory) / "reopened.hwpx"
            save_file(doc, saved["id"], str(exported), "hwpx", overwrite=False)
            reopened = register(str(exported), "Reopened synthetic Hangul file")
            head = detail(reopened, "main")["branch"]["head_id"]
            canvas.open(reopened, "main", head, 1)
            self.assertEqual(canvas.extension, "hwpx")
            self.assertEqual(path.read_bytes(), original)

        for index in range(start, end):
            char, size, color, fonts, bold = expected[index]
            expected[index] = (char, "2700" if operation == "size" else size,
                               "#C53140" if operation == "color" else color, fonts, bold)
        self.assertEqual(rendered, [before, expected, before, expected, expected])
