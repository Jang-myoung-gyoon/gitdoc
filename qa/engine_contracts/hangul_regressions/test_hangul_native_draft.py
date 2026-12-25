"""Exercise draft and confirmed frames on the same resident HWP/HWPX worker."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

from desktop import paged_editor
from desktop.bridge import CanvasSession, content, detail, register, save_file
from desktop.hangul_format import HANGUL, format_paragraph, property_signature, set_text_with_breaks
from desktop.hangul_native import native_worker
from editing import open_package, parse_part, rewrite_package
from qa.engine_contracts.hangul_regressions.test_hangul_rendered_text import character_properties, native_pixels
from qa.engine_contracts.hwpx_ranges import SECTION, rendered_sample
import store
from qa.engine_contracts.document_repository import document_repository


def synthetic_converter(folder, rhwp):
    def run(*args):
        subprocess.run([rhwp, *map(str, args)], cwd=folder, check=True, capture_output=True,
                       env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"), timeout=30)

    return run


def synthetic_blank(folder, run):
    spec = folder / "blank.json"
    spec.write_text('{"version":"1","blocks":[]}')
    blank = folder / "blank.hwpx"
    run("scaffold", spec, "--format", "hwpx", "-o", blank)
    return blank.read_bytes()


def make_fixtures(folder, rhwp, original="가A12  mixed 한글 Z89", style_start=6):
    run = synthetic_converter(folder, rhwp)
    data = rendered_sample(synthetic_blank(folder, run), original, page_height=48000)
    for paragraph, value, start in ((1, original, style_start), (2, "후속 S90", 1)):
        for operation, setting in (
            ("bold", True), ("italic", True), ("underline", True), ("strike", True),
            ("font", "Arial"), ("size", 16), ("color", "B12C68"),
        ):
            data = format_paragraph(data, 0, paragraph, operation, setting,
                                    selection=[start, len(value)], original=value)
    edited = folder / "mixed.hwpx"
    edited.write_bytes(data)
    hwp = folder / "draft.hwp"
    run("convert", edited, hwp)
    hwpx = folder / "draft.hwpx"
    run("export-hwpx", hwp, hwpx)
    return (hwp, hwpx), original, run


@unittest.skipUnless(native_worker() and os.environ.get("DOCVERS_RHWP"),
                     "requires the macOS native Hangul worker and rhwp v0.9.0")
class NativeDraftFrames(unittest.TestCase):
    def test_page_break_keeps_inline_shape_handle_in_both_formats(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            run = synthetic_converter(folder, os.environ["DOCVERS_RHWP"])
            source = folder / "seed.hwpx"
            source.write_bytes(rendered_sample(synthetic_blank(folder, run), "도형 앞뒤", page_height=48000))
            with_shape = folder / "shape.hwpx"
            run("edit", "insert-shape", source, "--para", "1", "--offset", "2", "--width", "3000",
                "--height", "1800", "--treat-as-char", "-o", with_shape)
            hwpx, hwp = folder / "page-break.hwpx", folder / "page-break.hwp"
            with open_package(with_shape.read_bytes()) as archive:
                section = parse_part(archive, SECTION)
                host = section.findall(HANGUL + "p")[1]
                host.set("pageBreak", "1")
                run_node = host.find(HANGUL + "run")
                run_node.insert(0, run_node.makeelement(HANGUL + "ctrl"))
                hwpx.write_bytes(rewrite_package(archive, {SECTION: section}))
            run("convert", hwpx, hwp)
            for path in (hwpx, hwp):
                with self.subTest(extension=path.suffix), closing(
                        paged_editor.PagedEditor(path.suffix[1:], path.read_bytes())) as editor:
                    first, second = editor.page(1), editor.page(2)
                    self.assertEqual(first["shapes"], [])
                    self.assertEqual(second["page"], 2)
                    self.assertEqual([shape["address"] for shape in second["shapes"]], [[0, 1, 0]])
                    handles = [move for move in second["object_moves"] if move["kind"] == "shape"]
                    self.assertEqual([move["address"] for move in handles], [[0, 1, 0]])
                    # The canvas selects only handles without a restriction reason.
                    self.assertNotIn("reason", handles[0])
                    self.assertTrue(handles[0]["resize"])
                    left, top, right, bottom = handles[0]["box"]
                    self.assertTrue(0 < left < right < 1 and 0 < top < bottom < 1)
                    # Committing a canvas resize drag uses the native frame,
                    # which has no PDF preview to compare the page text with.
                    original = editor.data
                    texts = [item["text"] for item in second["objects"]]
                    resized = editor.page(2, operation="move_page_object", value={
                        "digest": second["edit_digest"], "layout": second["move_layout"],
                        "kind": "shape", "address": [0, 1, 0], "size_delta": [.05, 0]})
                    self.assertIn("native_frame", resized)
                    self.assertEqual(resized["page"], 2)
                    self.assertEqual([item["text"] for item in resized["objects"]], texts)
                    old_width = second["shapes"][0]["size"][0]
                    new_width = resized["shapes"][0]["size"][0]
                    self.assertGreater(new_width, old_width)
                    self.assertNotEqual(editor.data, original)
                    with closing(paged_editor.PagedEditor(path.suffix[1:], editor.data)) as reopened:
                        self.assertEqual(reopened.page(2)["shapes"][0]["size"][0], new_width)

    def test_reflow_with_inline_table_host_uses_resident_fragments(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "seed.hwpx"
            run = synthetic_converter(folder, os.environ["DOCVERS_RHWP"])
            source.write_bytes(rendered_sample(synthetic_blank(folder, run), "기준편집", page_height=32000))

            table_path = folder / "table.hwpx"
            run("edit", "insert-table", source, "--para", "1", "--rows", "2", "--cols", "2", "-o", table_path)
            protected = "보호 시작\n" + "보호문단\n" * 5
            with open_package(table_path.read_bytes()) as archive:
                section = parse_part(archive, SECTION)
                _, host, empty, target, guard = section.findall(HANGUL + "p")
                table = host.find(".//" + HANGUL + "tbl")
                table.find(HANGUL + "pos").set("treatAsChar", "1")
                for cell in table.findall(".//" + HANGUL + "cellSz"):
                    cell.set("height", "1000")
                guard.find(HANGUL + "run").append(table)
                set_text_with_breaks(guard.find(".//" + HANGUL + "t"), protected)
                section.remove(host)
                section.remove(empty)
                for index in (10, 11):
                    appendix = deepcopy(target)
                    appendix.attrib.update({"id": str(index), "pageBreak": "1"})
                    appendix.find(".//" + HANGUL + "t").text = f"부록 {index}"
                    section.append(appendix)
                shape_host = deepcopy(target)
                shape_host.set("id", "12")
                shape_host.find(".//" + HANGUL + "t").text = "도형 보호"
                section.append(shape_host)
                source.write_bytes(rewrite_package(archive, {SECTION: section}))

            with_shape = folder / "form-shape.hwpx"
            run("edit", "insert-shape", source, "--para", "5", "--offset", "2", "--width", "3000",
                "--height", "1800", "--treat-as-char", "-o", with_shape)
            hwp, hwpx = folder / "form.hwp", folder / "form.hwpx"
            run("convert", with_shape, hwp)
            run("export-hwpx", hwp, hwpx)
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                for path in (hwp, hwpx):
                    with self.subTest(format=path.suffix), closing(CanvasSession()) as canvas:
                        doc = register(str(path), path.name)
                        base = detail(doc, "main")["branch"]["head_id"]
                        with patch.object(paged_editor, "rhwp", wraps=paged_editor.rhwp) as cli:
                            opened = canvas.open(doc, "main", base, 1, generation=1)
                            original_appendix = canvas.page(number=opened["count"])
                            self.assertTrue(any(shape["kind"] == "rectangle"
                                                for shape in original_appendix["shapes"]))
                            shape_boxes = {tuple(move["address"]): move["box"]
                                           for move in original_appendix["object_moves"] if move["kind"] == "shape"}
                            self.assertTrue(shape_boxes)
                            appendix_pixels = native_pixels(original_appendix)
                            canvas.page(number=1)
                            item = next(obj for obj in opened["objects"] if obj["text"] == "기준편집")
                            target = {"id": item["id"]}
                            self.assertGreaterEqual(opened["count"], 3)
                            edited = item["text"] + "추가나다 A1 " * 57
                            frame = canvas.page(number=1, generation=1, sequence=1, text_edit={
                                "target": target, "text": edited, "hangul_caret": len(edited),
                            })
                            self.assertEqual((frame["page"], frame["count"]), (2, opened["count"] + 1))
                            self.assertEqual(frame["text_backend"], "native-rhwp")
                            self.assertEqual(frame["native_frame"]["caret_page"], frame["page"])
                            self.assertEqual(frame["native_frame"]["revision"], frame["edit_digest"])
                            self.assertNotIn("geometry_fallback", frame["native_frame"])
                            self.assertTrue(frame["native_frame"]["caret"]["rects"])
                            tail = next(obj for obj in frame["objects"] if obj["id"] == target["id"])
                            first, last = tail["hangul_fragment"]
                            self.assertEqual(tail["text"], edited[first:last])
                            self.assertEqual(frame["hangul_selection"], [last - first] * 2)
                            self.assertTrue(tail["glyph_boxes"])
                            self.assertTrue(all(0 <= index < last - first for index, _ in tail["glyph_boxes"]))
                            guard = next(obj for obj in frame["objects"] if obj["text"] == protected)
                            self.assertEqual(guard["hangul_fragment"], (0, len(protected)))
                            self.assertFalse(guard.get("native_body"))
                            self.assertTrue(frame["tables"])
                            exact = native_pixels(frame)

                            with self.assertRaises(ValueError):
                                canvas.hangul_page_preview(1, 1, opened["edit_digest"])
                            with self.assertRaises(ValueError):
                                canvas.page(number=1, generation=1, sequence=1)
                            start = canvas.hangul_page_preview(1, 1, frame["edit_digest"])
                            prefix = next(obj for obj in start["objects"] if obj["id"] == target["id"])
                            self.assertEqual(prefix["hangul_fragment"], (0, first))
                            self.assertEqual(prefix["text"] + tail["text"], edited)
                            self.assertFalse({call.args[0][0] for call in cli.call_args_list}
                                             & {"dump-pages", "export-render-tree"})
                            undo = canvas.page(number=1, operation="undo")
                            self.assertEqual(undo["edit_digest"], opened["edit_digest"])
                            redo = canvas.page(number=2, operation="redo")
                            self.assertEqual(native_pixels(redo).tobytes(), exact.tobytes())
                            worker = canvas.working.native
                            saved = canvas.save("Synthetic resident page reflow", 2)
                            self.assertIsNotNone(worker.process.poll())
                            reopened = canvas.open(doc, "main", saved["id"], 2)
                            self.assertEqual(reopened["edit_digest"], sha256(content(doc, saved["id"])).hexdigest())
                            self.assertEqual(native_pixels(reopened).tobytes(), exact.tobytes())
                            self.assertEqual(reopened["tables"], frame["tables"])
                            appendix = canvas.page(number=reopened["count"])
                            self.assertEqual(appendix["shapes"], original_appendix["shapes"])
                            self.assertEqual({tuple(move["address"]): move["box"]
                                              for move in appendix["object_moves"] if move["kind"] == "shape"},
                                             shape_boxes)
                            self.assertEqual(native_pixels(appendix).tobytes(), appendix_pixels.tobytes())
                            if evidence := os.environ.get("DOCVERS_NATIVE_HANGUL_QA_OUTPUT"):
                                output = Path(evidence) / f"page-reflow-{path.suffix[1:]}"
                                output.mkdir(parents=True, exist_ok=True)
                                exact.save(output / "confirmed.png")
                                appendix_pixels.save(output / "appendix-before.png")
                                native_pixels(appendix).save(output / "appendix-reopened.png")
                            self.assertEqual(content(doc, base), path.read_bytes())

    def test_existing_breaks_use_resident_renderer_until_reopen(self):
        original = "가B12 mixed\n다E34 서식"
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            fixtures, _, convert = make_fixtures(folder, os.environ["DOCVERS_RHWP"],
                                                original, original.index("\n") + 1)
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                for path in fixtures:
                    line_break = original.index("\n")
                    for case, paragraph, text, offset, inserted in (
                        ("soft-before", 1, original, line_break, "X"),
                        ("soft-after", 1, original, line_break + 1, "한"),
                        ("hard-before", 1, original, len(original), "X"),
                        ("hard-after", 2, "후속 S90", 0, "한"),
                    ):
                        with self.subTest(format=path.suffix, case=case), closing(CanvasSession()) as canvas:
                            self.check_existing_break(canvas, path, case, paragraph, text, offset, inserted, convert)

    def test_resident_revision_replays_after_worker_exit_and_failed_save(self):
        def check_reference(canvas, response):
            worker = canvas.working.native
            pixels = native_pixels(response)
            caret = response["native_frame"]["caret"]
            before_reference, _, _ = worker.render(1, False, caret)
            reference, _, full = worker.render(1, False, caret, reference_layout=True)
            self.assertEqual(Image.frombytes("RGBA", pixels.size, full).convert("RGB").tobytes(), pixels.tobytes())
            for field in ("caret", "glyphs", "cell_rows", "fragments"):
                self.assertEqual(reference[field], before_reference[field])
            self.assertEqual(reference["geometry"]["placement"], before_reference["geometry"]["placement"])

        with TemporaryDirectory() as directory:
            folder = Path(directory)
            fixtures, original, _ = make_fixtures(folder, os.environ["DOCVERS_RHWP"])
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                for path in fixtures:
                    with self.subTest(format=path.suffix), closing(CanvasSession()) as canvas:
                        doc = register(str(path), path.name)
                        base = detail(doc, "main")["branch"]["head_id"]
                        opened = canvas.open(doc, "main", base, 1)
                        opened_pixels = native_pixels(opened).tobytes()
                        target = {"id": next(item["id"] for item in opened["objects"] if item["text"] == original)}
                        viewport = {"bounds": [0, 0, 1, 1], "zoom": 100}
                        formatted = canvas.page(number=1, operation="font", target=target,
                                                value="Courier New", selection=[1, 4], hangul_viewport=viewport)
                        self.assertEqual(formatted["native_frame"]["edit"]["exports"], 0)
                        formatted_pixels = native_pixels(formatted).tobytes()
                        smaller = canvas.page(number=1, operation="size", target=target,
                                              value=7, selection=[1, 4], hangul_viewport=viewport)
                        self.assertIsNotNone(smaller["native_frame"]["raster_patch"], smaller["native_frame"])
                        self.assertEqual(smaller["native_frame"]["edit"]["typesetPages"], 0)
                        self.assertNotEqual(native_pixels(smaller).tobytes(), formatted_pixels)
                        check_reference(canvas, smaller)
                        self.assertEqual(canvas.page(number=1, operation="undo")["edit_digest"],
                                         formatted["edit_digest"])
                        edited_text = original[:5] + "한" + original[5:]
                        edited = canvas.page(number=1, hangul_viewport=viewport, text_edit={
                            "target": target, "text": edited_text, "hangul_replacement": [5, 5],
                        })
                        pixels = native_pixels(edited).tobytes()
                        self.assertEqual(edited["native_frame"]["edit"]["exports"], 0)
                        self.assertEqual(edited["native_frame"]["timings"]["catalogExports"], 0)
                        self.assertNotIn("checkpoint", edited["native_frame"]["calls"])
                        self.assertEqual(canvas.working.data, path.read_bytes())
                        follower = next(item for item in edited["objects"] if item["text"] == "후속 S90")
                        colored = canvas.page(number=1, operation="color", target={"id": follower["id"]},
                                              value="006400", selection=[0, len(follower["text"])],
                                              hangul_viewport=viewport)
                        colored_pixels = native_pixels(colored).tobytes()
                        self.assertNotEqual(colored_pixels, pixels)
                        self.assertIsNotNone(colored["native_frame"]["raster_patch"], colored["native_frame"])
                        self.assertLess(colored["native_frame"]["timings"]["rasterPixels"],
                                        colored["native_frame"]["width"] * colored["native_frame"]["height"])
                        self.assertEqual(colored["native_frame"]["edit"]["typesetPages"], 0)
                        check_reference(canvas, colored)
                        self.assertEqual(native_pixels(canvas.page(number=1)).tobytes(), colored_pixels)
                        self.assertEqual(canvas.page(number=1, operation="undo")["edit_digest"], edited["edit_digest"])

                        worker = canvas.working.native
                        worker.process.terminate()
                        worker.process.wait(timeout=3)
                        replayed = canvas.page(number=1)
                        self.assertEqual(replayed["edit_digest"], edited["edit_digest"])
                        self.assertEqual(native_pixels(replayed).tobytes(), pixels)
                        undo = canvas.page(number=1, operation="undo")
                        self.assertEqual(undo["edit_digest"], formatted["edit_digest"])
                        original_frame = canvas.page(number=1, operation="undo")
                        self.assertEqual(original_frame["edit_digest"], opened["edit_digest"])
                        self.assertEqual(original_frame["native_frame"]["timings"]["catalogExports"], 0)
                        self.assertEqual(native_pixels(original_frame).tobytes(), opened_pixels)
                        canvas.page(number=1, operation="redo")
                        redo = canvas.page(number=1, operation="redo")
                        self.assertEqual(native_pixels(redo).tobytes(), pixels)

                        # A save can hold an older journal while subsequent input
                        # adds a revision. Materializing it must keep the later edit.
                        save_state = canvas.working.states[canvas.working.position]
                        later_text = edited_text + "새"
                        later = canvas.page(number=1, text_edit={
                            "target": target, "text": later_text,
                            "hangul_replacement": [len(edited_text)] * 2,
                        })
                        frozen_bytes = canvas.working.materialize_hangul(save_state)
                        self.assertEqual(canvas.working.current_key, later["edit_digest"])
                        self.assertNotEqual(canvas.working.final_data(), frozen_bytes)
                        self.assertIn(later_text, [item["text"] for item in canvas.page(number=1)["objects"]])
                        self.assertEqual(canvas.page(number=1, operation="undo")["edit_digest"], edited["edit_digest"])

                        with patch.object(canvas.working.native, "checkpoint", side_effect=ValueError("synthetic failure")):
                            with self.assertRaisesRegex(ValueError, "synthetic failure"):
                                canvas.save("Synthetic failed save", 1)
                        self.assertEqual(canvas.working.current_key, edited["edit_digest"])
                        self.assertEqual(detail(doc, "main")["branch"]["head_id"], base)
                        saved = canvas.save("Synthetic retry", 1)
                        reopened = canvas.open(doc, "main", saved["id"], 1)
                        self.assertIn(edited_text, [item["text"] for item in reopened["objects"]])
                        self.assertEqual(native_pixels(reopened).tobytes(), pixels)

    def test_late_color_edit_keeps_prefix_layout_and_pixels(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            run = synthetic_converter(folder, os.environ["DOCVERS_RHWP"])
            sample = rendered_sample(synthetic_blank(folder, run), "앞쪽 보호 AB12", page_height=48000)
            seed = folder / "late-seed.hwpx"
            last_text = "마지막 쪽 AB90"
            with open_package(sample) as package:
                section = parse_part(package, SECTION)
                for number in range(3, 6):
                    node = deepcopy(section[-1])
                    node.set("id", str(number))
                    node.set("pageBreak", "1")
                    node.find(f".//{HANGUL}t").text = last_text if number == 5 else f"보호 문단 {number}"
                    section.append(node)
                seed.write_bytes(rewrite_package(package, {SECTION: section}))
            paths = folder / "late.hwp", folder / "late.hwpx"
            run("convert", seed, paths[0])
            run("export-hwpx", *paths)
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                for path in paths:
                    with self.subTest(format=path.suffix), closing(CanvasSession()) as canvas:
                        document = register(str(path), path.name)
                        base = detail(document, "main")["branch"]["head_id"]
                        first = canvas.open(document, "main", base, 1)
                        prefix = native_pixels(first).tobytes()
                        count = first["count"]
                        self.assertGreaterEqual(count, 4)
                        active = canvas.page(number=count)
                        item = next(item for item in active["objects"] if item["text"] == last_text)
                        colored = canvas.page(number=count, operation="color", target={"id": item["id"]},
                                              value="245C8F", selection=[0, len(last_text)])
                        self.assertEqual(colored["count"], count)
                        self.assertEqual(colored["native_frame"]["edit"]["typesetPages"], 0)
                        frame, _, pixels = canvas.working.native.render(1, False, passive=True)
                        self.assertEqual(frame["treeBuilds"], 0)
                        decoded = Image.frombytes("RGBA", (frame["width"], frame["height"]), pixels)
                        self.assertEqual(decoded.convert("RGB").tobytes(), prefix)

    def check_existing_break(self, canvas, path, case, paragraph_index, original, offset, inserted, convert):
        def open_document(file):
            doc = register(str(file), file.name)
            version = detail(doc, "main")["branch"]["head_id"]
            return doc, canvas.open(doc, "main", version, 1)

        doc, opened = open_document(path)
        paragraph = next(item for item in opened["objects"] if item["text"] == original)
        target = {"id": paragraph["id"]}
        self.assertTrue(paragraph["native_body"])
        worker = canvas.working.native
        before = native_pixels(opened)
        if case == "soft-before":
            lower_top = int(paragraph["hangul_rows"][1][1] * before.height)
        elif case == "hard-after":
            lower_top = int(paragraph["box"][3] * before.height) + 2
        else:
            following = next(item for item in opened["objects"] if item["text"] == "후속 S90")
            lower_top = int(following["box"][1] * before.height)
        edited = original[:offset] + inserted + original[offset:]
        # Existing control spans cannot be replaced by a draft request.
        if "\n" in original:
            line_break = original.index("\n")
            rejected = canvas.hangul_draft(
                number=1, revision=opened["edit_digest"], draft_generation=1, target=target,
                text=original.replace("\n", "", 1), focus=line_break, selection=[line_break] * 2,
                replacement=[line_break, line_break + 1],
            )
            self.assertTrue(rejected["draft_rejected"])
        draft = canvas.hangul_draft(
            number=1, revision=opened["edit_digest"], draft_generation=1, target=target,
            text=edited, focus=offset + 1, selection=[offset + 1, offset + 1],
            composition=[offset, offset + 1], replacement=[offset, offset],
        )
        self.assertIn("native_frame", draft)
        self.assertTrue(draft["native_frame"]["composition"]["rects"])
        drafted = native_pixels(draft)
        self.assertEqual(drafted.size, before.size)
        changed = ImageChops.difference(before, drafted).getbbox()
        self.assertIsNotNone(changed)
        self.assertLessEqual(changed[3], lower_top)
        confirmed = canvas.page(number=1, text_edit={
            "target": target, "text": edited, "hangul_replacement": [offset, offset],
        })
        self.assertIs(canvas.working.native, worker)
        self.assertEqual(confirmed["text_backend"], "native-rhwp")
        frame = confirmed["native_frame"]
        self.assertEqual(frame["calls"]["renderDraft"], 1)
        self.assertEqual(frame["calls"]["text"], 1)
        self.assertEqual(frame["caret"]["rects"], [draft["native_frame"]["focus"]["rect"]])
        self.assertEqual(native_pixels(confirmed).tobytes(), drafted.tobytes())
        self.assertEqual(native_pixels(canvas.page(number=1, operation="undo")).tobytes(), before.tobytes())
        self.assertEqual(native_pixels(canvas.page(number=1, operation="redo")).tobytes(), drafted.tobytes())

        saved = canvas.save("Synthetic existing break", 1)
        destination = path.with_name(f"saved-{case}{path.suffix}")
        save_file(doc, saved["id"], str(destination), path.suffix[1:])
        _, reopened = open_document(destination)
        self.assertIn(edited, [item["text"] for item in reopened["objects"]])
        self.assertEqual(native_pixels(reopened).tobytes(), drafted.tobytes())
        inspected = (path, destination)
        if path.suffix == ".hwp":
            inspected = tuple(file.with_name(f"{file.name}-inspect.hwpx") for file in inspected)
            for file, copy in zip((path, destination), inspected, strict=True):
                convert("export-hwpx", file, copy)
        old, new = [
            [[(char, property_signature(props)) for char, props in row] for row in character_properties(file)]
            for file in inspected
        ]
        observed = "".join(char for char, _ in new[paragraph_index])
        self.assertEqual(observed, edited)
        self.assertEqual(new[paragraph_index].pop(offset)[0], inserted)
        self.assertEqual(old, new)

        if output := os.environ.get("DOCVERS_NATIVE_HANGUL_QA_OUTPUT"):
            evidence = Path(output) / "existing-break" / path.suffix[1:] / case
            evidence.mkdir(parents=True, exist_ok=True)
            for file in (path, destination):
                copyfile(file, evidence / file.name)
            before.save(evidence / "before.png")
            drafted.save(evidence / "draft.png")
            (evidence / "observed.json").write_text(json.dumps({
                "original": original, "expected": edited, "observed": observed,
                "backend": confirmed["text_backend"], "calls": frame["calls"],
                "changed_bounds": changed, "protected_region_top": lower_top,
                "draft_confirmed_reopened_pixels_match": True, "original_character_styles_match": True,
            }, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_composition_cancel_commit_and_reopen(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            fixtures, original, convert = make_fixtures(folder, os.environ["DOCVERS_RHWP"])
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"), document_repository():
                evidence = os.environ.get("DOCVERS_NATIVE_HANGUL_QA_OUTPUT")
                for path in fixtures:
                    with self.subTest(format=path.suffix), closing(CanvasSession()) as canvas:
                        self.check_document(canvas, path, original, convert, evidence)

    def check_document(self, canvas, path, original, convert, evidence):
        version = lambda document: detail(document, "main")["branch"]["head_id"]
        doc = register(str(path), path.name)
        base = version(doc)
        opened = canvas.open(doc, "main", base, 1, generation=12)
        base_object = next(item for item in opened["objects"] if item["text"] == original)
        target = {"id": base_object["id"]}
        revision = opened["edit_digest"]
        worker = canvas.working.native
        snapshot = canvas.working.data
        before = native_pixels(opened)
        neighbor = next(item for item in opened["objects"] if item["text"] == "후속 S90")
        top = int(neighbor["ink"][1] * before.height) - 2
        protected = (0, top, before.width, before.height)
        frames = []

        def draft(generation, insert, composition=None, first=2, follow_caret=True):
            value = original[:first] + insert + original[first:]
            focus = first + len(insert)
            return canvas.hangul_draft(
                generation=12, number=1, revision=revision, draft_generation=generation,
                target=target, text=value, focus=focus, selection=[focus, focus],
                composition=composition, follow_caret=follow_caret, replacement=[first, first],
            )

        def capture(label, frame):
            self.assertIn("native_frame", frame, frame)
            image = native_pixels(frame)
            frames.append((label, image, frame))
            return image

        preedit = draft(1, "ㅎ", [2, 3])
        composing = capture("preedit", preedit)
        self.assertNotEqual(before.tobytes(), composing.tobytes())
        self.assertTrue(preedit["native_frame"]["composition"]["rects"])
        self.assertIsNone(ImageChops.difference(composing.crop(protected), before.crop(protected)).getbbox())
        composition = draft(2, "하", [2, 3])
        capture("compose", composition)
        self.assertTrue(draft(1, "ㅎ", [2, 3])["draft_rejected"])
        cancel = draft(3, "")
        self.assertEqual(capture("cancel", cancel).tobytes(), before.tobytes())
        self.assertEqual(version(doc), base)
        self.assertEqual(canvas.working.position, 0)
        self.assertEqual(canvas.working.data, snapshot)

        # A committed preview reads the base even while a draft is resident.
        draft(4, "취소")
        self.assertEqual(native_pixels(canvas.page(number=1)).tobytes(), before.tobytes())

        after = draft(5, "한A7")
        after_pixels = capture("draft", after)
        self.assertEqual(after["edit_digest"], revision)
        self.assertEqual(after["native_frame"]["worker_revision"], opened["native_frame"]["worker_revision"])
        self.assertEqual(after["native_frame"]["timings"]["exports"], 0)
        after_body = next(item for item in after["body"] if item["id"] == target["id"])
        self.assertEqual(after_body["glyph_boxes"][:2], base_object["glyph_boxes"][:2])
        start, _, stops, _ = after_body["hangul_rows"][0]
        self.assertAlmostEqual(stops[5 - start], after["native_frame"]["focus"]["rect"][0],
                               delta=1 / after["native_frame"]["width"])
        self.assertIsNone(ImageChops.difference(after_pixels.crop(protected), before.crop(protected)).getbbox())
        passive = canvas.hangul_page_preview(12, 1, revision)
        self.assertEqual(capture("passive", passive).tobytes(), before.tobytes())
        self.assertEqual(worker.calls["passive_render"], 1)
        self.assertEqual(canvas.working.current_key, revision)
        final_text = original[:2] + "한A7" + original[2:]
        confirmed = canvas.page(number=1, text_edit={
            "target": target, "text": final_text, "hangul_replacement": [2, 2],
        })
        self.assertTrue(draft(6, "오래된 요청")["draft_rejected"])
        self.assertEqual(confirmed["text_backend"], "native-rhwp")
        self.assertEqual(confirmed["native_frame"]["calls"]["text"], 1)
        self.assertEqual(after["native_frame"]["focus"]["rect"], confirmed["native_frame"]["caret"]["rects"][0])
        self.assertEqual(capture("confirmed", confirmed).tobytes(), after_pixels.tobytes())
        self.assertEqual(capture("undo", canvas.page(number=1, operation="undo")).tobytes(), before.tobytes())
        self.assertEqual(capture("redo", canvas.page(number=1, operation="redo")).tobytes(), after_pixels.tobytes())
        saved = canvas.save("Synthetic Hangul draft", 1, include_preview=True)
        committed = saved["committed_frame"]
        saved_digest = sha256(content(doc, saved["id"])).hexdigest()
        self.assertEqual(committed["edit_digest"], saved_digest)
        self.assertEqual(committed["native_frame"]["revision"], saved_digest)
        self.assertEqual(capture("saved", committed).tobytes(), after_pixels.tobytes())
        saved_worker = canvas.saved_preview.native
        canvas.close()
        self.assertIsNotNone(saved_worker.process.poll())
        destination = path.with_name(f"saved{path.suffix}")
        extension = path.suffix[1:]
        save_file(doc, saved["id"], str(destination), extension)
        reopened_doc = register(str(destination), destination.name)
        reopened = canvas.open(reopened_doc, "main", version(reopened_doc), 1)
        self.assertEqual(capture("reopen", reopened).tobytes(), after_pixels.tobytes())

        file_format_paths = [path, destination]
        if extension == "hwp":
            file_format_paths = [file.with_name(f"{file.name}-inspect.hwpx") for file in file_format_paths]
            for file, inspected in zip((path, destination), file_format_paths, strict=True):
                convert("export-hwpx", file, inspected)
        old, new = [
            [[(char, property_signature(props)) for char, props in row] for row in character_properties(file)]
            for file in file_format_paths
        ]
        self.assertEqual(old[1], new[1][:2] + new[1][5:])
        self.assertEqual(old[0], new[0])
        self.assertEqual(old[2], new[2])

        inserted = "한글 A56 " * 180
        long_text = final_text[:2] + inserted + final_text[2:]
        focus = 2 + len(inserted)
        long_draft = canvas.hangul_draft(
            number=1, revision=reopened["edit_digest"], draft_generation=1, target=target,
            text=long_text, focus=focus, selection=[focus, focus],
        )
        reflow = capture("reflow", long_draft)
        self.assertGreater(long_draft["page"], 1)
        self.assertEqual(long_draft["damage"], {"from_page": 1})
        self.assertTrue(long_draft["native_frame"]["focus"]["rect"])
        geometry = next(item for item in long_draft["body"] if item["id"] == target["id"])
        self.assertTrue(geometry["glyph_boxes"])
        self.assertLessEqual(geometry["fragment"][0], focus)
        self.assertGreater(geometry["fragment"][1], focus)
        passive = canvas.hangul_page_preview(canvas.generation, 1, reopened["edit_digest"])
        self.assertEqual(capture("reflow-passive", passive).tobytes(), native_pixels(reopened).tobytes())
        long_confirmed = canvas.page(number=1, text_edit={
            "target": target, "text": long_text, "hangul_caret": focus,
        })
        self.assertEqual(long_confirmed["text_backend"], "native-rhwp")
        self.assertEqual(long_confirmed["page"], long_draft["page"])
        self.assertEqual(capture("reflow-confirmed", long_confirmed).tobytes(), reflow.tobytes())
        raw_saved = path.with_name(f"reflow-saved{path.suffix}")
        raw_saved.write_bytes(canvas.working.final_data())
        if extension == "hwp":
            converted = raw_saved.with_name("reflow-inspect.hwpx")
            convert("export-hwpx", raw_saved, converted)
            raw_saved = converted
        reflow_properties = [[(char, property_signature(props)) for char, props in row]
                             for row in character_properties(raw_saved)]
        self.assertEqual(new[1], reflow_properties[1][:2] + reflow_properties[1][focus:])
        self.assertEqual(new[2], reflow_properties[2])

        if evidence:
            folder = Path(evidence) / extension
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "lower-format.json").write_text(json.dumps({
                "pixel_region": protected,
                "expected": old[2],
                "reopened": new[2],
                "after_reflow": reflow_properties[2],
            }, ensure_ascii=False, indent=2))
            before.save(folder / "before.png")
            for label, image, frame in frames:
                image.save(folder / f"{label}.png")
                if image.size == before.size:
                    ImageChops.difference(before, image).save(folder / f"{label}-diff.png")
                (folder / f"{label}.json").write_text(json.dumps(frame, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    unittest.main()
