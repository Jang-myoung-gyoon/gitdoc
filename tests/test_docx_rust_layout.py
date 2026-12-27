"""Synthetic database and raster evidence for the default Rust DOCX canvas."""

import io
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo

from PIL import Image, ImageChops

import preview
import store
from qa.engine_contracts.document_repository import document_repository
from blank_documents import blank_bytes
from desktop import bridge, docx_layout
from desktop.document_objects import word_table
from editing import OPC_REL, OPC_TYPE, VBA_REL, WORD_PART
from formats import MACRO_CONTENT_TYPES
from page_text import embedded_text
from test_office_docm_editing import MAIN_RELS, VBA_RELS, W, members, pack, xml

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


TRACKING_TARGET = "MMMM AAAA 한글 한글 Wrap"


def tracking_fixture(spacing, *, width=5300):
    parts = members(fixture())
    root = ET.fromstring(parts[WORD_PART])
    body = root.find(W + "body")
    target = body[1]
    target.remove(target.findall(W + "r")[1])
    run = target.find(W + "r")
    run.find(W + "t").text = TRACKING_TARGET
    props = run.find(W + "rPr")
    for element in ("sz", "szCs"):
        ET.SubElement(props, W + element, {W + "val": "22"})
    ET.SubElement(props, W + "spacing", {W + "val": str(spacing)})
    body.find(W + "sectPr").find(W + "pgSz").set(W + "w", str(width))
    parts[WORD_PART] = ET.tostring(root, encoding="utf-8")
    return fixed_package(parts)


def fixed_package(parts):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name, content in parts.items():
            info = ZipInfo(name)
            info.create_system = 3  # Make the same ZIP headers on macOS and Windows.
            archive.writestr(info, content)
    return output.getvalue()


def canvas_lines(item):
    text = item["text"]
    starts = [row[0] for row in item["word_rows"]] + [len(text)]
    return [text[first:last].rstrip() for first, last in zip(starts, starts[1:])]


KEEP_TARGET = TARGET
KEEP_CARET = 7
KEEP_EDITED = KEEP_TARGET[:KEEP_CARET] + "\n" + KEEP_TARGET[KEEP_CARET:]


def keep_next_fixture():
    """Three short pages with a directly formatted heading kept with its body."""
    def para(text, *, keep=False, style="", continuation=""):
        props = PARAGRAPH.replace("</w:pPr>", "<w:keepNext/></w:pPr>") if keep else PARAGRAPH
        return (f"<w:p>{props}<w:r><w:rPr>{FONT}{style}</w:rPr>"
                f"<w:t>{text}</w:t>{continuation}</w:r></w:p>")

    arial = ('<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="NanumMyeongjo"/>'
             '<w:color w:val="8C2020"/>')
    parts = members(blank_bytes("docx"))
    body = para(ABOVE, style='<w:b/><w:color w:val="215A83"/>',
                continuation="<w:br/><w:t>Protected second line</w:t>")
    body += para("Protected end")
    body += para("Before heading")
    body += para("Heading", keep=True, style='<w:b/><w:i/>')
    together = PARAGRAPH.replace("</w:pPr>", "<w:keepLines/></w:pPr>")
    body += (f'<w:p>{together}<w:r><w:rPr>{FONT}<w:i/></w:rPr>'
             '<w:t xml:space="preserve">작업 </w:t></w:r>'
             f'<w:r><w:rPr>{arial}</w:rPr><w:t>Target 123</w:t></w:r></w:p>')
    body += para(BELOW) + para("Tail one") + para("Tail two")
    page = PAGE.replace('w:h="15840"', 'w:h="3600"')
    parts[WORD_PART] = xml("document", f"<w:body>{body}<w:sectPr>{page}</w:sectPr></w:body>")
    return fixed_package(parts)


TYPES = "[Content_Types].xml"
MACRO_PARTS = {"word/vbaProject.bin": b"synthetic opaque VBA project\x00",
               "word/vbaProjectSignature.bin": b"synthetic opaque VBA project signature\x00"}


def macro_document(source, *, project="vbaProject.bin"):
    """The same Word body in a DOCM package with inert macro and signature parts."""
    parts = members(source)
    types, relations = ET.fromstring(parts[TYPES]), ET.fromstring(parts[MAIN_RELS])
    main = next(node for node in types if node.get("PartName") == "/" + WORD_PART)
    main.set("ContentType", MACRO_CONTENT_TYPES["docm"])
    for name in MACRO_PARTS:
        kind = Path(name).stem
        ET.SubElement(types, OPC_TYPE + "Override", PartName="/" + name,
                      ContentType="application/vnd.ms-office." + kind)
    ET.SubElement(relations, OPC_REL + "Relationship", Id="rIdVba", Type=VBA_REL, Target=project)
    signature = ET.Element(OPC_REL + "Relationships")
    ET.SubElement(signature, OPC_REL + "Relationship", Id="rIdSignature", Type=VBA_REL + "Signature",
                  Target="vbaProjectSignature.bin")
    return fixed_package(parts | MACRO_PARTS | {
        TYPES: ET.tostring(types), MAIN_RELS: ET.tostring(relations), VBA_RELS: ET.tostring(signature)})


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
                     fixture(extra='<w:p><w:fldSimple w:instr="PAGE"/></w:p>'),
                     fixture(extra='<w:p><w:r><w:rPr><w:rFonts w:ascii="Missing Synthetic Face"/>'
                                   '</w:rPr><w:t>Text</w:t></w:r></w:p>'),
                     fixture(extra='<w:p><w:ins w:id="42"><w:r><w:t>x</w:t></w:r></w:ins></w:p>'),
                     fixture(extra='<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr></w:p>')):
            with self.subTest(data=len(data)), self.assertRaises(docx_layout.UnsupportedDocx):
                docx_layout.model(data)

    def test_docm_uses_the_docx_model_and_rejects_other_packages(self):
        source = fixture()
        macro = macro_document(source)
        self.assertEqual(docx_layout.model(macro, "docm")[0], docx_layout.model(source)[0])
        signed = members(macro) | {"_xmlsignatures/origin.sigs": b""}
        missing = {name: data for name, data in members(macro).items() if name != "word/vbaProject.bin"}
        for label, extension, data in (
            ("DOCX content in DOCM", "docm", source), ("DOCM content in DOCX", "docx", macro),
            ("package signature", "docm", pack(signed)), ("missing macro project", "docm", pack(missing)),
            ("remote macro project", "docm", macro_document(source, project="https://example.invalid/vba.bin")),
            ("table", "docm", macro_document(fixture(table=True))),
        ):
            with self.subTest(label=label), self.assertRaises(docx_layout.UnsupportedDocx):
                docx_layout.model(data, extension)

    def test_character_spacing_accepts_small_expansion_and_rejects_unsupported_values(self):
        for value, expected in (("+60", 3), (20, 1), (0, 0)):
            with self.subTest(value=value):
                model, _ = docx_layout.model(tracking_fixture(value))
                self.assertTrue(all(run["spacing"] == expected for run in model["paragraphs"][1]["runs"]))
        for value in ("", "1.5", "6pt", 61, -20):
            with self.subTest(value=value), self.assertRaises(docx_layout.UnsupportedDocx):
                docx_layout.model(tracking_fixture(value))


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
        self.enterContext(document_repository())
        store.set_desktop_review(False)
        sentinel = self.root / ("soffice.cmd" if os.name == "nt" else "soffice")
        self.sentinel_log = self.root / "soffice.log"
        self.enterContext(patch.dict(os.environ, {"DOCVERS_SOFFICE": str(sentinel)}))
        self.canvas = bridge.CanvasSession()
        self.addCleanup(self.canvas.shutdown)
        self.timings = []
        self.calls = []
        run = subprocess.run

        def observe(args, *positional, **kwargs):
            paths = list(map(str, args))
            if str(sentinel) in paths:
                self.calls.append("soffice")
                # Observe the fallback and simulate a converter failure at its boundary.
                with self.sentinel_log.open("a", encoding="utf-8") as log:
                    log.write("called\n")
                raise subprocess.CalledProcessError(67, paths)
            elif "--layout-docx" in paths:
                self.calls.append("rust-paint" if len(paths) == 4 else "rust-layout")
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

    def test_comparison_marks_only_inserted_paragraph_after_save_and_reopen(self):
        from gitdoc.entrypoints.web.app import app

        def paragraph(text):
            return f"<w:p>{PARAGRAPH}<w:r><w:rPr>{FONT}</w:rPr><w:t>{text}</w:t></w:r></w:p>"

        parts = members(blank_bytes("docx"))
        heading = "Target 123"
        protected = "Protected below"
        tail = "Protected tail"
        body = "".join(map(paragraph, (heading, protected, tail)))
        page = PAGE.replace('w:h="15840"', 'w:h="3150"')
        parts[WORD_PART] = xml("document", f"<w:body>{body}<w:sectPr>{page}</w:sectPr></w:body>")
        data = pack(parts)
        doc, base = self.register("paragraph-insertion.docx", data)
        initial, _ = self.frame("paragraph-base", self.canvas.open, doc, "main", base, 1)
        canvas_item(initial, protected)
        target = {"id": canvas_item(initial, heading)["id"]}
        broken = self.canvas.page(number=1, operation="docx_text_break", target=target,
                                  selection=[len(heading)] * 2,
                                  value={"digest": initial["edit_digest"], "soft": False})
        new_paragraph = {"id": canvas_item(broken, "")["id"]}
        edited, _ = self.frame("paragraph-inserted", self.canvas.page, number=1,
                               text_edit={"target": new_paragraph, "text": "PARAADD"})
        canvas_item(edited, "PARAADD")
        saved = self.canvas.save("Synthetic paragraph insertion", 1)["id"]
        self.canvas.close()

        result = version(doc, saved)
        self.assertEqual((result["filename"], result["extension"]), ("paragraph-insertion.docx", "docx"))
        exported = self.root / "paragraph-reopened.docx"
        bridge.save_file(doc, saved, exported, "docx", overwrite=False)
        self.assertEqual(exported.read_bytes(), result["content"])
        reopened_doc = bridge.register(exported, "Synthetic paragraph reopened")
        reopened_head = bridge.detail(reopened_doc, "main")["branch"]["head_id"]
        reopened, _ = self.frame("paragraph-reopened", self.canvas.open, reopened_doc, "main", reopened_head, 1)
        self.assertEqual(reopened["objects"], edited["objects"])
        moved, _ = self.frame("paragraph-moved", self.canvas.page, number=2)
        canvas_item(moved, protected)
        canvas_item(moved, tail)
        self.assertEqual(version(doc, base)["content"], data)
        before, after = independent_body(data), independent_body(result["content"])
        for a, b in ((0, 0), (1, 2), (2, 3), (3, 4)):
            self.assertEqual(ET.tostring(before[a]), ET.tostring(after[b]))

        view = bridge.view(doc, [base, saved])
        self.assertTrue(all(Path(path).parent == self.cache / "docx-rust" for path in view["paths"]), view["faults"])
        query = f"base={base}&target={saved}"
        with app.test_client() as client:
            viewer = client.get(f"/documents/{doc}/compare?{query}")
            self.assertEqual(viewer.status_code, 200)
            self.assertIn(b"data-pdf-changes", viewer.data)
            alignment = client.get(f"/documents/{doc}/page-alignment?{query}")
            self.assertEqual(alignment.json["pairs"], view["pairs"])
            marks = []
            for pair in view["pairs"]:
                native = bridge.pdf_changes(view["paths"], pair)
                left, right = pair
                response = client.get(f"/documents/{doc}/pdf-page-changes?{query}"
                                      f"&left={left or 0}&right={right or 0}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["marks"], [list(mark) for mark in native["marks"]])
                self.assertEqual(response.json["regions"], native["regions"])
                marks.extend((right, first, second) for first, second in native["marks"])
        self.assertEqual([(page, left, right and right.get("text")) for page, left, right in marks],
                         [(1, None, "PARAADD")])
        self.assertEqual((marks[0][2]["start"], marks[0][2]["end"]), (0, 7))

    def test_kept_pair_reflows_downstream_and_reuses_saved_frame(self):
        data = keep_next_fixture()
        doc, base = self.register("kept.docx", data)
        with patch.object(preview.WriterPreviewSession, "convert", side_effect=AssertionError("Writer")), \
                patch.dict(os.environ, {"GITDOC_DOCX_REUSE_WRITER": "1"}):
            first = self.frame("kept-open", self.canvas.open, doc, "main", base, 1)
            second = self.frame("kept-page2", self.canvas.page, number=2)
            third = self.frame("kept-page3", self.canvas.page, number=3)
            self.assertEqual(first[0]["count"], 3)
            self.assertEqual(len(canvas_item(first[0], ABOVE + "\nProtected second line")["word_rows"]), 2)
            self.assertEqual(canvas_item(second[0], KEEP_TARGET)["font_names"], [[0, "NanumMyeongjo"], [3, "Arial"]])
            self.assertEqual(self.calls.count("rust-layout"), 1)
            self.assertEqual(self.canvas.page(number=2)["image"], second[0]["image"])
            target = {"id": canvas_item(second[0], KEEP_TARGET)["id"]}
            edited = self.frame("kept-break", self.canvas.page, number=2,
                                operation="docx_text_break", target=target, selection=[KEEP_CARET] * 2,
                                value={"digest": second[0]["edit_digest"], "soft": True})
            self.assertEqual((edited[0]["page"], edited[0]["count"]), (3, 4))
            self.assertEqual(edited[0]["text_selection"], [KEEP_CARET + 1] * 2)
            moved = canvas_item(edited[0], KEEP_EDITED)
            self.assertEqual(moved["word_rows"][1][0], KEEP_CARET + 1)
            canvas_item(edited[0], "Heading")
            emptied = self.frame("kept-previous-page", self.canvas.page, number=2)
            self.assertEqual([item["text"] for item in emptied[0]["objects"]], ["Before heading"])
            self.assertTrue(self.assert_neighbors(second, emptied, ("Before heading",)).getbbox())
            downstream = self.frame("kept-page4", self.canvas.page, number=4)
            self.assertEqual(canvas_item(third[0], BELOW)["word_rows"],
                             canvas_item(downstream[0], BELOW)["word_rows"])
            self.assertTrue(ImageChops.difference(third[1], edited[1]).getbbox())
            unchanged = self.frame("kept-protected", self.canvas.page, number=1)
            self.assertEqual(unchanged[0]["image"], first[0]["image"])
            self.assertEqual(unchanged[0]["objects"], first[0]["objects"])
            self.assertIsNone(ImageChops.difference(unchanged[1], first[1]).getbbox())
            undone = self.canvas.page(number=1, operation="undo")
            self.assertEqual((undone["page"], undone["text_selection"]), (2, [KEEP_CARET] * 2))
            self.assertEqual(undone["image"], second[0]["image"])
            redone = self.canvas.page(number=2, operation="redo")
            self.assertEqual(redone["image"], edited[0]["image"])

            started = time.perf_counter()
            saved = self.canvas.save("Synthetic kept pair", 3, include_preview=True)["id"]
            self.timings.append(["kept-save", (time.perf_counter() - started) * 1000])
            self.canvas.close()
            reopened = self.frame("kept-reopen", self.canvas.open, doc, "main", saved, 3)
            self.assertEqual(reopened[0]["image"], edited[0]["image"])
            self.assertEqual(reopened[0]["objects"], edited[0]["objects"])
            self.assertEqual(self.calls.count("rust-layout"), 2)
            self.assertEqual(self.calls.count("rust-paint"), 6)
            self.assertEqual(preview.conversion_log(), [])

        saved_item = version(doc, saved)
        self.assertEqual((saved_item["filename"], saved_item["extension"]), ("kept.docx", "docx"))
        self.assertEqual(version(doc, base)["content"], data)
        before, after = independent_body(data), independent_body(saved_item["content"])
        for index in (0, 1, 2, 3, 5, 6, 7, 8):
            self.assertEqual(ET.tostring(before[index]), ET.tostring(after[index]))
        self.assertEqual(len(after[4].findall(".//" + W + "br")), 1)
        self.assertTrue(any(run.find(f"{W}rPr/{W}rFonts").get(W + "ascii") == "Arial"
                            for run in after[4].findall(W + "r")))
        rendered = bridge.view(doc, [saved])
        self.assertEqual(rendered["pages"], 4, rendered["faults"])
        self.assertEqual(Path(rendered["paths"][0]).parent, self.cache / "docx-rust")
        self.assertNotIn("soffice", self.calls)
        (self.root / "keep-next-timings.json").write_text(json.dumps(self.timings), encoding="utf-8")

    def test_reopen_rebuilds_when_saved_bytes_or_font_policy_differ(self):
        for changed_policy in (False, True):
            with self.subTest(changed_policy=changed_policy):
                doc, base = self.register("policy.docx", fixture())
                alternate = bridge.create_branch(doc, "alternate", base)
                opened = self.canvas.open(doc, "main", base, 1)
                target = {"id": canvas_item(opened, TARGET)["id"]}
                edited = self.canvas.page(number=1, text_edit={"target": target, "text": EDITED})
                saved = self.canvas.save("Synthetic policy check", 1)["id"]
                self.calls.clear()
                if changed_policy:
                    with patch("desktop.docx_frames.policy_key", return_value="different-font-policy"):
                        reopened = self.canvas.open(doc, "main", saved, 1)
                    self.assertEqual(reopened["objects"], edited["objects"])
                else:
                    reopened = self.canvas.open(doc, alternate, base, 1)
                    self.assertEqual(reopened["objects"], opened["objects"])
                self.assertNotEqual(reopened["image"], edited["image"])
                self.assertEqual(self.calls, ["rust-layout", "rust-paint"])

    def test_font_policy_refreshes_page_locations_and_search_index(self):
        doc, base = self.register("font-policy.docx", fixture())
        first = self.canvas.open(doc, "main", base, 1)
        with patch("desktop.docx_frames.policy_key", return_value="different-font-policy"):
            refreshed = self.canvas.page(number=1)
        self.assertEqual(first["edit_digest"], refreshed["edit_digest"])
        self.assertNotEqual(first["image"], refreshed["image"])
        self.assertEqual(first["word_search_pages"], refreshed["word_search_pages"])
        self.assertEqual(self.calls, ["rust-layout", "rust-paint"] * 2)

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

    def refuse_office_discovery(self):
        executable = preview.executable

        def find(name, *args):
            self.assertNotEqual(name, "soffice", "Rust path tried to find LibreOffice")
            return executable(name, *args)

        self.enterContext(patch.object(preview, "executable", side_effect=find))

    def test_web_mcp_print_and_pdf_export_share_native_pages_without_office(self):
        from pypdf import PdfReader
        from pypdfium2 import PdfDocument

        import app
        import docvers
        import mcp_server

        self.refuse_office_discovery()
        source = keep_next_fixture()
        doc, base = self.register("shared.docx", source)
        printed = bridge.print_preview(doc, base)
        path = Path(printed["path"])
        self.assertEqual(path.parent, self.cache / "docx-rust")
        pdf_bytes = path.read_bytes()

        web = app.app.test_client()
        prefix = f"/documents/{doc}/versions/{base}/preview"
        info = web.get(prefix)
        self.assertEqual(info.status_code, 200, info.get_data(as_text=True))
        self.assertEqual((info.json["pages"], info.json["requires_poppler"]), (3, False))
        with web.get(prefix + "/2.png") as image:
            self.assertEqual((image.status_code, image.mimetype), (200, "image/png"))
            with Image.open(io.BytesIO(image.data)) as page:
                self.assertIsNotNone(ImageChops.invert(page.convert("L")).getbbox())
        with web.get(prefix + "/export.pdf") as exported:
            self.assertEqual(exported.data, pdf_bytes)

        self.assertEqual(len(mcp_server.get_preview_info(doc, base)["pages"]), 3)
        mcp_pdf = self.root / "mcp.pdf"
        mcp_server.export_document(document_id=doc, version_id=base, output_path=str(mcp_pdf))
        self.assertEqual(mcp_pdf.read_bytes(), pdf_bytes)
        bridge.save_file(doc, base, self.root / "desktop.pdf", "pdf", overwrite=False)
        self.assertEqual((self.root / "desktop.pdf").read_bytes(), pdf_bytes)
        if os.name != "nt":
            from types import SimpleNamespace

            with patch("shutil.which", return_value="/synthetic/lp"), patch.object(subprocess, "run") as spooled:
                docvers.print_document(SimpleNamespace(document_id=doc, version_id=base, printer=None))
            self.assertEqual(spooled.call_args.args[0], ["/synthetic/lp", "-t", "shared.docx", str(path)])

        # One layout serves every entry point, and the saved version is untouched.
        self.assertEqual(self.calls, ["rust-layout"])
        self.assertEqual(version(doc, base)["content"], source)
        self.assertEqual(preview.conversion_log(), [])
        self.assertFalse(self.sentinel_log.exists())

        reader = PdfReader(path)
        self.assertTrue(reader.trailer["/Root"]["/MarkInfo"]["/Marked"])
        tags = reader.trailer["/Root"]["/StructTreeRoot"]["/K"]["/K"]
        self.assertEqual([tag.get_object()["/S"] for tag in tags], ["/P"] * 8)
        for page in reader.pages:
            drawn = page["/Resources"]["/XObject"].values()
            self.assertEqual({item.get_object()["/Subtype"] for item in drawn}, {"/Form"})

        expected = [
            [ABOVE, "Protected second line", "Protected end"],
            ["Before heading", "Heading", TARGET],
            [BELOW, "Tail one", "Tail two"],
        ]

        def lines(text):
            return [line.strip() for line in text.splitlines() if line.strip()]

        pdfium_pages = []
        with preview.PDFIUM_LOCK, PdfDocument(mcp_pdf) as document:
            for page_number in range(len(document)):
                with closing(document[page_number]) as page, closing(page.get_textpage()) as text_page:
                    pdfium_pages.append(text_page.get_text_bounded())
        (self.root / "pdfium.txt").write_text("\f".join(pdfium_pages), encoding="utf-8")
        self.assertEqual([lines(page) for page in pdfium_pages], expected)

        # Geometric extractors merge rows when the nominal text size reaches the line pitch.
        # Check the stored text matrices on every host, including those without Poppler.
        number = rb"(-?[\d.]+)"
        matrix = re.compile(rb"/T\d+ 1 Tf " + number + rb" 0 0 " + rb" ".join([number] * 3) + rb" Tm <")
        for page, page_lines in zip(reader.pages, expected, strict=True):
            rows = {}
            for match in matrix.finditer(page.get_contents().get_data()):
                _, size, x, y = map(float, match.groups())
                rows.setdefault(y, []).append((x, size))
            positions = list(rows)
            self.assertEqual(positions, sorted(positions, reverse=True))
            self.assertEqual([len(row) for row in rows.values()], [len(line) for line in page_lines])
            for row in rows.values():
                self.assertEqual(row, sorted(row))
            pitch = min(above - below for above, below in zip(positions, positions[1:]))
            self.assertLess(max(size for row in rows.values() for _, size in row), pitch / 2)

        # The macOS CI job installs Poppler and stops if it is missing.
        pdftotext = shutil.which("pdftotext")
        if not pdftotext:
            print("Poppler extraction not run: pdftotext is not installed")
        for mode in ([], ["-layout"]) if pdftotext else ():
            with self.subTest(extractor="Poppler", mode=mode or "default"):
                result = subprocess.run([pdftotext, *mode, "-enc", "UTF-8", mcp_pdf, "-"],
                                        check=True, capture_output=True, encoding="utf-8", timeout=15)
                name = "poppler-layout.txt" if mode else "poppler.txt"
                (self.root / name).write_text(result.stdout, encoding="utf-8")
                self.assertEqual([lines(page) for page in result.stdout.rstrip("\f").split("\f")], expected)

    def test_vector_pdf_matches_the_editing_canvas(self):
        from pypdfium2 import PdfDocument

        doc, base = self.register("vector.docx", fixture())
        frame, canvas = self.frame("vector-canvas", self.canvas.open, doc, "main", base, 1)
        path = Path(bridge.print_preview(doc, base)["path"])
        with preview.PDFIUM_LOCK, PdfDocument(path) as document:
            with closing(document[0]) as page, closing(page.get_textpage()) as text_page:
                left, top, right, bottom = canvas_item(frame, ABOVE)["glyph_boxes"][0][1]
                width, height = page.get_size()
                selection = (left * width, (1 - bottom) * height, right * width, (1 - top) * height)
                for expected, actual in zip(selection, text_page.get_charbox(0)):
                    self.assertAlmostEqual(expected, actual, delta=0.01)
                rendered = page.render(scale=2).to_pil().convert("RGB")
        rendered.save(self.root / "vector-pdf.png")
        self.assertEqual(rendered.size, canvas.size)
        ImageChops.difference(rendered, canvas.convert("RGB")).save(self.root / "vector-difference.png")

        def ink(image, item):
            # Ignore the faintest antialiasing, which differs between rasterizers.
            rows = round(item["ink"][1] * image.height), round(item["ink"][3] * image.height)
            strip = ImageChops.invert(image.convert("L").crop((0, rows[0], image.width, rows[1])))
            mask = strip.point([0] * 64 + [255] * 192)
            return mask.getbbox(), mask.histogram()[255]

        for text in (ABOVE, TARGET, BELOW):
            with self.subTest(text=text):
                item = canvas_item(frame, text)
                (expected, weight), (actual, actual_weight) = ink(canvas, item), ink(rendered, item)
                self.assertIsNotNone(actual)
                for first, second in zip(expected, actual):
                    self.assertLessEqual(abs(first - second), 2)
                self.assertLess(abs(weight - actual_weight), weight * 0.25)

    def test_docm_preview_print_and_pdf_match_docx_and_keep_macro_parts(self):
        import app
        import mcp_server

        self.refuse_office_discovery()
        plain = keep_next_fixture()
        source = macro_document(plain)
        docx, docx_base = self.register("plain.docx", plain)
        doc, base = self.register("macro.docm", source)
        reference = Path(bridge.print_preview(docx, docx_base)["path"])
        path = Path(bridge.print_preview(doc, base)["path"])
        self.assertEqual(path.parent, self.cache / "docx-rust")
        self.assertNotEqual(path, reference)
        self.assertEqual(preview.page_dimensions(path), preview.page_dimensions(reference))
        for number in (1, 2, 3):
            self.assertEqual(preview.pdfium_png(path, number), preview.pdfium_png(reference, number))

        view = bridge.view(doc, [base])
        self.assertEqual((view["pages"], view["paths"]), (3, [str(path)]), view["faults"])
        prefix = f"/documents/{doc}/versions/{base}/preview"
        web = app.app.test_client()
        reader = web.get(f"/documents/{doc}?version={base}&branch=main").get_data(as_text=True)
        link = re.search(r'<a href="([^"]+)">미리보기 PDF 열기', reader)
        self.assertIsNotNone(link)
        self.assertEqual(link[1], prefix + "/export.pdf")
        with web.get(link[1]) as exported:
            self.assertEqual((exported.status_code, exported.mimetype), (200, "application/pdf"))
            self.assertIn("macro.pdf", exported.headers["Content-Disposition"])
            self.assertEqual(exported.data, path.read_bytes())
        target = self.root / "macro.pdf"
        mcp_server.export_document(document_id=doc, version_id=base, output_path=str(target))
        self.assertEqual(target.read_bytes(), path.read_bytes())
        self.assertEqual(self.calls, ["rust-layout"] * 2)

        edited = bridge.edit(doc, "main", base, {"find": "Target", "replacement": "Edited"}, "")["id"]
        saved = self.root / "edited.docm"
        bridge.save_file(doc, edited, saved, "docm", overwrite=False)
        before, after = members(source), members(saved.read_bytes())
        self.assertEqual(before.keys(), after.keys())
        self.assertEqual([name for name in before if before[name] != after[name]], [WORD_PART])
        self.assertEqual({name: after[name] for name in MACRO_PARTS}, MACRO_PARTS)
        self.assertEqual(version(doc, base)["content"], source)

        reopened, head = self.register("edited.docm", saved.read_bytes())
        page = bridge.print_preview(reopened, head)["path"]
        text = "\n".join("".join(char for char, _ in line) for line in embedded_text(Path(page), 2))
        self.assertIn(EDITED, text)
        self.assertEqual(self.calls, ["rust-layout"] * 3)
        self.assertEqual(preview.conversion_log(), [])
        self.assertFalse(self.sentinel_log.exists())

    def test_shared_pdf_falls_back_once_and_preserves_unsupported_documents(self):
        table = fixture(table=True)
        for extension, source in (("docx", table), ("docm", macro_document(table))):
            doc, base = self.register("shared-table." + extension, source)
            target = self.root / (extension + "-table.pdf")
            self.calls.clear()
            for attempt in (1, 2):
                with self.subTest(extension=extension, attempt=attempt):
                    with patch.object(docx_layout, "model", wraps=docx_layout.model) as parsed, \
                            self.assertRaises(preview.PreviewError):
                        bridge.save_file(doc, base, target, "pdf", overwrite=False)
                    self.assertEqual(parsed.call_count, 1 if attempt == 1 else 0)
                    self.assertEqual(self.calls, ["soffice"] * attempt)
            self.assertFalse(target.exists())
            self.assertEqual(version(doc, base)["content"], source)

    def test_character_spacing_wraps_and_survives_edit_save_and_reopen(self):
        self.refuse_office_discovery()
        cases = (
            (0, ["MMMM AAAA 한글 한글", "Wrap"]),
            (20, ["MMMM AAAA 한글 한글", "Wrap"]),
            (60, ["MMMM AAAA 한글", "한글 Wrap"]),
        )
        advance = {}
        for spacing, expected in cases:
            with self.subTest(spacing=spacing):
                source = tracking_fixture(spacing)
                doc, base = self.register(f"tracking-{spacing}.docx", source)
                initial = self.frame(f"tracking-{spacing}", self.canvas.open, doc, "main", base, 1)
                item = canvas_item(initial[0], TRACKING_TARGET)
                self.assertEqual(canvas_lines(item), expected)
                boundaries = item["word_rows"][0][2]
                advance[spacing] = (boundaries[1] - boundaries[0]) * 265
        self.assertAlmostEqual(advance[60] - advance[0], 3, places=3)
        self.assertAlmostEqual(advance[20] - advance[0], 1, places=3)

        target = {"id": item["id"]}
        changed = TRACKING_TARGET.replace("Wrap", "Edit")
        edited = self.frame("tracking-edited", self.canvas.page, number=1,
                            text_edit={"target": target, "text": changed})
        self.assertEqual(canvas_lines(canvas_item(edited[0], changed)), ["MMMM AAAA 한글", "한글 Edit"])
        difference = self.assert_neighbors(initial, edited)
        self.assertIsNotNone(difference.getbbox())
        difference.save(self.root / "tracking-difference.png")
        saved = self.canvas.save("Preserve tracking", 1)["id"]
        saved_record = version(doc, saved)
        self.assertEqual(saved_record["extension"], "docx")
        self.assertEqual(version(doc, base)["content"], source)
        before, after = independent_body(source), independent_body(saved_record["content"])
        self.assertEqual([ET.tostring(after[i]) for i in (0, 2, 3)],
                         [ET.tostring(before[i]) for i in (0, 2, 3)])
        self.assertEqual([node.get(W + "val") for node in after[1].iter(W + "spacing")
                          if W + "val" in node.attrib], ["60"])
        self.canvas.close()
        reopened = self.frame("tracking-reopened", self.canvas.open, doc, "main", saved, 1)
        self.assertEqual(reopened[0]["objects"], edited[0]["objects"])
        self.assertIsNone(ImageChops.difference(reopened[1], edited[1]).getbbox())
        reader = bridge.view(doc, [saved])
        self.assertEqual(reader["pages"], 1, reader["faults"])
        self.assertEqual(preview.conversion_log(), [])
        self.assertNotIn("soffice", self.calls)

    def test_unsupported_character_spacing_keeps_fallback(self):
        for spacing in (-20, 60):
            with self.subTest(spacing=spacing):
                source = tracking_fixture(spacing, width=5500)
                doc, base = self.register(f"tracking-fallback-{spacing}.docx", source)
                before = self.calls.count("soffice")
                with self.assertRaises(preview.PreviewError):
                    self.canvas.open(doc, "main", base, 1)
                self.assertEqual(self.calls.count("soffice"), before + 1)
                self.assertEqual(version(doc, base)["content"], source)

    def test_reader_comparison_marks_character_spacing_after_reflow(self):
        from gitdoc.bootstrap import save_proposal
        from gitdoc.entrypoints.web.app import app
        from uploads import prepare_upload

        self.refuse_office_discovery()
        original, spaced = tracking_fixture(0), tracking_fixture(60)
        doc, base = self.register("tracking.docx", original)
        target = save_proposal(doc, "main", base, prepare_upload("tracking.docx", spaced),
                               "Expand character spacing")
        view = bridge.view(doc, [base, target])
        self.assertEqual(view["pairs"], [[1, 1]], view["faults"])
        changes = bridge.pdf_changes(view["paths"], (1, 1))
        with app.test_client() as client:
            response = client.get(f"/documents/{doc}/pdf-page-changes?"
                                  f"base={base}&target={target}&left=1&right=1")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["marks"], [list(mark) for mark in changes["marks"]])
        self.assertEqual(
            [[pair[side]["text"] for pair in changes["marks"] if pair[side]] for side in (0, 1)],
            [["MMMM AAAA 한글 한글", "Wrap"], ["MMMM AAAA 한글", "한글 Wrap"]],
        )
        self.assertEqual((version(doc, base)["content"], version(doc, target)["content"]), (original, spaced))
        self.assertEqual(self.calls, ["rust-layout"] * 2)

    def test_reader_comparison_marks_source_edits_across_layout_changes(self):
        from gitdoc.bootstrap import read_original, save_proposal
        from gitdoc.entrypoints.web.app import app
        from uploads import load_local_file

        self.refuse_office_discovery()
        initial = members(fixture(short=True))
        initial[WORD_PART] = initial[WORD_PART].replace(b"<w:pPr>", b"<w:pPr><w:keepLines/>")
        for name, edit, expected in (
            ("paragraph", f"<w:t>Target 123</w:t></w:r></w:p><w:p>{PARAGRAPH}"
                          f"<w:r><w:rPr>{FONT}</w:rPr><w:t>삽입</w:t>", [(None, "삽입")]),
            ("line", "<w:t>삽입</w:t><w:br/><w:t>Target 123</w:t>", [(None, "삽입")]),
            ("delete", "<w:t>Target 13</w:t>", [("2", None)]),
            ("replace", "<w:t>Target 1X3</w:t>", [("2", "X")]),
            ("macro-replace", "<w:t>Target 1X3</w:t>", [("2", "X")]),
            ("underline", f"<w:t>T</w:t></w:r><w:r><w:rPr>{FONT}<w:sz w:val='24'/>"
                          f"<w:u w:val='single'/></w:rPr><w:t>a</w:t></w:r><w:r>"
                          f"<w:rPr>{FONT}<w:sz w:val='24'/></w:rPr><w:t>rget 123</w:t>", [("a", "a")]),
        ):
            with self.subTest(name=name):
                parts = initial.copy()
                parts[WORD_PART] = parts[WORD_PART].replace(b"<w:t>Target 123</w:t>", edit.encode())
                is_macro = name == "macro-replace"
                extension = "docm" if is_macro else "docx"
                original, updated = pack(initial), pack(parts)
                if is_macro:
                    original, updated = macro_document(original), macro_document(updated)
                doc, base = self.register(f"{name}-base.{extension}", original)
                path = self.root / f"{name}-target.{extension}"
                path.write_bytes(updated)
                target = save_proposal(doc, "main", base, load_local_file(str(path)), "Synthetic " + name)
                comparison = bridge.view(doc, [base, target])
                self.assertTrue(all(comparison["paths"]), comparison["faults"])
                self.assertTrue(all(Path(path).parent == self.cache / "docx-rust" for path in comparison["paths"]))
                if is_macro:
                    # A warm PDF cache must recover missing source comparison metadata.
                    sidecar = Path(comparison["paths"][1]).with_suffix(".text.json")
                    sidecar.unlink()
                    count = self.calls.count("rust-layout")
                    comparison = bridge.view(doc, [base, target])
                    self.assertTrue(sidecar.is_file())
                    self.assertEqual(self.calls.count("rust-layout"), count + 1)
                results = []
                with app.test_client() as client:
                    query = f"base={base}&target={target}"
                    for pair in comparison["pairs"]:
                        native = bridge.pdf_changes(comparison["paths"], pair)
                        left, right = pair
                        web = client.get(f"/documents/{doc}/pdf-page-changes?{query}"
                                         f"&left={left or 0}&right={right or 0}")
                        self.assertEqual(web.status_code, 200)
                        self.assertEqual(web.json["marks"], [list(mark) for mark in native["marks"]])
                        results.extend(tuple(mark and mark["text"] for mark in change) for change in native["marks"])
                self.assertEqual(results, expected)
                self.assertEqual((read_original(doc, base), read_original(doc, target)), (original, updated))
        self.assertEqual(preview.conversion_log(), [])
        self.assertFalse(self.sentinel_log.exists())

    def test_unsupported_table_uses_converter_and_sentinel_records_it(self):
        doc, base = self.register("table.docx", fixture(table=True))
        with self.assertRaises(preview.PreviewError):
            self.canvas.open(doc, "main", base, 1)
        self.assertEqual(self.calls, ["soffice"])
        self.assertEqual(self.sentinel_log.read_text().strip(), "called")
        self.assertFalse(preview.conversion_log()[-1]["ok"])

    def test_kept_chain_uses_existing_converter(self):
        parts = members(keep_next_fixture())
        parts[WORD_PART] = parts[WORD_PART].replace(b"<w:keepLines/>", b"<w:keepLines/><w:keepNext/>")
        doc, base = self.register("kept-chain.docx", pack(parts))
        with self.assertRaises(preview.PreviewError):
            self.canvas.open(doc, "main", base, 1)
        self.assertEqual(self.calls, ["rust-layout", "soffice"])
        self.assertEqual(self.sentinel_log.read_text().strip(), "called")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--keep-next":
        Path(sys.argv[2]).write_bytes(keep_next_fixture())
    elif len(sys.argv) == 2:
        Path(sys.argv[1]).write_bytes(fixture())
    else:
        unittest.main()
