"""Regression fixtures and editor-session checks for continuous Hangul paging."""

import io
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import olefile

from blank_documents import blank_hangul
from desktop import paged_editor
from desktop.bridge import CanvasSession, detail, register
from desktop.exporting import convert_format
from desktop.hangul_format import HANGUL
from desktop.hangul_native import native_worker
from desktop.paged_editor import rhwp
from editing import open_package, parse_part, rewrite_package
from preview import PreviewError, rhwp_command
from qa.engine_contracts.hwpx_ranges import SECTION, rendered_sample
import store
from qa.engine_contracts.document_repository import document_repository


def continuous_hangul_sample(folder, count=4):
    source = folder / "scroll-template.hwpx"
    source.write_bytes(rendered_sample(blank_hangul("hwpx"), "본문"))
    rhwp(["edit", "insert-table", source.name, "--para", "1", "--rows", "2", "--cols", "2",
          "-o", "scroll-table.hwpx"], folder)
    with open_package((folder / "scroll-table.hwpx").read_bytes()) as package:
        section = parse_part(package, SECTION)
        first, table, paragraph, *_ = section.findall(HANGUL + "p")
        for child in list(section)[1:]:
            section.remove(child)
        first.findall(f".//{HANGUL}t")[-1].text = "원본 첫 문단"
        for page in range(2, count + 1):
            body = deepcopy(paragraph)
            body.set("id", str(page * 2))
            body.set("pageBreak", "1")
            body.find(f".//{HANGUL}t").text = f"본문 {page} 가나다"
            section.append(body)
            if page in (2, 3):
                grid = deepcopy(table)
                grid.set("id", str(page * 2 + 1))
                for index, cell in enumerate(grid.findall(f".//{HANGUL}tc")):
                    cell.find(f".//{HANGUL}cellSz").set("height", "1800")
                    cell.find(f".//{HANGUL}t").text = f"셀{page}{index}"
                section.append(grid)
        hwpx = rewrite_package(package, {SECTION: section})
    paths = {}
    for extension in ("hwp", "hwpx"):
        path = folder / f"continuous-{count}.{extension}"
        path.write_bytes(hwpx if extension == "hwpx" else convert_format("hwpx", "hwp", hwpx))
        paths[extension] = path
    return paths


class HangulContinuousPagesTests(unittest.TestCase):
    def test_resident_body_then_hwp_cell_requires_an_exact_regenerated_preview(self):
        try:
            rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        if not native_worker():
            self.skipTest("requires the resident Hangul worker")

        def corrupt_preview(args, folder):
            result = rhwp(args, folder)
            if args[:2] == ["edit", "insert-text-in-cell"]:
                with olefile.OleFileIO(args[-1], write_mode=True) as output:
                    preview = output.openstream("PrvText").read()
                    output.write_stream("PrvText", b"X\x00" + preview[2:])
            return result

        with TemporaryDirectory() as directory, closing(CanvasSession()) as canvas:
            folder = Path(directory)
            path = continuous_hangul_sample(folder)["hwp"]
            original = path.read_bytes()
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                store.set_desktop_review(False)
                doc = register(str(path), "Synthetic HWP with regenerated preview")
                base = detail(doc, "main")["branch"]["head_id"]
                opened = canvas.open(doc, "main", base, 2)
                body = next(item for item in opened["objects"] if item["text"] == "본문 2 가나다")
                edited = canvas.page(number=2, text_edit={
                    "target": {"id": body["id"]}, "text": "새본문 2 가나다",
                })
                self.assertEqual(edited["text_backend"], "native-rhwp")
                checkpoint = canvas.working.final_data()
                history = (canvas.working.position, len(canvas.working.states))
                with olefile.OleFileIO(io.BytesIO(checkpoint)) as source:
                    self.assertEqual(source.openstream("PrvText").read().decode("utf-16le"), "\r\n")
                edit = {"address": edited["tables"][0]["address"], "coordinate": [0, 0],
                        "digest": edited["edit_digest"], "text": "Q셀20", "changes": [[0, 0, "Q"]]}
                with patch.object(paged_editor, "rhwp", corrupt_preview):
                    with self.assertRaisesRegex(ValueError, paged_editor.UNSAFE_CELL):
                        canvas.page(number=2, operation="edit_inline_cell", value=edit)
                self.assertEqual((canvas.working.position, len(canvas.working.states)), history)
                self.assertEqual(canvas.working.final_data(), checkpoint)

                def cells(page):
                    return [cell["inline"]["text"] for cell in page["tables"][0]["cells"]]

                expected = ["Q셀20", "셀21", "셀22", "셀23"]
                refreshed = canvas.page(number=2)
                self.assertEqual(cells(refreshed), ["셀20", *expected[1:]])
                edit.update(digest=refreshed["edit_digest"], address=refreshed["tables"][0]["address"])
                self.assertEqual(cells(canvas.page(number=2, operation="edit_inline_cell", value=edit)), expected)
                self.assertEqual(cells(canvas.page(number=2, operation="undo")), ["셀20", *expected[1:]])
                self.assertEqual(cells(canvas.page(number=2, operation="redo")), expected)
                saved = canvas.save("Edit cell after resident body input", 2)
                with store.database(readonly=True) as db:
                    revision = store.find_version(db, doc, saved["id"], "extension, content")
                    self.assertEqual(revision["extension"], "hwp")
                    with olefile.OleFileIO(io.BytesIO(revision["content"])) as output:
                        self.assertEqual(output.openstream("PrvText").read().decode("utf-16le"),
                                         "원본 첫 문단\r\n새본문 2 가나다\r\n본문 3 가나다\r\n본문 4 가나다\r\n")
                    self.assertEqual(store.find_version(db, doc, base, "content")["content"], original)
                reopened = canvas.open(doc, "main", saved["id"], 2)
                self.assertEqual(cells(reopened), expected)
                self.assertIn("새본문 2 가나다", [item["text"] for item in reopened["objects"]])
                self.assertEqual(cells(canvas.page(number=3)), ["셀30", "셀31", "셀32", "셀33"])
                self.assertEqual(path.read_bytes(), original)

    def test_passive_frames_keep_the_active_revision_page_and_cell_coordinates(self):
        try:
            rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                for extension, path in continuous_hangul_sample(folder).items():
                    with self.subTest(format=extension), closing(CanvasSession()) as canvas:
                        doc = register(str(path), f"Synthetic continuous {extension}")
                        base = detail(doc, "main")["branch"]["head_id"]
                        active = canvas.open(doc, "main", base, 1, generation=2)
                        work = canvas.working
                        digest = active["edit_digest"]
                        self.assertEqual(active["count"], 4)
                        before = (work.current_page, work.move_layout, work.page_objects,
                                  work.tables, work.data, work.position, canvas.frame)
                        active_pixels = active.get("image") or active["native_frame"]["path"]
                        pixels = Path(active_pixels).read_bytes()
                        with self.assertRaises(ValueError):
                            canvas.hangul_page_preview(1, 3, digest)
                        with self.assertRaises(ValueError):
                            canvas.hangul_page_preview(2, 3, "stale")
                        with self.assertRaises(ValueError):
                            canvas.hangul_page_preview(2, 5, digest)
                        for number in (3, 2, 4, 3):
                            preview = canvas.hangul_page_preview(2, number, digest)
                            self.assertEqual((preview["page"], preview["edit_digest"]), (number, digest))
                            self.assertIn(f"본문 {number} 가나다", [obj["text"] for obj in preview["objects"]])
                            if number in (2, 3):
                                self.assertIn(f"셀{number}0", [
                                    cell["inline"]["text"] for table in preview["tables"]
                                    for cell in table["cells"] if cell.get("inline")
                                ])
                            self.assertEqual(before, (work.current_page, work.move_layout, work.page_objects,
                                                      work.tables, work.data, work.position, canvas.frame))
                            self.assertEqual(Path(active_pixels).read_bytes(), pixels)
                        page = canvas.page(number=3, generation=2, sequence=1)
                        self.assertEqual((page["objects"], page["tables"]), (preview["objects"], preview["tables"]))
                        self.assertEqual(canvas.edit_sequence, 1)
                        self.assertEqual(work.current_page, 3)

    def test_page_geometry_grows_and_undo_restores_it(self):
        try:
            rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                for extension, path in continuous_hangul_sample(folder).items():
                    with self.subTest(format=extension), closing(CanvasSession()) as canvas:
                        doc = register(str(path), f"Synthetic reflow {extension}")
                        base = detail(doc, "main")["branch"]["head_id"]
                        opened = canvas.open(doc, "main", base, 4, generation=2)
                        original = next(item for item in opened["objects"] if item["text"] == "본문 4 가나다")
                        grown = canvas.page(
                            number=4, generation=2, sequence=1,
                            text_edit={"target": {"id": original["id"]},
                                       "text": original["text"] + "\n가나다라마바사" * 55},
                        )
                        self.assertGreater(grown["count"], opened["count"])
                        if grown["hangul_page_sizes"] is not None:
                            self.assertEqual(len(grown["hangul_page_sizes"]), grown["count"])
                        digest = grown["edit_digest"]
                        tail = canvas.hangul_page_preview(2, grown["count"], digest)
                        self.assertEqual(tail["page"], grown["count"])
                        undone = canvas.page(number=grown["page"], operation="undo", generation=2, sequence=2)
                        self.assertEqual(undone["count"], 4)
                        self.assertEqual(undone["edit_digest"], opened["edit_digest"])
                        self.assertEqual(undone["hangul_page_sizes"], opened["hangul_page_sizes"])
                        with self.assertRaises(ValueError):
                            canvas.hangul_page_preview(2, 4, digest)
                        first = canvas.hangul_page_preview(2, 1, undone["edit_digest"])
                        self.assertIn("원본 첫 문단", [item["text"] for item in first["objects"]])
