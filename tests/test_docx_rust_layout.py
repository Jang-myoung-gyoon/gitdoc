"""Synthetic database and raster evidence for the default Rust DOCX canvas."""

import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops

import preview
import store
from blank_documents import blank_bytes
from desktop import bridge, docx_layout
from desktop.document_objects import word_table
from editing import WORD_PART
from page_text import embedded_text
from test_office_docm_editing import W, members, pack, xml

ABOVE = "Protected 위 012"
TARGET = "작업 Target 123"
EDITED = "작업 Edited 123"
BELOW = "Protected 아래 987"
PAGE = ('<w:pgSz w:w="12240" w:h="15840"/>'
        '<w:pgMar w:top="1000" w:right="1100" w:bottom="900" w:left="1200"/>')
PARAGRAPH = ('<w:pPr><w:spacing w:line="520" w:lineRule="exact"/>'
             '<w:jc w:val="left"/></w:pPr>')
FONT = '<w:rFonts w:ascii="NanumMyeongjo" w:hAnsi="NanumMyeongjo" w:eastAsia="NanumMyeongjo"/>'


def fixture(*, table=False, short=False, extra=""):
    def para(text, props=""):
        return f"<w:p>{PARAGRAPH}<w:r><w:rPr>{FONT}{props}</w:rPr><w:t>{text}</w:t></w:r></w:p>"

    parts = members(blank_bytes("docx"))
    source = para(ABOVE, '<w:sz w:val="26"/><w:b/><w:color w:val="215A83"/>')
    source += (f'<w:p>{PARAGRAPH}<w:r><w:rPr>{FONT}<w:i/><w:u w:val="single"/>'
               '<w:color w:val="8C2020"/></w:rPr><w:t xml:space="preserve">작업 </w:t></w:r>'
               f'<w:r><w:rPr>{FONT}<w:sz w:val="24"/></w:rPr><w:t>Target 123</w:t></w:r></w:p>')
    source += para(BELOW, '<w:sz w:val="26"/><w:i/><w:u w:val="single"/>')
    if table:
        from lxml import etree
        source += etree.tostring(word_table(1, 1), encoding="unicode")
    page = PAGE.replace('w:h="15840"', 'w:h="3150"') if short else PAGE
    parts[WORD_PART] = xml("document", f"<w:body>{source}{extra}<w:sectPr>{page}</w:sectPr></w:body>")
    return pack(parts)


def canvas_item(frame, text):
    return next(item for item in frame["objects"] if item["text"] == text)


def independent_body(data):
    root = ET.fromstring(members(data)[WORD_PART])
    return root.find(W + "body")


def version(doc, identity):
    with store.database(readonly=True) as db:
        return bridge.item(db, doc, identity, "content, filename, extension")


class EligibilityTests(unittest.TestCase):
    def test_accepts_mixed_plain_body_and_rejects_unhandled_layout(self):
        model, items = docx_layout.model(fixture())
        self.assertEqual([item["text"] for item in items], [ABOVE, TARGET, BELOW])
        self.assertEqual(model["margins"], [60, 50, 55, 45])
        self.assertEqual(model["paragraphs"][0]["line"], 26)
        self.assertEqual(model["paragraphs"][1]["runs"][0]["color"], (140, 32, 32))
        for data in (fixture(table=True), fixture(extra="<w:p><w:r><w:tab/></w:r></w:p>"),
                     fixture(extra='<w:p><w:ins w:id="42"><w:r><w:t>x</w:t></w:r></w:ins></w:p>'),
                     fixture(extra='<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr></w:p>')):
            with self.subTest(data=len(data)), self.assertRaises(docx_layout.UnsupportedDocx):
                docx_layout.model(data)


@unittest.skipUnless(preview.docx_layout_worker(), "Build the Rust helper for DOCX rendering checks")
class RustRoundTripTests(unittest.TestCase):
    def setUp(self):
        root = os.environ.get("GITDOC_DOCX_RUST_EVIDENCE")
        if root:
            Path(root).mkdir(parents=True, exist_ok=True)
            self.root = Path(tempfile.mkdtemp(dir=root, prefix="docx-layout-"))
        else:
            self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="docx-layout-")))
        self.cache = self.root / "previews"
        self.cache.mkdir()
        self.enterContext(patch.object(preview, "CACHE", self.cache))
        self.enterContext(patch.object(bridge, "CACHE", self.cache))
        self.enterContext(patch.object(store, "DATABASE", self.root / "synthetic.sqlite3"))
        store.initialize()
        store.set_desktop_review(False)
        sentinel = self.root / ("soffice.cmd" if os.name == "nt" else "soffice")
        self.sentinel_log = self.root / "soffice.log"
        if os.name == "nt":
            sentinel.write_text(f'@echo called>>"{self.sentinel_log}"\n@exit /b 67\n', encoding="utf-8")
        else:
            import shlex
            sentinel.write_text(f"#!/bin/sh\nprintf 'called\\n' >> {shlex.quote(str(self.sentinel_log))}\nexit 67\n")
            sentinel.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {"DOCVERS_SOFFICE": str(sentinel)}))
        self.canvas = bridge.CanvasSession()
        self.addCleanup(self.canvas.close)
        self.timings = []
        self.calls = []
        run = subprocess.run

        def observe(args, *positional, **kwargs):
            paths = list(map(str, args))
            if str(sentinel) in paths:
                self.calls.append("soffice")
                # A deliberate failure sentinel in a local test process. macOS
                # CI and local agents can already be inside a seatbelt sandbox.
                paths = paths[paths.index(str(sentinel)):]
                if os.name == "nt":
                    paths = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(sentinel)]
            elif "--layout-docx" in paths:
                self.calls.append("rust-layout")
            return run(paths, *positional, **kwargs)

        self.enterContext(patch.object(subprocess, "run", observe))
        preview.conversion_log(clear=True)
        self.addCleanup(preview.conversion_log, clear=True)

    def register(self, name, data):
        source = self.root / name
        source.write_bytes(data)
        doc = bridge.register(source, "Synthetic DOCX layout")
        base = bridge.detail(doc, "main")["branch"]["head_id"]
        return doc, base

    def frame(self, stage, action, *args, **kwargs):
        started = time.perf_counter()
        result = action(*args, **kwargs)
        self.timings.append([stage, (time.perf_counter() - started) * 1000])
        self.assertEqual(result["docx_layout_backend"], "rust")
        png = self.root / (stage + ".png")
        with Image.open(result["image"]) as img:
            img.convert("RGB").save(png)
        with Image.open(png) as image:
            return result, image.copy()

    def assert_neighbors(self, original, stage, names=(ABOVE, BELOW)):
        before, image_before = original
        after, image_after = stage
        self.assertEqual(image_before.size, image_after.size)
        difference = ImageChops.difference(image_before, image_after)
        for text in names:
            old = canvas_item(before, text)
            new = canvas_item(after, text)
            self.assertEqual(old["word_rows"], new["word_rows"])
            self.assertEqual(old["glyph_boxes"], new["glyph_boxes"])
            l, t, r, b = old["ink"]
            width, height = difference.size
            bounds = (max(0, math.floor(l * width) - 4), math.floor(t * height),
                      min(width, math.ceil(r * width) + 4), math.ceil(b * height))
            self.assertIsNone(difference.crop(bounds).getbbox())
        return difference

    def test_first_open_partial_format_undo_redo_and_fresh_reopen(self):
        data = fixture()
        doc, base = self.register("fixture.docx", data)
        initial = self.frame("initial", self.canvas.open, doc, "main", base, 1)
        selected = {"id": canvas_item(initial[0], TARGET)["id"]}
        edited = self.frame("confirmed", self.canvas.page, number=1,
                            text_edit={"target": selected, "text": EDITED, "docx_caret": 9})
        self.assertEqual(edited[0]["text_selection"], [9, 9])
        self.assertTrue(self.assert_neighbors(initial, edited).getbbox())
        canvas_item(edited[0], EDITED)
        for operation in ("italic", "underline", "bold"):
            self.frame(operation, self.canvas.page, number=1, target=selected,
                       operation=operation, selection=[3, 9])
        self.frame("size", self.canvas.page, number=1, target=selected, operation="size",
                   value=13, selection=[3, 9])
        styled = self.frame("color", self.canvas.page, number=1, target=selected, operation="color",
                            value="804010", selection=[3, 9])
        self.assert_neighbors(initial, styled).save(self.root / "difference.png")
        undo = self.frame("undo", self.canvas.page, number=1, operation="undo")
        self.assertNotEqual(undo[0]["edit_digest"], styled[0]["edit_digest"])
        redo = self.frame("redo", self.canvas.page, number=1, operation="redo")
        self.assertEqual(redo[0]["objects"], styled[0]["objects"])
        self.assertIsNone(ImageChops.difference(redo[1], styled[1]).getbbox())
        identity = self.canvas.save("Synthetic Rust DOCX", 1)["id"]
        result = version(doc, identity)
        self.assertEqual((result["extension"], result["filename"]), ("docx", "fixture.docx"))
        self.assertEqual(version(doc, base)["content"], data)
        before, after = independent_body(data), independent_body(result["content"])
        self.assertEqual([child.tag for child in after], [W + "p"] * 3 + [W + "sectPr"])
        for i in (0, 2, 3):
            self.assertEqual(ET.tostring(before[i]), ET.tostring(after[i]))
        style = next(run.find(W + "rPr") for run in after[1].findall(W + "r")
                     if run.findtext(W + "t") == "Edited")
        self.assertEqual({node.tag.removeprefix(W): node.get(W + "val") for node in style
                          if node.tag in {W + tag for tag in ("b", "i", "u", "sz", "color")}},
                         {"b": "1", "i": "1", "u": "single", "sz": "26", "color": "804010"})
        self.assertEqual(style.find(W + "rFonts").get(W + "ascii"), "NanumMyeongjo")
        self.assertEqual({name: content for name, content in members(data).items() if name != WORD_PART},
                         {name: content for name, content in members(result["content"]).items() if name != WORD_PART})
        exported = self.root / "reopened.docx"
        bridge.save_file(doc, identity, exported, "docx", overwrite=False)
        self.assertEqual(exported.read_bytes(), result["content"])
        reopened_doc = bridge.register(exported, "Synthetic source reopened")
        reopened_head = bridge.detail(reopened_doc, "main")["branch"]["head_id"]
        self.canvas = bridge.CanvasSession()
        self.addCleanup(self.canvas.close)
        reopened = self.frame("reopened", self.canvas.open, reopened_doc, "main", reopened_head, 1)
        self.assertEqual(reopened[0]["objects"], styled[0]["objects"])
        self.assertIsNone(ImageChops.difference(reopened[1], styled[1]).getbbox())
        self.assert_neighbors(initial, reopened)
        self.assertEqual(preview.conversion_log(), [])
        self.assertNotIn("soffice", self.calls)
        self.assertFalse(self.sentinel_log.exists())
        self.assertFalse(list(self.cache.rglob("*.pdf")))
        samples = sorted(ms for stage, ms in self.timings if stage not in ("initial", "reopened"))
        (self.root / "metrics.json").write_text(json.dumps({
            "scope": "production Python desktop bridge and Rust helper; no shell window",
            "system": platform.platform(), "frames_ms": self.timings, "processes": self.calls,
            "confirmed_frame_samples": len(samples), "confirmed_frame_p50_ms": statistics.median(samples),
            "confirmed_frame_p95_ms": samples[math.ceil(0.95 * len(samples)) - 1],
            "pdf_cache_files": 0, "soffice": 0,
        }, indent=2), encoding="utf-8")
        self.assertIn("rust-layout", self.calls)

    def test_soft_and_hard_break_with_real_page_transition(self):
        doc, base = self.register("breaks.docx", fixture(short=True))
        self.frame("before", self.canvas.open, doc, "main", base, 1)
        second = self.frame("page2", self.canvas.page, number=2)
        canvas_item(second[0], BELOW)
        plain = self.canvas.page(number=1)
        target = {"id": canvas_item(plain, TARGET)["id"]}

        def enter(frame, selected, soft, caret):
            return self.canvas.page(number=frame["page"], operation="docx_text_break", target=selected,
                                    value={"digest": frame["edit_digest"], "soft": soft}, selection=[caret] * 2)

        # Mark the target to stay together, so a two-line body moves as a unit
        # when the soft line and the first paragraph can no longer share a page.
        parts = members(fixture(short=True))
        parts[WORD_PART] = parts[WORD_PART].replace(
            b"<w:pPr>", b"<w:pPr><w:keepLines/>")
        doc, base = self.register("keep-lines.docx", pack(parts))
        plain = self.canvas.open(doc, "main", base, 1)
        target = {"id": canvas_item(plain, TARGET)["id"]}
        soft = self.frame("soft", enter, plain, target, True, 3)[0]
        self.assertEqual(soft["page"], 2)
        self.assertEqual(canvas_item(soft, "작업 \nTarget 123")["word_rows"][1][0], 4)
        body = independent_body(self.canvas.working.data)
        self.assertEqual(len(body.findall(W + "p")), 3)
        self.assertEqual(len(body[1].findall(".//" + W + "br")), 1)
        undone = self.canvas.page(number=2, operation="undo")
        self.assertEqual(undone["page"], 1)
        hard = self.frame("hard", enter, undone, target, False, 3)[0]
        self.assertEqual(hard["page"], 2)
        self.assertEqual(hard["text_selection"], [0, 0])
        canvas_item(hard, "Target 123")
        body = independent_body(self.canvas.working.data)
        self.assertEqual(len(body.findall(W + "p")), 4)
        self.assertEqual(body.findall(".//" + W + "br"), [])
        self.assertEqual(preview.conversion_log(), [])

    def test_automatic_wrapping_keeps_one_ooxml_paragraph(self):
        parts = members(fixture())
        parts[WORD_PART] = parts[WORD_PART].replace(b'w:w="12240"', b'w:w="4600"')
        doc, base = self.register("wrap.docx", pack(parts))
        initial, _ = self.frame("before", self.canvas.open, doc, "main", base, 1)
        target = {"id": canvas_item(initial, TARGET)["id"]}
        value = TARGET + " 보고서 English 456 " * 5
        edited, _ = self.frame("wrapped", self.canvas.page, number=1, text_edit={"target": target, "text": value})
        rows = canvas_item(edited, value)["word_rows"]
        self.assertGreater(len(rows), 1)
        self.assertEqual(sum(len(row[2]) - 1 for row in rows), len(value))
        self.assertGreater(canvas_item(edited, BELOW)["word_rows"][0][1],
                           canvas_item(initial, BELOW)["word_rows"][0][1])
        body = independent_body(self.canvas.working.data)
        self.assertEqual(len(body.findall(W + "p")), 3)
        self.assertEqual(body.findall(".//" + W + "br"), [])
        self.assertEqual(preview.conversion_log(), [])

    def test_exact_font_variant_and_paragraph_alignment_use_rust_geometry(self):
        fonts = ("Arial", "Liberation Sans", "DejaVu Sans")
        for family in fonts:
            try:
                docx_layout.font_face(family, False, False)
            except docx_layout.UnsupportedDocx:
                continue
            break
        else:
            self.skipTest("No portable secondary static font on this host")
        doc, base = self.register("font.docx", fixture())
        initial = self.frame("font-before", self.canvas.open, doc, "main", base, 1)
        target = {"id": canvas_item(initial[0], TARGET)["id"]}
        changed = self.frame("font-after", self.canvas.page, number=1, target=target, operation="font",
                             value=family, selection=[3, 9])
        self.assertTrue(self.assert_neighbors(initial, changed).getbbox())
        self.assertNotEqual(canvas_item(initial[0], TARGET)["word_rows"],
                            canvas_item(changed[0], TARGET)["word_rows"])
        center = self.frame("center", self.canvas.page, number=1, target=target,
                            operation="align", value="center")
        xs = canvas_item(center[0], TARGET)["word_rows"][0][2]
        width = center[0]["width"]
        self.assertAlmostEqual((xs[0] + xs[-1]) / 2, (60 + (width - 60 - 55) / 2) / width)
        body = independent_body(self.canvas.working.data)
        run = next(run for run in body[1].findall(W + "r") if run.findtext(W + "t") == "Target")
        self.assertEqual(run.find(f"{W}rPr/{W}rFonts").get(W + "ascii"), family)
        self.assertEqual(body[1].find(f"{W}pPr/{W}jc").get(W + "val"), "center")
        self.assertEqual(preview.conversion_log(), [])

    def test_desktop_reader_and_saved_comparison_use_searchable_native_pages(self):
        source = fixture()
        doc, base = self.register("comparison.docx", source)
        view = bridge.view(doc, [base])
        self.assertEqual(view["pages"], 1, view["faults"])
        old_path = Path(view["paths"][0])
        self.assertEqual(old_path.parent, self.cache / "docx-rust")
        old_text = ["".join(char for char, _ in line) for line in embedded_text(old_path, 1)]
        self.assertIn(TARGET, " ".join(old_text))
        self.assertIn(BELOW, " ".join(old_text))
        opened = self.canvas.open(doc, "main", base, 1)
        target = {"id": canvas_item(opened, TARGET)["id"]}
        self.canvas.page(number=1, text_edit={"target": target, "text": EDITED})
        store.set_desktop_review(True)
        pending = self.canvas.save("Synthetic comparison", 1)
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(bridge.detail(doc, "main")["branch"]["head_id"], base)
        self.assertEqual(version(doc, base)["content"], source)
        saved = pending["id"]
        comparison = bridge.view(doc, [base, saved])
        self.assertEqual(comparison["pages"], 1, comparison["faults"])
        self.assertEqual(comparison["paths"][0], str(old_path))
        next_path = Path(comparison["paths"][1])
        self.assertNotEqual(next_path, old_path)
        self.assertIn(EDITED, " ".join("".join(char for char, _ in line)
                                       for line in embedded_text(next_path, 1)))
        self.assertTrue(bridge.pdf_changes(comparison["paths"], [1, 1])["regions"])
        self.assertTrue(Path(bridge.font_raster(str(next_path), 1)).is_file())
        self.assertEqual(preview.conversion_log(), [])
        self.assertNotIn("soffice", self.calls)
        self.assertFalse(self.sentinel_log.exists())

    def test_unsupported_table_uses_converter_and_sentinel_records_it(self):
        doc, base = self.register("table.docx", fixture(table=True))
        with self.assertRaises(preview.PreviewError):
            self.canvas.open(doc, "main", base, 1)
        self.assertEqual(self.calls, ["soffice"])
        self.assertEqual(self.sentinel_log.read_text().strip(), "called")
        self.assertFalse(preview.conversion_log()[-1]["ok"])


if __name__ == "__main__":
    if len(sys.argv) == 2:
        Path(sys.argv[1]).write_bytes(fixture())
    else:
        unittest.main()
