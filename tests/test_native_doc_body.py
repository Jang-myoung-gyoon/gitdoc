"""Exercise native DOC save and reopen using an isolated desktop repository."""

from hashlib import sha256
import io
import json
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import bridge
from gitdoc.adapters.documents import native_doc_body
import store


PARAGRAPHS = ["First binary DOC paragraph", "둘째 ALPHA 문단", "Final binary DOC paragraph"]


def synthetic_doc(paragraphs):
    """A Word 97 FIB and a single UTF-16 piece in an OLE v3 container."""
    body = ("\r".join(paragraphs) + "\r").encode("utf-16le")
    word = bytearray(4096)
    pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    pack_into("<H", word, 12, 0x00BF)
    pack_into("<II", word, 24, 1024, 1024 + len(body))
    pack_into("<H", word, 32, 14)   # FibRgW length
    pack_into("<H", word, 62, 22)   # FibRgLw length
    pack_into("<I", word, 64, len(word))
    pack_into("<I", word, 76, len(body) // 2)  # ccpText
    pack_into("<H", word, 152, 93)  # FibRgFcLcb length
    piece_table = pack("<BIIIHIH", 2, 16, 0, len(body) // 2, 0, 1024, 0)
    pack_into("<II", word, 154 + 33 * 8, 0, len(piece_table))  # fcClx/lcbClx
    word[1024:1024 + len(body)] = body

    free, end, fat_sector = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
    header = bytearray(512)
    header[:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    pack_into("<5H", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    pack_into("<9I", header, 40, 0, 1, 1, 0, 4096, end, 0, end, 0)
    pack_into("<109I", header, 76, 0, *([free] * 108))
    entries = bytearray(512)
    for index, (name, kind, left, child, start, size) in enumerate((
        ("Root Entry", 5, free, 1, end, 0),
        ("WordDocument", 2, 2, free, 2, 4096),
        ("0Table", 2, free, free, 10, 4096),
    )):
        offset = index * 128
        name = (name + "\0").encode("utf-16le")
        entries[offset:offset + len(name)] = name
        pack_into("<HBB3I", entries, offset + 64, len(name), kind, 1, left, free, child)
        pack_into("<IQ", entries, offset + 116, start, size)
    allocation = [fat_sector, end, *range(3, 10), end, *range(11, 18), end]
    fat = pack("<128I", *allocation, *([free] * (128 - len(allocation))))
    return bytes(header) + fat + entries + word + piece_table.ljust(4096, b"\0")


BODY = "\n".join(PARAGRAPHS)
EDITED = BODY.replace("ALPHA", "OMEGA")
# The fixture has a regular, contiguous WordDocument stream starting in sector 2.
WORD = 3 * 512
BODY_OFFSET = WORD + 1024
EDIT_BYTE = BODY_OFFSET + 2 * BODY.index("ALPHA")
FIB_PAIRS = WORD + 154


class NativeDocBodyTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.folder = Path(directory)
        self.enterContext(patch.object(store, "DATABASE", self.folder / "writer.sqlite3"))
        self.enterContext(patch.dict("os.environ", {"DOCVERS_NATIVE_DOC_SAVE_QA": "1"}))
        self.converters = [
            self.enterContext(patch(f"{module}.run_office_converter",
                                    side_effect=AssertionError("Unexpected Office conversion")))
            for module in ("preview", "gitdoc.adapters.documents.conversion")
        ]
        self.process = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected process")))
        store.initialize()

    def tearDown(self):
        for converter in self.converters:
            converter.assert_not_called()
        self.process.assert_not_called()

    def register(self, source):
        path = self.folder / "synthetic.doc"
        path.write_bytes(source)
        doc = bridge.register(str(path), "Synthetic DOC")
        base = bridge.detail(doc)["branch"]["head_id"]
        return path, doc, base

    def request(self, op, **params):
        line = json.dumps({"op": op, "params": params}).encode("utf-8") + b"\n"
        with (
            io.TextIOWrapper(io.BytesIO(line)) as stdin,
            io.TextIOWrapper(io.BytesIO()) as stdout,
            patch("sys.stdin", stdin),
            patch("sys.stdout", stdout),
        ):
            bridge.main()
            reply = json.loads(stdout.buffer.getvalue())
        self.assertNotIn("error", reply, reply)
        return reply["result"]

    def test_binary_round_trip_keeps_structure_neighbors_and_previous_version(self):
        source = synthetic_doc(PARAGRAPHS)
        path, doc, base = self.register(source)
        digest = sha256(source).hexdigest()
        with (
            patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")),
            patch.object(bridge, "read_comparison_version", side_effect=AssertionError("Unexpected cached text")),
        ):
            original = self.request("view", doc=doc, ids=[base])
            self.assertTrue(original["doc_body_editable"])
            self.assertEqual(original["doc_body"], BODY)
            new_id = self.request("doc_body_save", doc=doc, branch="main", base=base, body=EDITED)["id"]
            self.assertEqual(self.request("view", doc=doc, ids=[base])["doc_body"], BODY)
            self.assertEqual(self.request("view", doc=doc, ids=[new_id])["doc_body"], EDITED)
            comparison = self.request("view", doc=doc, ids=[base, new_id])
            self.assertTrue(comparison["doc_comparison"])
            self.assertTrue(comparison["text_only"])
            self.assertEqual(comparison["pages"], 0)
            self.assertNotIn("doc_body_editable", comparison)
            self.assertEqual(comparison["diff_faults"], [])
            self.assertEqual(comparison["diff"].splitlines(), [
                "@@ -1,3 +1,3 @@", f" {PARAGRAPHS[0]}", "-둘째 ALPHA 문단", "+둘째 OMEGA 문단", f" {PARAGRAPHS[2]}",
            ])
        self.assertNotEqual(base, new_id)
        self.assertEqual(bridge.detail(doc)["branch"]["head_id"], new_id)
        self.assertEqual(bridge.versions(doc, [new_id], text=True)[0]["extracted"], EDITED)
        updated = bridge.content(doc, new_id)
        self.assertEqual(updated, source[:EDIT_BYTE] + "OMEGA".encode("utf-16le") + source[EDIT_BYTE + 10:])
        export = self.folder / "exported.doc"
        bridge.save_file(doc, new_id, str(export), "doc")
        self.assertEqual(export.read_bytes(), updated)
        self.assertEqual(sha256(bridge.content(doc, base)).hexdigest(), digest)
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)
        with self.assertRaisesRegex(ValueError, "확정본이 변경"):
            bridge.save_doc_body(doc, "main", base, EDITED)

    def test_invalid_edits_and_disabled_gate_do_not_create_versions(self):
        _, doc, base = self.register(synthetic_doc(PARAGRAPHS))
        for body in (BODY, BODY + "!", BODY.replace("First", "Other").replace("ALPHA", "OMEGA"),
                     BODY.replace("둘째", "첫째"), BODY.replace("ALPHA", "AL HA"),
                     BODY.replace("\n", " ")):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "같은 길이"):
                bridge.save_doc_body(doc, "main", base, body)
        with patch.dict("os.environ", {"DOCVERS_NATIVE_DOC_SAVE_QA": "0"}):
            self.assertFalse(native_doc_body.qa_enabled())
            with self.assertRaisesRegex(ValueError, "설치본 검증"):
                bridge.save_doc_body(doc, "main", base, EDITED)
        self.assertEqual([row["id"] for row in bridge.detail(doc)["versions"]], [base])

    def test_review_form_and_structural_inputs_are_read_only(self):
        for description, offset, value in (
            ("annotation story", WORD + 92, 1),
            ("character exception index", FIB_PAIRS + 12 * 8 + 4, 1),
            ("body field table", FIB_PAIRS + 16 * 8 + 4, 1),
            ("document properties and review settings", FIB_PAIRS + 31 * 8 + 4, 1),
            ("write restriction", WORD + 10, 0x0800),
        ):
            with self.subTest(description=description):
                source = bytearray(synthetic_doc(PARAGRAPHS))
                pack_into("<H", source, offset, value)
                source = bytes(source)
                _, doc, base = self.register(source)
                self.assertFalse(bridge.view(doc, [base]).get("doc_body_editable"))
                with self.assertRaises(ValueError):
                    bridge.save_doc_body(doc, "main", base, EDITED)
                self.assertEqual([row["id"] for row in bridge.detail(doc)["versions"]], [base])
                self.assertEqual(bridge.content(doc, base), source)
        for with_review in (False, True):
            with self.subTest(with_review=with_review):
                field = bytearray(synthetic_doc(["First\x13FORMTEXT\x14Value\x15", *PARAGRAPHS[1:]]))
                if with_review:
                    pack_into("<I", field, WORD + 92, 1)
                source = bytes(field)
                _, doc, base = self.register(source)
                view = bridge.view(doc, [base])
                self.assertFalse(view.get("doc_body_editable"))
                body = "\n".join(["FirstValue", *PARAGRAPHS[1:]])
                if not with_review:
                    self.assertEqual(view["doc_body"], body)
                with self.assertRaisesRegex(ValueError, "단일 UTF-16 본문"):
                    bridge.save_doc_body(doc, "main", base, body.replace("stVa", "zzXX"))
                self.assertEqual([row["id"] for row in bridge.detail(doc)["versions"]], [base])
                self.assertEqual(bridge.content(doc, base), source)

    def test_substitution_crosses_a_storage_sector_without_changing_other_bytes(self):
        first = "X" * 254
        original = synthetic_doc([first, "ALPHA"])
        edited = native_doc_body.replace(original, first + "\nOMEGA")
        offset = BODY_OFFSET + 2 * (len(first) + 1)
        self.assertEqual(offset % 512, 510)
        self.assertEqual(edited, original[:offset] + "OMEGA".encode("utf-16le") + original[offset + 10:])

    def test_readable_body_in_a_shared_directory_sector_cannot_be_saved(self):
        source = bytearray(synthetic_doc(["ALPHA"]))
        encoded = "ALPHA\r".encode("utf-16le")
        # Append the last WordDocument sector to the directory chain. The body
        # remains readable because it lands within an unused directory entry.
        start = 7 * 512 + 68
        pack_into("<I", source, 512 + 4, 9)
        pack_into("<II", source, WORD + 24, start, start + len(encoded))
        pack_into("<I", source, WORD + 4096 + 15, start)
        source[BODY_OFFSET:BODY_OFFSET + len(encoded)] = bytes(len(encoded))
        source[WORD + start:WORD + start + len(encoded)] = encoded
        source = bytes(source)
        path, doc, base = self.register(source)
        view = self.request("view", doc=doc, ids=[base])
        self.assertEqual(view["doc_body"], "ALPHA")
        self.assertFalse(view["doc_body_editable"])
        with self.assertRaisesRegex(ValueError, native_doc_body.UNSUPPORTED):
            bridge.save_doc_body(doc, "main", base, "OMEGA")
        self.assertEqual([row["id"] for row in bridge.detail(doc)["versions"]], [base])
        self.assertEqual(bridge.content(doc, base), source)
        self.assertEqual(path.read_bytes(), source)

    def test_workspace_review_saves_pending_and_allows_reopening_the_draft(self):
        _, doc, base = self.register(synthetic_doc(PARAGRAPHS))
        bridge.set_desktop_review(True)
        saved = bridge.save_doc_body(doc, "main", base, EDITED)
        self.assertEqual(saved["status"], "pending")
        self.assertEqual(bridge.detail(doc)["branch"]["head_id"], base)
        self.assertEqual(bridge.view(doc, [saved["id"]])["doc_body"], EDITED)
        self.assertEqual(bridge.view(doc, [base])["doc_body"], BODY)
