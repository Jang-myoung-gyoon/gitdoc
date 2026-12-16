"""Exercise the desktop comparison request with two stored Word 97 DOC originals."""

import io
import json
import os
import unittest
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop import bridge
from gitdoc.bootstrap import register_document, save_proposal
import store
from test_legacy_slides import compound_file


def synthetic_doc(paragraphs, *, damaged=False):
    body = ("\r".join(paragraphs) + "\r").encode("utf-16-le")
    word = bytearray(4096)
    pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    pack_into("<II", word, 24, 1024, 1024 + len(body))
    pack_into("<H", word, 32, 14)  # FibRgW word count
    pack_into("<H", word, 62, 22)  # FibRgLw count
    pack_into("<I", word, 64, len(word))
    pack_into("<I", word, 76, len(body) // 2)  # Main story character count
    pack_into("<H", word, 152, 93)  # FibRgFcLcb count
    plc = pack("<IIHIH", 0, len(body) // 2, 0, 1024, 0)
    clx = pack("<BI", 0xFF if damaged else 0x02, len(plc)) + plc
    pack_into("<II", word, 154 + 33 * 8, 0, len(clx))  # fcClx/lcbClx
    word[1024:1024 + len(body)] = body
    return compound_file({"0Table": clx, "WordDocument": bytes(word)})


class DocBodyComparisonTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(store, "DATABASE", folder / "comparison.sqlite3"))
        self.enterContext(patch.dict(os.environ, {"GITDOC_VERSION_READER": "python"}))
        for boundary in ("desktop.bridge.inspect_preview", "desktop.bridge.read_comparison_version", "subprocess.Popen"):
            blocked = self.enterContext(patch(boundary, side_effect=AssertionError(f"Unexpected call to {boundary}")))
            self.addCleanup(blocked.assert_not_called)
        store.initialize()

    def compare(self, *sources):
        def upload(name, data):
            # Simulate versions saved by the old converter-based extraction path.
            return name, "doc", len(data), sha256(data).hexdigest(), "", "Stale cached extraction", data

        doc, base = register_document("Synthetic DOC", upload("base.doc", sources[0]))
        target = save_proposal(doc, "main", base, upload("target.doc", sources[1]), "Synthetic revision")
        ids = [base, target]
        originals = [bridge.content(doc, version) for version in ids]
        self.assertEqual(originals, list(sources))
        labels = [row["version_label"] for row in bridge.versions(doc, ids)]
        request = {"op": "view", "params": {"doc": doc, "ids": ids}}
        with (
            io.TextIOWrapper(io.BytesIO(json.dumps(request).encode() + b"\n")) as stdin,
            io.TextIOWrapper(io.BytesIO()) as stdout,
        ):
            with patch("sys.stdin", stdin), patch("sys.stdout", stdout):
                bridge.main()
            response = json.loads(stdout.buffer.getvalue())
        self.assertEqual([bridge.content(doc, version) for version in ids], originals)
        self.assertNotIn("error", response)
        return response["result"], labels

    def test_doc_compare_one_changed_paragraph(self):
        before, after = ["시작", "검토 중", "끝"], ["시작", "검토 완료", "끝"]
        with patch.object(bridge, "paragraph_diff", wraps=bridge.paragraph_diff) as compare_paragraphs:
            result, _ = self.compare(synthetic_doc(before), synthetic_doc(after))
        compare_paragraphs.assert_called_once_with(before, after, limit=450)
        self.assertEqual(result["diff"].splitlines(), [
            "@@ -1,3 +1,3 @@", " 시작", "-검토 중", "+검토 완료", " 끝",
        ])
        self.assertTrue(result["doc_comparison"])
        self.assertTrue(result["text_only"])
        self.assertNotIn("odt_comparison", result)
        self.assertEqual(result["pages"], 0)
        self.assertEqual(result["diff_faults"], [])

    def test_doc_compare_one_change_among_repeated_paragraphs(self):
        before = ["공통 문단"] * 201
        after = before.copy()
        after[100] = "검토 완료"
        result, _ = self.compare(synthetic_doc(before), synthetic_doc(after))
        self.assertEqual(result["diff"].splitlines(), [
            "@@ -99,5 +99,5 @@", " 공통 문단", " 공통 문단", "-공통 문단", "+검토 완료", " 공통 문단", " 공통 문단",
        ])
        self.assertEqual(result["diff_faults"], [])

    def test_doc_compare_unextractable_side(self):
        good = synthetic_doc(["시작", "검토 중", "끝"])
        damaged = synthetic_doc(["시작", "검토 완료", "끝"], damaged=True)
        another_damaged = synthetic_doc(["다른 손상본"], damaged=True)
        for sources, failed in (((damaged, good), (0,)), ((good, damaged), (1,)),
                                ((damaged, another_damaged), (0, 1))):
            with self.subTest(failed=failed):
                result, labels = self.compare(*sources)
                self.assertEqual(result["diff"], "")
                self.assertTrue(result["text_only"])
                self.assertEqual(result["diff_faults"], [
                    f"{('기준본', '비교본')[side]} · {labels[side]} · 이 바이너리 DOC의 본문을 읽을 수 없습니다."
                    for side in failed
                ])

    def test_doc_compare_valid_empty_body(self):
        result, _ = self.compare(synthetic_doc([]), synthetic_doc(["새 문단"]))
        self.assertEqual(result["diff"].splitlines(), ["@@ -0,0 +1 @@", "+새 문단"])
        self.assertEqual(result["diff_faults"], [])

    def test_doc_print_layout_keeps_page_toggle_without_body_text(self):
        good = synthetic_doc(["시작", "검토 중", "끝"])
        doc, base = register_document("Synthetic DOC", (
            "base.doc", "doc", len(good), sha256(good).hexdigest(), "", "Stale cached extraction", good))
        with (
            patch.object(bridge, "doc_body_lines", side_effect=AssertionError("print layout reads pages")),
            patch.object(bridge, "inspect_preview", return_value=(1, None, None, 1.0, None)),
            patch.object(bridge, "comparison_pages", return_value=([], [])),
            patch.object(bridge, "footer_regions", return_value=[]),
            patch.object(bridge, "reused_pages", return_value=[]),
        ):
            result = bridge.view(doc, [base, base], mode="pages")
        self.assertTrue(result["doc_comparison"])
        self.assertNotIn("text_only", result)
        self.assertEqual(result["diff"], "")
