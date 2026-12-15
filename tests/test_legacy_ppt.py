"""Binary PPT direct text writes: scope gate, preservation proof and desktop save flow."""

import hashlib
import io
import os
import shutil
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import olefile
from pptx import Presentation
from pptx.util import Inches

import preview
import store
from desktop import bridge
from gitdoc.adapters.documents import legacy_ppt
from editing import editable_office_blocks, modify_document
from extract import extract_for_version

ENABLED = {legacy_ppt.ENV: "1"}
DISABLED = {legacy_ppt.ENV: "0"}
FREE, END, FATSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
LIMIT = 50 * 1024 * 1024
NATIVE = legacy_ppt.BLOCK_BASE


def cfb(streams):
    """A minimal version 3 compound file with mini and regular streams."""
    small = {name: data for name, data in streams.items() if len(data) < 4096}
    large = {name: data for name, data in streams.items() if len(data) >= 4096}
    mini_stream, minifat, starts = bytearray(), [], {}
    for name, data in small.items():
        count = (len(data) + 63) // 64
        starts[name] = len(minifat) if count else END
        minifat += [len(minifat) + index + 1 for index in range(count - 1)] + ([END] if count else [])
        mini_stream += data.ljust(count * 64, b"\0")
    names = list(streams)

    def sectors(length):
        return (length + 511) // 512

    payloads = [("dir", 128 * (1 + len(names))), ("minifat", 4 * len(minifat)), ("root", len(mini_stream))]
    payloads += [(name, len(data)) for name, data in large.items()]
    used = sum(sectors(length) for _, length in payloads)
    fat_count = 1
    while fat_count * 128 < fat_count + used:
        fat_count += 1
    fat, first = [FATSECT] * fat_count, {}
    for key, length in payloads:
        count = sectors(length)
        first[key] = len(fat) if count else END
        fat += [len(fat) + index + 1 for index in range(count - 1)] + ([END] if count else [])
    fat += [FREE] * (fat_count * 128 - len(fat))

    def entry(name, kind, start, size, child=FREE, right=FREE):
        encoded = name.encode("utf-16-le") + b"\0\0"
        return (encoded.ljust(64, b"\0") + struct.pack("<HBBIII", len(encoded), kind, 1, FREE, right, child)
                + bytes(36) + struct.pack("<IQ", start, size))

    directory = entry("Root Entry", 5, first["root"], len(mini_stream), child=1 if names else FREE)
    for index, name in enumerate(names):
        directory += entry(name, 2, starts[name] if name in small else first[name], len(streams[name]),
                           right=index + 2 if index + 1 < len(names) else FREE)
    empty = bytes(64) + struct.pack("<HBBIII", 0, 0, 0, FREE, FREE, FREE) + bytes(48)
    directory += empty * (-len(directory) // 128 % 4)
    content = {"dir": bytes(directory), "minifat": struct.pack(f"<{len(minifat)}I", *minifat),
               "root": bytes(mini_stream), **large}
    header = (legacy_ppt.OLE + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6)
              + struct.pack("<9I", 0, fat_count, first["dir"], 0, 4096, first["minifat"],
                            sectors(4 * len(minifat)), END, 0)
              + struct.pack("<109I", *(list(range(fat_count)) + [FREE] * (109 - fat_count))))
    body = struct.pack(f"<{len(fat)}I", *fat)
    for key, length in payloads:
        data = content[key]
        body += data.ljust(sectors(length) * 512, b"\xff" if key == "minifat" else b"\0")
    return header + body


def rec(kind, body=b"", instance=0, version=0):
    return struct.pack("<HHI", version | (instance << 4), kind, len(body)) + body


def box(kind, *items, instance=0):
    return rec(kind, b"".join(items), instance, 0xF)


def text_records(text, wide=True, extra=()):
    atom = rec(0x0FA0, text.encode("utf-16-le")) if wide else rec(0x0FA8, text.encode("latin-1"))
    style = rec(0x0FA1, struct.pack("<IHI", len(text) + 1, 0, 0) + struct.pack("<II", len(text) + 1, 0))
    return rec(0x0F9F, struct.pack("<I", 1)) + atom + style + b"".join(extra)


def vba_info(project_id=0, has_macros=0, version=1):
    atom = rec(0x0400, struct.pack("<III", project_id, has_macros, version), version=2)
    return box(0x03FF, atom, instance=1)


def ppt_bytes(slides, *, last_edit=0, token=0xE391C05F, vba=False, storage=None, project_record=None):
    outline = []
    for index, slide in enumerate(slides):
        outline.append(rec(0x03F3, struct.pack("<IIiII", index + 2, 0, len(slide["outline"]), 256 + index, 0)))
        outline += [text_records(text, wide) for text, wide in slide["outline"]]
    items = [rec(0x03E9, bytes(40)), box(0x0FF0, *outline)]
    if vba:
        items.append(box(0x07D0, box(0x03FF, rec(0x0400, bytes(12)))))
    if project_record is not None:
        items.append(box(0x07D0, project_record))
    stream = bytearray(box(0x03E8, *items, rec(0x03EA)))
    offsets = [0]
    for slide in slides:
        shapes = []
        for item in slide["boxes"]:
            content = rec(0x0F9E, struct.pack("<i", item)) if isinstance(item, int) else text_records(*item)
            shapes.append(box(0xF004, rec(0xF00A, bytes(8)), box(0xF00D, content)))
        records = [rec(0x03EF, bytes(24))]
        if slide.get("hidden") is not None:
            records.append(rec(0x03F9, struct.pack("<iIBBHB3x", 0, 0, 0, 0, 4 if slide["hidden"] else 0, 0)))
        records.append(box(0x040C, box(0xF002, rec(0xF008, bytes(8)), box(0xF003, *shapes))))
        offsets.append(len(stream))
        stream += box(0x03EE, *records)
    directory = len(stream)
    stream += rec(0x1772, struct.pack(f"<I{len(offsets)}I", 1 | (len(offsets) << 20), *offsets))
    user = len(stream)
    stream += rec(0x0FF5, struct.pack("<IHBBIIIIHH", 256, 0, 0, 3, last_edit, directory, 1, len(offsets), 1, 0))
    name = b"synthetic"
    current = rec(0x0FF6, struct.pack("<IIIHHBBH", 0x14, token, user, len(name), 0x03F4, 3, 0, 0)
                  + name + struct.pack("<I", 8))
    streams = {"Current User": current, "PowerPoint Document": bytes(stream),
               "\x05SummaryInformation": b"\xfe\xff" + bytes(46), "Pictures": b"PNGDATA" * 3}
    if storage:
        streams[storage] = b"x"
    return cfb(streams)


def deck(long_text=False, *, body="Body line A", neighbor="Body line B", hidden=True, order=(0, 1, 2),
         project_record=None):
    third = "Third ASCII" + (" padding" * 400 if long_text else "")
    slides = [
        {"outline": [("Synthetic Title One", True), (f"{body}\r{neighbor}", True)],
         "boxes": [0, 1, ("Footer box", True, [rec(0x0FD8, bytes(4))])], "hidden": False},
        {"outline": [("Hidden Slide Title", False)], "boxes": [0, ("Free text 둘", True)], "hidden": hidden},
        {"outline": [(third, long_text)], "boxes": [0]},
    ]
    return ppt_bytes([slides[index] for index in order], project_record=project_record)


EDITS = [{"id": NATIVE + 100002, "text": "Body line Z"}, {"id": NATIVE + 200002, "text": "Free text 셋"},
         {"id": NATIVE + 300001, "text": "Third ascii"}]


def converter_guard(*args, **kwargs):
    raise AssertionError("external converter called")


class ScopeTests(unittest.TestCase):
    def test_default_activation_requires_both_installers(self):
        complete = {"read": True, "compare": True, "save": True, "reopen": True,
                    "converter_calls": 0, "build": "test-build"}
        self.assertFalse(legacy_ppt.scope_verified())
        with patch.dict(os.environ, {legacy_ppt.ENV: ""}):
            self.assertFalse(legacy_ppt.enabled())
        self.assertTrue(legacy_ppt.scope_verified(evidence={legacy_ppt.SCOPE: {"macos": complete, "windows": complete}}))
        for windows in (None, dict(complete, compare=False), dict(complete, reopen=False), dict(complete, converter_calls=1),
                        dict(complete, converter_calls=False), dict(complete, build="")):
            self.assertFalse(legacy_ppt.scope_verified(
                evidence={legacy_ppt.SCOPE: {"macos": complete, "windows": windows}}))
        with patch.dict(legacy_ppt.EVIDENCE, {legacy_ppt.SCOPE: {"macos": complete, "windows": complete}}), \
                patch.dict(os.environ, {legacy_ppt.ENV: ""}):
            self.assertTrue(legacy_ppt.enabled())
            with patch.dict(os.environ, DISABLED):
                self.assertFalse(legacy_ppt.enabled())

    def test_rejected_inputs_cannot_enter_pilot_editing(self):
        slides = [{"outline": [("Alpha", True)], "boxes": [0]}]
        for data in (ppt_bytes(slides, last_edit=8), ppt_bytes(slides, token=0xF3D1C4DF),
                     ppt_bytes(slides, vba=True), ppt_bytes(slides, storage="_signatures"), b"PK\x03\x04"):
            with self.assertRaises(legacy_ppt.OutOfScope):
                legacy_ppt.read_deck(data)
        with patch.dict(os.environ, ENABLED), patch("editing.convert_for_edit", side_effect=converter_guard):
            with self.assertRaisesRegex(ValueError, "직접 텍스트 편집을 지원하지 않습니다"):
                editable_office_blocks("ppt", ppt_bytes(slides, last_edit=8))

    def test_empty_vba_marker_stays_byte_identical_after_edit_and_reopen(self):
        for version in (1, 2):
            with self.subTest(version=version):
                marker = vba_info(version=version)
                original = deck(project_record=marker)
                updated = legacy_ppt.edit_blocks(original, [EDITS[0]])
                reopened = legacy_ppt.read_deck(updated)
                self.assertIn(marker, reopened.stream)
                self.assertEqual(reopened.blocks[1].text, "Body line Z")
                self.assertTrue(legacy_ppt.compare(original, updated)["structure"])

    def test_nonempty_or_malformed_vba_markers_are_rejected(self):
        for marker in (vba_info(project_id=3), vba_info(has_macros=1), vba_info(version=0),
                       vba_info() * 2, rec(0x0400, struct.pack("<III", 0, 0, 1), version=2)):
            with self.subTest(marker=marker), self.assertRaisesRegex(legacy_ppt.OutOfScope, "macro project"):
                legacy_ppt.read_deck(deck(project_record=marker))

    def test_disabled_scope_uses_the_converter(self):
        with patch.dict(os.environ, DISABLED), patch("editing.convert_for_edit", side_effect=ValueError("fallback")) as convert:
            with self.assertRaisesRegex(ValueError, "fallback"):
                editable_office_blocks("ppt", deck())
            convert.assert_called_once()

    def test_native_block_id_is_never_applied_to_the_disabled_scope(self):
        fields = {"operation": "edit_blocks", "changes": [{"id": NATIVE + 100002, "text": "Body line Z"}]}
        with patch.dict(os.environ, DISABLED), patch("editing.convert_for_edit", side_effect=converter_guard):
            with self.assertRaisesRegex(ValueError, "다시 열어"):
                modify_document("ppt", deck(), fields, LIMIT)


class DirectWriteTests(unittest.TestCase):
    def setUp(self):
        for target in ("editing.convert_for_edit", "preview.run_office_converter",
                       "desktop.exporting.run_office_converter"):
            guard = patch(target, side_effect=converter_guard)
            guard.start()
            self.addCleanup(guard.stop)
        env = patch.dict(os.environ, ENABLED)
        env.start()
        self.addCleanup(env.stop)

    def test_blocks_follow_slide_drawing_order_and_mark_fields(self):
        parsed = legacy_ppt.read_deck(deck())
        self.assertEqual([(block.id, block.text, block.editable) for block in parsed.blocks], [
            (NATIVE + 100001, "Synthetic Title One", True), (NATIVE + 100002, "Body line A", True), (NATIVE + 100003, "Body line B", True),
            (NATIVE + 100004, "Footer box", False), (NATIVE + 200001, "Hidden Slide Title", True), (NATIVE + 200002, "Free text 둘", True),
            (NATIVE + 300001, "Third ASCII", True)])
        self.assertEqual([hidden for _, _, hidden in parsed.signature()["slides"]], [False, True, False])
        self.assertEqual(editable_office_blocks("ppt", deck())[1], {"id": NATIVE + 100002, "section": "슬라이드 1",
                                                                    "text": "Body line A"})

    def check_preserved(self, original, updated, changed):
        report = legacy_ppt.compare(original, updated)
        for key in ("same_size", "slides", "structure", "other_streams", "blocks_aligned"):
            self.assertTrue(report[key], key)
        self.assertEqual(report["hidden"], [False, True, False])
        self.assertEqual({item["id"]: item["after"] for item in report["changed"]}, changed)
        with olefile.OleFileIO(io.BytesIO(original)) as before, olefile.OleFileIO(io.BytesIO(updated)) as after:
            self.assertEqual(before.listdir(), after.listdir())
            for path in before.listdir():
                if path != ["PowerPoint Document"]:
                    self.assertEqual(before.openstream(path).read(), after.openstream(path).read())

    def test_same_length_edits_patch_only_text_bytes(self):
        for long_text in (False, True):
            with self.subTest(regular_sectors=long_text):
                original = deck(long_text)
                edits = EDITS if not long_text else EDITS[:2]
                metrics = {}
                updated = modify_document("ppt", original, {"operation": "edit_blocks", "changes": edits},
                                          LIMIT, metrics=metrics)
                self.assertEqual(metrics["backend"], "ppt-native")
                self.assertEqual(metrics["converter_calls"], 0)
                self.assertEqual(original, deck(long_text))
                expected = {edit["id"]: edit["text"] for edit in edits}
                self.check_preserved(original, updated, expected)
                diff = [index for index, (a, b) in enumerate(zip(original, updated)) if a != b]
                self.assertLessEqual(len(diff), sum(len(edit["text"].encode("utf-16-le")) for edit in edits))
                blocks = {block["id"]: block["text"] for block in editable_office_blocks("ppt", updated)}
                self.assertEqual({key: blocks[key] for key in expected}, expected)
                self.assertEqual(blocks[NATIVE + 100001], "Synthetic Title One")

    def test_extraction_is_native_inside_scope(self):
        text, error = extract_for_version("ppt", deck())
        self.assertEqual(error, "")
        self.assertEqual(text.splitlines()[:3], ["[슬라이드 1 · ID 256]", "Synthetic Title One", "Body line A"])

    def test_unsupported_edits_raise_out_of_scope(self):
        original = deck()
        for change in ({"id": NATIVE + 100002, "text": "Body line A longer"}, {"id": NATIVE + 100004, "text": "Footer xox"},
                       {"id": NATIVE + 300001, "text": "Third 한글이다"}, {"id": NATIVE + 100002, "text": "Body\tline"},
                       {"id": NATIVE + 100002, "text": "Body line😀"},
                       {"id": NATIVE + 100002, "text": "Body line Z", "style": {"bold": True}},
                       {"id": 999999, "text": "x"}, {"id": NATIVE + 100002, "text": "Body line A"}):
            with self.subTest(change=change), self.assertRaises(legacy_ppt.OutOfScope):
                legacy_ppt.edit_blocks(original, [change])

    def test_shared_and_unreferenced_outline_text_cannot_be_written_directly(self):
        original = ppt_bytes([{"outline": [("Shared", True), ("Unused", True)], "boxes": [0, 0]}])
        self.assertEqual([block.editable for block in legacy_ppt.read_deck(original).blocks], [False, False])
        for change in ({"id": NATIVE + 100001, "text": "Edited"}, {"id": NATIVE + 100002, "text": "Edited"}):
            with self.subTest(change=change), self.assertRaises(legacy_ppt.OutOfScope):
                legacy_ppt.edit_blocks(original, [change])


def fallback_pptx():
    presentation = Presentation()
    texts = [["Synthetic Title One", "Body line A", "Body line B", "Footer box"],
             ["Hidden Slide Title", "Free text 둘"], ["Third ASCII"]]
    for slide_texts in texts:
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        for text in slide_texts:
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = text
    output = io.BytesIO()
    presentation.save(output)
    return output.getvalue()


class FallbackTests(unittest.TestCase):
    def test_unsupported_edit_continues_with_existing_conversion(self):
        original = deck()
        saved = deck(body="Body line A, longer", project_record=vba_info())
        calls = []

        def convert(extension, target, data):
            calls.append((extension, target))
            if target == "pptx":
                self.assertEqual(data, original)
                return fallback_pptx()
            blocks = {block["id"]: block["text"] for block in editable_office_blocks("pptx", data)}
            self.assertIn("Body line A, longer", blocks.values())
            self.assertIn("Synthetic Title One", blocks.values())
            return saved

        with patch.dict(os.environ, ENABLED), patch("editing.convert_for_edit", side_effect=convert):
            metrics = {}
            result = modify_document("ppt", original, {"operation": "edit_blocks", "changes": [
                {"id": NATIVE + 100002, "text": "Body line A, longer"}]}, LIMIT, metrics=metrics)
            self.assertEqual(editable_office_blocks("ppt", result)[1]["text"], "Body line A, longer")
        self.assertEqual(result, saved)
        self.assertEqual(calls, [("ppt", "pptx"), ("pptx", "ppt")])
        self.assertEqual(metrics["backend"], "fallback")
        self.assertEqual(original, deck())

    def test_unmappable_fallback_refuses_to_save(self):
        with patch.dict(os.environ, ENABLED), patch("editing.convert_for_edit", return_value=fallback_pptx()):
            with self.assertRaisesRegex(ValueError, "원본은 그대로"):
                modify_document("ppt", ppt_bytes([{"outline": [("Only native", True)], "boxes": [0]}]),
                                {"operation": "edit_blocks", "changes": [{"id": NATIVE + 100001, "text": "Changed text"}]},
                                LIMIT)

    def test_fallback_remaps_only_unambiguous_text_on_the_same_slide(self):
        parsed = legacy_ppt.read_deck(deck())
        changes = [{"id": NATIVE + 100002, "text": "Body line A longer"}]
        rows = [(21, "슬라이드 2", "Body line A"), (11, "슬라이드 1", "Body line A")]
        self.assertEqual(legacy_ppt.remap_changes(parsed, changes, rows), [dict(changes[0], id=11)])
        for blocks in (rows[:1], rows + [(12, "슬라이드 1", "Body line A")]):
            with self.assertRaisesRegex(ValueError, "원본은 그대로"):
                legacy_ppt.remap_changes(parsed, changes, blocks)


class DesktopSaveTests(unittest.TestCase):
    """Open → edit → new version → reopen with an empty cache on a synthetic database."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gitdoc-ppt-native-")
        self.addCleanup(folder.cleanup)
        self.case = Path(folder.name)
        for target, value in (("DATABASE", self.case / "synthetic.sqlite3"), ("CACHE", self.case / "cache")):
            patcher = patch.object(store if target == "DATABASE" else preview, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.converter_guards = []
        for target in ("editing.convert_for_edit", "preview.executable", "preview.run_converter",
                       "preview.run_office_converter", "desktop.exporting.run_office_converter"):
            guard = patch(target, side_effect=converter_guard)
            self.converter_guards.append(guard.start())
            self.addCleanup(guard.stop)
        env = patch.dict(os.environ, ENABLED)
        env.start()
        self.addCleanup(env.stop)
        store.initialize()

    def test_save_new_ppt_version_and_reopen(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        opened = bridge.view(doc, [base])
        self.assertEqual(opened["faults"], [])
        self.assertEqual([slide["id"] for slide in opened["slides"][0]], [256, 257, 258])
        blocks = bridge.edit_contents(doc, base)
        target = next(block for block in blocks if block["text"] == "Body line A")
        changes = [{"id": target["id"], "text": "Body line Z"}]
        saved = bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT 직접 저장")
        shutil.rmtree(self.case / "cache", ignore_errors=True)
        exported = self.case / "saved.ppt"
        bridge.save_file(doc, saved["id"], str(exported), "ppt", overwrite=False)
        data = exported.read_bytes()
        with (olefile.OleFileIO(io.BytesIO(source)) as original_container,
              olefile.OleFileIO(io.BytesIO(data)) as saved_container):
            self.assertEqual(saved_container.listdir(), original_container.listdir())
            self.assertTrue(saved_container.exists("PowerPoint Document"))
            self.assertTrue(saved_container.exists("Current User"))
            for path in original_container.listdir():
                if path != ["PowerPoint Document"]:
                    with self.subTest(stream=path):
                        self.assertEqual(saved_container.openstream(path).read(), original_container.openstream(path).read())
        reopened = {block["id"]: block["text"] for block in bridge.edit_contents(doc, saved["id"])}
        self.assertEqual(reopened[target["id"]], "Body line Z")
        self.assertEqual(reopened[NATIVE + 100001], "Synthetic Title One")
        reopened_view = bridge.view(doc, [saved["id"]])
        compared = bridge.view(doc, [base, saved["id"]])
        self.assertEqual(reopened_view["faults"], [])
        self.assertEqual(compared["faults"], [])
        before, after = compared["slides"]
        self.assertEqual(before, opened["slides"][0])
        self.assertEqual(after, reopened_view["slides"][0])
        self.assertEqual(after[1:], before[1:])
        self.assertEqual(after[0], dict(before[0], text="Synthetic Title One\nBody line Z\nBody line B\nFooter box"))
        self.assertEqual(compared["slide_pairs"], [
            {"left": 1, "right": 1, "changed": True},
            {"left": 2, "right": 2, "changed": False},
            {"left": 3, "right": 3, "changed": False},
        ])
        changes = [line for line in compared["diff"].splitlines() if line.startswith(("+", "-"))]
        self.assertEqual(changes, ["-Body line A", "+Body line Z"])
        report = legacy_ppt.compare(source, data)
        self.assertTrue(all(report[key] for key in ("slides", "structure", "other_streams", "blocks_aligned")))
        self.assertEqual(report["hidden"], [False, True, False])
        self.assertEqual(original.read_bytes(), source)
        with store.database(readonly=True) as db:
            base_record = store.find_version(db, doc, base, "content, sha256")
            new_record = store.find_version(db, doc, saved["id"], "base_id, content, extension, extracted")
            count = db.execute("SELECT COUNT(*) FROM versions WHERE document_id = ?", (doc,)).fetchone()[0]
        self.assertEqual(base_record["content"], source)
        self.assertEqual(base_record["sha256"], hashlib.sha256(source).hexdigest())
        self.assertEqual(new_record["base_id"], base)
        self.assertEqual(new_record["content"], data)
        self.assertEqual(new_record["extension"], "ppt")
        self.assertEqual(count, 2)
        self.assertIn("Body line Z", new_record["extracted"])
        shutil.rmtree(self.case / "cache", ignore_errors=True)
        imported = bridge.register(str(exported), "Reopened synthetic PPT")
        with store.database(readonly=True) as db:
            imported_version = store.find_branch(db, imported, "main")["head_id"]
        imported_view = bridge.view(imported, [imported_version])
        self.assertEqual(imported_view["faults"], [])
        self.assertEqual(imported_view["slides"], [after])
        for guard in self.converter_guards:
            guard.assert_not_called()

    def test_failed_fallback_creates_no_version_and_preserves_the_original(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        target = next(block for block in bridge.edit_contents(doc, base) if block["text"] == "Free text 둘")
        changes = [{"id": target["id"], "text": "Free text is longer"}]
        with patch("editing.convert_for_edit", side_effect=ValueError("PPT fallback stopped")) as convert:
            with self.assertRaisesRegex(ValueError, "PPT fallback stopped"):
                bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT fallback")
        convert.assert_called_once_with("ppt", "pptx", source)
        self.assert_original_only(doc, base, original, source)

    def test_failed_fallback_export_keeps_only_original_version(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        target = next(block for block in bridge.edit_contents(doc, base) if block["text"] == "Body line A")
        converted = Presentation()
        slide = converted.slides.add_slide(converted.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = target["text"]
        output = io.BytesIO()
        converted.save(output)
        replacement = "Body line A, longer"
        changes = [{"id": target["id"], "text": replacement}]
        with patch("editing.convert_for_edit", side_effect=[output.getvalue(), ValueError("PPT export failed")]) as convert:
            with self.assertRaisesRegex(ValueError, "PPT export failed"):
                bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT fallback")
        self.assertEqual(convert.call_count, 2)
        self.assertEqual(convert.call_args_list[0].args, ("ppt", "pptx", source))
        working_format, saved_format, working_data = convert.call_args_list[1].args
        self.assertEqual((working_format, saved_format), ("pptx", "ppt"))
        self.assertEqual([block["text"] for block in editable_office_blocks("pptx", working_data)], [replacement])
        self.assert_original_only(doc, base, original, source)

    def test_fallback_export_with_changed_slide_state_keeps_only_original_version(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        target = next(block for block in bridge.edit_contents(doc, base) if block["text"] == "Body line A")
        replacement = "Body line A, longer"
        changes = [{"id": target["id"], "text": replacement}]
        converted = fallback_pptx()
        for label, saved in (
            ("unreadable", b"not a binary PPT"),
            ("unsupported VBA project", deck(body=replacement, project_record=vba_info(project_id=3))),
            ("edit missing", source),
            ("neighbor changed", deck(body=replacement, neighbor="Changed neighbor")),
            ("hidden state changed", deck(body=replacement, hidden=False)),
            ("order changed", deck(body=replacement, order=(2, 1, 0))),
        ):
            with self.subTest(label=label), patch("editing.convert_for_edit", side_effect=[converted, saved]) as convert:
                with self.assertRaisesRegex(ValueError, "변환 저장본의 슬라이드와 편집값"):
                    bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT fallback")
                self.assertEqual(convert.call_count, 2)
                self.assert_original_only(doc, base, original, source)

    def test_ambiguous_fallback_creates_no_version_and_preserves_the_original(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        target = next(block for block in bridge.edit_contents(doc, base) if block["text"] == "Body line A")
        converted = Presentation()
        slide = converted.slides.add_slide(converted.slide_layouts[6])
        for _ in range(2):
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = target["text"]
        output = io.BytesIO()
        converted.save(output)
        changes = [{"id": target["id"], "text": "Body line A, longer"}]
        with patch("editing.convert_for_edit", return_value=output.getvalue()) as convert:
            with self.assertRaisesRegex(ValueError, "원본은 그대로"):
                bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT fallback")
        convert.assert_called_once_with("ppt", "pptx", source)
        self.assert_original_only(doc, base, original, source)

    def test_unsupported_deck_keeps_only_original_version(self):
        source = ppt_bytes([{"outline": [("Alpha", True)], "boxes": [0]}], vba=True)
        original = self.case / "unsupported.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        changes = [{"id": 1, "text": "Omega"}]
        with self.assertRaisesRegex(ValueError, "직접 텍스트 편집을 지원하지 않습니다"):
            bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT pilot")
        for guard in self.converter_guards:
            guard.assert_not_called()
        self.assert_original_only(doc, base, original, source)

    def test_non_target_stream_change_rejects_the_save(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        target = next(block for block in bridge.edit_contents(doc, base) if block["text"] == "Body line A")
        changes = [{"id": target["id"], "text": "Body line Z"}]
        write_text = legacy_ppt.patch_stream

        def corrupt_pictures(data, patches):
            updated, touched = write_text(data, patches)
            output = io.BytesIO(updated)
            with olefile.OleFileIO(output, write_mode=True) as container:
                pictures = container.openstream("Pictures").read()
                container.write_stream("Pictures", b"X" + pictures[1:])
            return output.getvalue(), touched

        with patch.object(legacy_ppt, "patch_stream", side_effect=corrupt_pictures):
            with self.assertRaisesRegex(ValueError, "보존 검사가 실패"):
                bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT 직접 저장")
        self.assert_original_only(doc, base, original, source)
        for guard in self.converter_guards:
            guard.assert_not_called()

    def test_failed_version_insert_rolls_back_the_native_edit(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(write=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
            db.execute("""
                CREATE TRIGGER reject_ppt_version AFTER INSERT ON versions
                BEGIN
                    SELECT RAISE(ABORT, 'synthetic version insert failure');
                END
            """)
        target = next(block for block in bridge.edit_contents(doc, base) if block["text"] == "Body line A")
        changes = [{"id": target["id"], "text": "Body line Z"}]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic version insert failure"):
            bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT 직접 저장")
        self.assert_original_only(doc, base, original, source)

    def test_native_write_failure_does_not_try_conversion_or_save_a_version(self):
        source = deck()
        original = self.case / "synthetic.ppt"
        original.write_bytes(source)
        doc = bridge.register(str(original), "Synthetic PPT")
        with store.database(readonly=True) as db:
            base = store.find_branch(db, doc, "main")["head_id"]
        changes = [{"id": NATIVE + 100002, "text": "Body line Z"}]
        with patch.object(legacy_ppt, "patch_stream", side_effect=OSError("synthetic write failure")):
            with self.assertRaisesRegex(ValueError, "저장본을 만들 수 없어"):
                bridge.edit(doc, "main", base, {"operation": "edit_blocks", "changes": changes}, "PPT 직접 저장")
        self.assert_original_only(doc, base, original, source)
        for guard in self.converter_guards:
            guard.assert_not_called()

    def assert_original_only(self, doc, base, original, source):
        with store.database(readonly=True) as db:
            rows = db.execute("SELECT id, sha256 FROM versions WHERE document_id = ?", (doc,)).fetchall()
            self.assertEqual(store.find_branch(db, doc, "main")["head_id"], base)
            self.assertEqual(store.find_document(db, doc)["current_id"], base)
            self.assertEqual(store.find_version(db, doc, base, "content")["content"], source)
        self.assertEqual([(row["id"], row["sha256"]) for row in rows], [(base, hashlib.sha256(source).hexdigest())])
        self.assertEqual(store.storage_stats()["objects"], 1)
        self.assertEqual(original.read_bytes(), source)


if __name__ == "__main__":
    unittest.main()
