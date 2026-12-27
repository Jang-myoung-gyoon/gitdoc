"""Synthetic binary PPT decks opened and compared without an external converter."""

import hashlib
import math
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import preview
import store
from qa.engine_contracts.document_repository import document_repository
from desktop import bridge
from extract import comparison_text, extract_for_version, matches_format
from legacy_slides import read_slides

ENDOFCHAIN, FREESECT, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
SECTOR = 512


def compound_file(streams):
    """Write a version 3 compound file whose streams all live in regular sectors."""
    fat, body, starts = [], b"", {}
    for name, payload in streams.items():
        payload = payload.ljust(4096, b"\0")
        payload += bytes(-len(payload) % SECTOR)
        count = len(payload) // SECTOR
        starts[name] = (len(fat), len(payload))
        fat.extend(range(len(fat) + 1, len(fat) + count))
        fat.append(ENDOFCHAIN)
        body += payload

    def entry(name, kind, *, right=NOSTREAM, child=NOSTREAM, start=ENDOFCHAIN, size=0):
        encoded = (name + "\0").encode("utf-16-le") if name else b""
        return (encoded.ljust(64, b"\0") + struct.pack("<HBBIII", len(encoded), kind, 1, NOSTREAM, right, child)
                + bytes(36) + struct.pack("<IQ", start, size))

    names = list(streams)
    entries = [entry("Root Entry", 5, child=1)]
    for index, name in enumerate(names, 1):
        start, size = starts[name]
        entries.append(entry(name, 2, right=index + 1 if index < len(names) else NOSTREAM,
                             start=start, size=size))
    while len(entries) % 4:
        entries.append(entry("", 0, start=0))
    directory = b"".join(entries)
    dir_start = len(fat)
    dir_count = len(directory) // SECTOR
    fat.extend(range(dir_start + 1, dir_start + dir_count))
    fat.append(ENDOFCHAIN)
    fat_count = math.ceil((len(fat) + 1) / 128)
    fat_start = len(fat)
    fat.extend([FATSECT] * fat_count)
    fat.extend([FREESECT] * (fat_count * 128 - len(fat)))
    header = bytes.fromhex("D0CF11E0A1B11AE1") + bytes(16) + struct.pack(
        "<HHHHH6sIIIIIIIII", 0x3E, 3, 0xFFFE, 9, 6, bytes(6), 0, fat_count, dir_start, 0, 4096,
        ENDOFCHAIN, 0, ENDOFCHAIN, 0)
    header += struct.pack("<109I", *([fat_start + i for i in range(fat_count)] + [FREESECT] * (109 - fat_count)))
    return header + body + directory + struct.pack(f"<{len(fat)}I", *fat)


def record(kind, body=b"", *, version=0, instance=0):
    return struct.pack("<HHI", version | instance << 4, kind, len(body)) + body


def container(kind, *items, instance=0):
    return record(kind, b"".join(items), version=0xF, instance=instance)


def chars(text):
    return record(0x0FA0, text.encode("utf-16-le"))


def ascii_text(text):
    return record(0x0FA8, text.encode("latin-1"))


def textbox(*items):
    return container(0xF004, container(0xF00D, *items))


def deck(slides, *, token=0xE391C05F):
    """slides: (slide_id, hidden, outline_atoms, drawing_atoms_per_shape) in display order."""
    slide_parts = []
    for _, hidden, _, shapes in slides:
        info = record(0x03F9, struct.pack("<iIBBHB3x", 0, 0, 0, 0, 0x4 if hidden else 0, 0))
        drawing = container(0x040C, container(0xF002, container(0xF003, *(textbox(*shape) for shape in shapes))))
        slide_parts.append(container(0x03EE, record(0x03EF, bytes(24), version=2), info, drawing))
    listing = []
    for index, (slide_id, _, outline, _) in enumerate(slides):
        listing.append(record(0x03F3, struct.pack("<IIiII", index + 2, 0, len(outline), slide_id, 0)))
        for atom in outline:
            listing.extend([record(0x0F9F, struct.pack("<I", 0)), atom])
    document = container(0x03E8, record(0x03E9, bytes(40), version=1), container(0x0FF0, *listing))
    offsets, stream = [], b""
    for part in (document, *slide_parts):
        offsets.append(len(stream))
        stream += part
    persist_offset = len(stream)
    stream += record(0x1772, struct.pack(f"<I{len(offsets)}I", 1 | len(offsets) << 20, *offsets))
    edit_offset = len(stream)
    stream += record(0x0FF5, struct.pack("<IHBBIIIIHH", 0, 0, 0, 3, 0, persist_offset, 1, len(offsets) + 1, 1, 0))
    user = b"QA"
    current = record(0x0FF6, struct.pack("<IIIHHBBH", 0x14, token, edit_offset, len(user), 0x03F4, 3, 0, 0)
                     + user + struct.pack("<I", 8))
    return compound_file({"Current User": current, "PowerPoint Document": stream})


def outline_ref(index):
    return record(0x0F9E, struct.pack("<i", index))


# Version 1: opening, hidden appendix, closing. The closing slide uses the older
# layout that keeps its title only in the slide list (no outline reference).
VERSION_1 = [
    (256, False, [chars("합성 첫 장")], [[outline_ref(0)], [chars("Agenda")]]),
    (257, True, [ascii_text("Hidden appendix")], [[outline_ref(0)], [ascii_text("Draft note")]]),
    (258, False, [ascii_text("Closing")], []),
]
# Version 2: the hidden appendix moves to the end and changes text; closing is hidden.
VERSION_2 = [
    (256, False, [chars("합성 첫 장")], [[outline_ref(0)], [chars("Agenda")]]),
    (258, True, [ascii_text("Closing")], []),
    (257, True, [ascii_text("Hidden appendix")], [[outline_ref(0)], [ascii_text("Final note")]]),
]
EXTRACTED_1 = "\n".join([
    "[슬라이드 1 · ID 256]", "합성 첫 장", "Agenda",
    "[슬라이드 2 · ID 257 · 숨김]", "Hidden appendix", "Draft note",
    "[슬라이드 3 · ID 258]", "Closing",
])
EXTRACTED_2 = "\n".join([
    "[슬라이드 1 · ID 256]", "합성 첫 장", "Agenda",
    "[슬라이드 2 · ID 258 · 숨김]", "Closing",
    "[슬라이드 3 · ID 257 · 숨김]", "Hidden appendix", "Final note",
])


class LegacySlideTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        for module, name, value in (
            (store, "DATABASE", self.folder / "synthetic.sqlite3"),
            (preview, "CACHE", self.folder / "preview"),
        ):
            override = patch.object(module, name, value)
            override.start()
            self.addCleanup(override.stop)
        self.converters = []
        for name in ("executable", "run_converter", "run_office_converter", "convert"):
            guard = patch.object(preview, name, side_effect=preview.PreviewError("converter unavailable"))
            self.converters.append(guard.start())
            self.addCleanup(guard.stop)
        rendered = patch.object(bridge, "inspect_preview", side_effect=AssertionError("preview rendered"))
        self.render = rendered.start()
        self.addCleanup(rendered.stop)
        self.enterContext(document_repository())
        store.set_desktop_review(False)

    def assert_no_converter(self):
        for guard in self.converters:
            guard.assert_not_called()
        self.render.assert_not_called()

    def write(self, name, data):
        path = self.folder / name
        path.write_bytes(data)
        return path

    def test_parser_reads_text_order_and_hidden_state(self):
        slides = read_slides(deck(VERSION_2))
        self.assertEqual([(slide.slide_id, slide.hidden, slide.lines) for slide in slides], [
            (256, False, ("합성 첫 장", "Agenda")),
            (258, True, ("Closing",)),
            (257, True, ("Hidden appendix", "Final note")),
        ])

    def test_supported_extraction_uses_slide_records_without_converter(self):
        for data, expected in ((deck(VERSION_1), EXTRACTED_1), (deck(VERSION_2), EXTRACTED_2)):
            self.assertTrue(matches_format("ppt", data))
            self.assertEqual(extract_for_version("ppt", data), (expected, ""))
        self.assert_no_converter()

    def test_comparison_aligns_moved_hidden_slide_by_id(self):
        left = comparison_text({"extension": "ppt", "extracted": EXTRACTED_1})
        right = comparison_text({"extension": "ppt", "extracted": EXTRACTED_2})
        self.assertEqual(right.splitlines(), [
            "슬라이드 표시 순서: ID 256 → ID 258 → ID 257",
            "[슬라이드 ID 256]", "합성 첫 장", "Agenda",
            "[슬라이드 ID 257 · 숨김]", "Hidden appendix", "Final note",
            "[슬라이드 ID 258 · 숨김]", "Closing",
        ])
        changes = [line for line in store.text_diff(left, right)[0] if line[:1] in ("+", "-")]
        # Only the order line, the edited note and the hidden flag change; no slide is re-added.
        self.assertEqual(changes, [
            "-슬라이드 표시 순서: ID 256 → ID 257 → ID 258",
            "+슬라이드 표시 순서: ID 256 → ID 258 → ID 257",
            "-Draft note", "-[슬라이드 ID 258]",
            "+Final note", "+[슬라이드 ID 258 · 숨김]",
        ])
        # Converter output without slide IDs keeps the existing comparison text.
        self.assertEqual(comparison_text({"extension": "ppt", "extracted": "[슬라이드 1]\n제목"}),
                         "[슬라이드 1]\n제목")

    def test_desktop_view_opens_and_compares_two_versions(self):
        first = self.write("synthetic-v1.ppt", deck(VERSION_1))
        second = self.write("synthetic-v2.ppt", deck(VERSION_2))
        doc = bridge.register(str(first), "Synthetic PPT")
        base = bridge.detail(doc, "main")["branch"]["head_id"]
        head = bridge.submit(doc, "main", base, str(second), "Synthetic slide changes")["id"]

        single = bridge.view(doc, [base])
        self.assertEqual(single["pages"], 0)
        self.assertEqual(single["slides"], [[
            {"number": 1, "id": 256, "hidden": False, "text": "합성 첫 장\nAgenda"},
            {"number": 2, "id": 257, "hidden": True, "text": "Hidden appendix\nDraft note"},
            {"number": 3, "id": 258, "hidden": False, "text": "Closing"},
        ]])

        compared = bridge.view(doc, [base, head])
        self.assertEqual(compared["counts"], [3, 3])
        self.assertEqual([[(s["id"], s["hidden"]) for s in side] for side in compared["slides"]],
                         [[(256, False), (257, True), (258, False)], [(256, False), (258, True), (257, True)]])
        self.assertEqual(compared["slide_pairs"], [
            {"left": 1, "right": 1, "changed": False},
            {"left": 3, "right": 2, "changed": True},
            {"left": 2, "right": 3, "changed": True},
        ])
        diff = compared["diff"].splitlines()
        for line in ("-Draft note", "+Final note", "+[슬라이드 ID 258 · 숨김]"):
            self.assertIn(line, diff)
        self.assertNotIn("-Closing", diff)
        self.assertNotIn("+Hidden appendix", diff)
        self.assertEqual(compared["faults"], [])
        self.assert_no_converter()

    def test_unsupported_deck_keeps_existing_path_and_original(self):
        # An unknown CurrentUser token (as in encrypted decks) is outside the direct reader.
        data = deck(VERSION_1, token=0xF3D1C4DF)
        path = self.write("unsupported.ppt", data)
        digest = hashlib.sha256(data).hexdigest()
        self.assertIsNone(read_slides(data))
        doc = bridge.register(str(path), "Unsupported PPT")
        base = bridge.detail(doc, "main")["branch"]["head_id"]
        self.converters[0].assert_called()
        record = bridge.versions(doc, [base], text=True)[0]
        self.assertEqual((record["extracted"], record["extraction_note"]),("", "텍스트를 추출할 수 없습니다. 원본을 확인하세요."))
        self.assertEqual(hashlib.sha256(bridge.content(doc, base)).hexdigest(), digest)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertIsNone(bridge.legacy_slide_decks(doc, [record]))

    def test_damaged_or_foreign_input_is_not_supported(self):
        data = deck(VERSION_1)
        self.assertIsNone(read_slides(data[:2048]))
        self.assertIsNone(read_slides(b"not a deck"))
        self.assertIsNone(read_slides(compound_file({"WordDocument": b"\0" * 16})))


if __name__ == "__main__":
    unittest.main()
