"""Built-in ODT reader pages for the native text-save fixture without a converter."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lxml import etree
from PIL import ImageChops
from pypdf import PdfReader
from pypdfium2 import PdfDocument, raw

from editing import open_package, parse_part, rewrite_package
from odt_edit import CONTENT, NATIVE_TEXT_EDIT, NS, STYLES, edit_odt, element, q
from gitdoc.adapters.documents.odt_preview import FOLDER, odt_reader_preview
from preview import unembedded_fonts
from qa.vm.odt_cases import COLOR, fixture_data
from tests.test_odt_native_text import BRIDGE_WITH_AUDIT, document

SCALE = 2


def edited(data):
    return edit_odt(data, {"operation": NATIVE_TEXT_EDIT, "find": "12", "replacement": "18"},
                    open_package, parse_part, rewrite_package, 100 * 1024 * 1024)


def page_text(path):
    with PdfDocument(path) as document:
        page = document[0]
        text = page.get_textpage().get_text_range()
    return "".join(text.split())


def quantity_box(path):
    """Return the pixel band of the quantity line on the first page."""
    with PdfDocument(path) as document:
        page = document[0]
        height = page.get_height()
        textpage = page.get_textpage()
        text = textpage.get_text_range()
        start = text.index("수량")
        boxes = [textpage.get_charbox(index) for index in range(start, start + 2)]
    top = max(box[3] for box in boxes)
    bottom = min(box[1] for box in boxes)
    return (height - top) * SCALE, (height - bottom) * SCALE


def raster(path):
    with PdfDocument(path) as document:
        return document[0].render(scale=SCALE).to_pil().convert("RGB")


class OdtNativePreviewTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = fixture_data()

    def preview(self, data):
        digest = hashlib.sha256(data).hexdigest()
        return odt_reader_preview(digest, lambda: data, cache=self.folder)

    def test_odt_read_baseline_reader_page(self):
        path = self.preview(self.source)
        self.assertIsNotNone(path)
        self.assertEqual(path.parent, self.folder / FOLDER)
        self.assertEqual(self.preview(self.source), path)
        self.assertFalse(unembedded_fonts(path))
        text = page_text(path)
        for value in ("합성문서제목", "수량12개", "끝문단제목으로이동"):
            self.assertIn(value, text)
        with PdfDocument(path) as document:
            self.assertEqual(len(document), 1)
            images = list(document[0].get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]))
            self.assertEqual(len(images), 1)
        reader = PdfReader(path)
        annotation, = (item.get_object() for item in reader.pages[0]["/Annots"])
        self.assertEqual(annotation["/Subtype"], "/Link")
        # The internal link points back to the title bookmark on the first page.
        self.assertEqual(annotation["/Dest"][0].idnum, reader.pages[0].indirect_reference.idnum)
        image = raster(path)
        red, green, blue = (int(COLOR[index:index + 2], 16) for index in (1, 3, 5))
        top, bottom = quantity_box(path)
        band = image.crop((0, int(top) - 4, image.width, int(bottom) + 4))
        number = [pixel for pixel in band.getdata()
                  if abs(pixel[0] - red) < 40 and abs(pixel[1] - green) < 40 and abs(pixel[2] - blue) < 40]
        self.assertTrue(number, "The number style colour must be drawn on the quantity line")

    def test_odt_edit_changes_only_the_quantity_line(self):
        before = self.preview(self.source)
        after = self.preview(edited(self.source))
        self.assertNotEqual(before, after)
        self.assertIn("수량18개", page_text(after))
        self.assertNotIn("수량12개", page_text(after))
        top, bottom = quantity_box(before)
        self.assertEqual(quantity_box(after), (top, bottom))
        changed = ImageChops.difference(raster(before), raster(after)).getbbox()
        self.assertIsNotNone(changed)
        # The title and the end paragraph with its picture and link stay pixel-identical.
        self.assertGreaterEqual(changed[1], top - 2 * SCALE)
        self.assertLessEqual(changed[3], bottom + 2 * SCALE)

    def test_single_unstyled_paragraph_draws_visible_text(self):
        source = document("<text:p>수량 12개</text:p>")
        for data, expected in ((source, "수량12개"), (edited(source), "수량18개")):
            with self.subTest(expected=expected):
                path = self.preview(data)
                self.assertIsNotNone(path)
                self.assertEqual(page_text(path), expected)
                # Extractable text can still be invisible, so check the painted line.
                image = raster(path).convert("L")
                top, bottom = quantity_box(path)
                ink = image.point(lambda value: 255 if value < 128 else 0).getbbox()
                self.assertIsNotNone(ink, "The page must not be blank")
                self.assertGreaterEqual(ink[1], top - 2 * SCALE)
                self.assertLessEqual(ink[3], bottom + 2 * SCALE)
                self.assertGreater(ink[2] - ink[0], 12 * SCALE)

    def test_unsupported_odt_keeps_the_existing_preview(self):
        def changed(update):
            with open_package(self.source) as package:
                content, styles = parse_part(package, CONTENT), parse_part(package, STYLES)
                update(content, styles)
                return rewrite_package(package, {CONTENT: etree.tostring(content.getroottree()), STYLES: styles})

        def table(content, _styles):
            element("table:table", content.find("office:body/office:text", NS), table_name="Table1")

        def named_font(_content, styles):
            style = styles.find(".//style:style[@style:name='TitleStyle']/style:text-properties", NS)
            style.set(q("style:font-name"), "Arial")

        for update in (table, named_font):
            with self.subTest(update=update.__name__):
                self.assertIsNone(self.preview(changed(update)))
        self.assertIsNone(self.preview(b"not an ODT package"))

    def test_bridge_view_reads_both_versions_without_converter(self):
        digest = hashlib.sha256(self.source).hexdigest()
        original = self.folder / "styled-linked-image.odt"
        original.write_bytes(self.source)
        env = dict(os.environ, DOCVERS_DB=str(self.folder / "odt.sqlite3"), GITDOC_VERSION_READER="python",
                   GITDOC_RENDER_TRACE=str(self.folder / "render.jsonl"))
        child = self.enterContext(subprocess.Popen(
            [sys.executable, "-B", "-c", BRIDGE_WITH_AUDIT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        ))

        def request(op, **params):
            child.stdin.write(json.dumps({"op": op, "params": params}) + "\n")
            child.stdin.flush()
            reply = json.loads(child.stdout.readline())
            self.assertIn("result", reply, reply)
            return reply["result"]

        doc = request("register", file=str(original), title="Synthetic Writer")
        base = request("detail", doc=doc)["branch"]["head_id"]
        before = request("view", doc=doc, ids=[base])
        blocks = request("edit_contents", doc=doc, version=base)
        quantity, = (block for block in blocks if block["text"] == "수량 12개")
        fields = {"operation": NATIVE_TEXT_EDIT, "changes": [{"id": quantity["id"], "text": "수량 18개"}]}
        current = request("edit", doc=doc, branch="main", base=base, fields=fields, reason="수량 수정")["id"]
        comparison = request("view", doc=doc, ids=[base, current])
        self.assertTrue(comparison["text_only"])
        self.assertEqual(comparison["diff_faults"], [])
        changed = [line for line in comparison["diff"].splitlines() if line.startswith(("-", "+"))]
        self.assertEqual(changed, ["-수량 12개", "+수량 18개"])
        # Print layout of the same comparison uses the built-in reader pages.
        views = [before, request("view", doc=doc, ids=[current]),
                 request("view", doc=doc, ids=[base, current], mode="pages")]
        for view, expected in zip(views, [("수량12개",), ("수량18개",), ("수량12개", "수량18개")], strict=True):
            self.assertGreater(view["pages"], 0)
            self.assertEqual(set(view["faults"]), {""})
            for path, links, quantity in zip(view["paths"], view["links"], expected, strict=True):
                self.assertEqual(Path(path).parent.name, FOLDER)
                self.assertIn(quantity, page_text(path))
                (page, (left, top, right, bottom), target, (x, y)), = links
                self.assertEqual((page, target), (1, 1))
                self.assertTrue(0 < left < right < 1 and 0 < top < bottom < 1)
                # The title bookmark sits above the link, at the left text margin.
                self.assertTrue(0 < y < top and 0 < x < left)
        base_links = views[0]["links"][0]
        self.assertEqual(views[1]["links"], [base_links])
        self.assertEqual(views[2]["links"], [base_links, base_links])
        for revision, view in zip((base, current), views[:2], strict=True):
            exported = self.folder / f"version-{revision}.odt"
            self.assertEqual(request("save", doc=doc, version=revision, path=str(exported), format="odt"), "odt")
            exported_digest = hashlib.sha256(exported.read_bytes()).hexdigest()
            self.assertEqual(Path(view["paths"][0]).stem.split("-", 1)[0], exported_digest)
            if revision == base:
                self.assertEqual(exported_digest, digest)
        raster_path = request("font_raster", path=views[1]["paths"][0], number=1)
        self.assertTrue(Path(raster_path).read_bytes().startswith(b"\x89PNG"))
        child.stdin.close()
        self.assertEqual(child.wait(timeout=30), 0)
        self.assertEqual(json.loads(child.stderr.read()), [])
        events = [json.loads(line) for line in (self.folder / "render.jsonl").read_text().splitlines()]
        self.assertFalse([event for event in events if event["name"] == "convert"])
        native = [event for event in events if event["name"] == "odt_native_preview"]
        self.assertEqual(sum(not event["cache_hit"] for event in native), 2)
        self.assertTrue(all(event["ok"] and event["converter"] == "none" for event in native))


if __name__ == "__main__":
    unittest.main()
