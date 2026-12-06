"""Exercise draft and confirmed frames on the same resident HWP/HWPX worker."""

from contextlib import closing
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

from desktop.bridge import CanvasSession, detail, register, save_file
from desktop.hangul_format import format_paragraph, property_signature
from desktop.hangul_native import native_worker
from test_hangul_text_edit_preservation import character_properties, native_pixels, rendered_sample
import store


def make_fixtures(folder, rhwp, original="가A12  mixed 한글 Z89", style_start=6):
    def run(*args):
        subprocess.run([rhwp, *map(str, args)], cwd=folder, check=True, capture_output=True,
                       env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"), timeout=30)

    spec = folder / "blank.json"
    spec.write_text('{"version":"1","blocks":[]}')
    blank = folder / "blank.hwpx"
    run("scaffold", spec, "--format", "hwpx", "-o", blank)
    data = rendered_sample(blank.read_bytes(), original, page_height=48000)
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
    def test_existing_breaks_use_resident_renderer_until_reopen(self):
        original = "가B12 mixed\n다E34 서식"
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            fixtures, _, convert = make_fixtures(folder, os.environ["DOCVERS_RHWP"],
                                                original, original.index("\n") + 1)
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"):
                store.initialize()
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
            with patch.object(store, "DATABASE", folder / "synthetic.sqlite3"):
                store.initialize()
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
        saved = canvas.save("Synthetic Hangul draft", 1)
        self.assertIsNotNone(worker.process.poll())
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
        raw_saved.write_bytes(canvas.working.data)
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
