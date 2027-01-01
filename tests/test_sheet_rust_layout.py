"""CSV and TSV print pages from the Rust compositor, without LibreOffice."""

import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader

import preview
import render_trace
import store
from qa.engine_contracts.document_repository import document_repository
from delimited import SEPARATORS
from desktop import bridge, sheet_layout
from uploads import prepare_upload

FIELDS = [
    ["번호", "name", "note"],
    ["007", '쉼표, "인용"', "첫째 줄\n둘째 줄"],
    ["008", "한글\tABC", ""],
    ["009", "", "tail"],
]
MATRIX = re.compile(rb"/T\d+ 1 Tf [\d.]+ 0 0 [\d.]+ ([\d.]+) ([\d.]+) Tm <")


def table_bytes(extension, rows):
    output = io.StringIO(newline="")
    csv.writer(output, delimiter=SEPARATORS[extension]).writerows(rows)
    return output.getvalue().encode("utf-8")


class SheetModelTests(unittest.TestCase):
    def test_blank_record_is_a_valid_upload(self):
        for extension in SEPARATORS:
            source = table_bytes(extension, [[]])
            filename = f"empty.{extension}"
            with self.subTest(extension=extension):
                self.assertEqual(prepare_upload(filename, source)[-1], source)
                for invalid in (b"", b"\xef\xbb\xbf", source + b'"unclosed', source + b"\x00"):
                    with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                        prepare_upload(filename, invalid)

    def test_model_keeps_literal_fields_and_addresses(self):
        for extension in ("csv", "tsv"):
            with self.subTest(extension=extension):
                model = sheet_layout.model(extension, table_bytes(extension, FIELDS))
                cells = {(cell["row"], cell["column"]): "".join(text for text, _ in cell["runs"])
                         for cell in model["cells"]}
                self.assertEqual(cells, {(row, column): value for row, record in enumerate(FIELDS)
                                         for column, value in enumerate(record) if value})
                used = {font for cell in model["cells"] for _, font in cell["runs"]}
                self.assertLessEqual(used, set(range(len(model["fonts"]))))

    def test_model_rejects_text_it_cannot_shape(self):
        for label, value in (("right-to-left", "שלום"), ("combining", "e\u0301"), ("control", "a\x0bb"),
                             ("unassigned", "\u2fff\U000e0001")):
            with self.subTest(label=label), self.assertRaises(sheet_layout.UnsupportedSheet):
                sheet_layout.model("csv", table_bytes("csv", [[value]]))
        with patch.object(sheet_layout, "TEXT_LIMIT", 3), self.assertRaises(sheet_layout.UnsupportedSheet):
            sheet_layout.model("csv", b"ab,cd\r\n")

    def test_quoted_tab_uses_a_font_with_a_space_glyph(self):
        faces = [({"path": "latin"}, set(map(ord, " PZ"))), ({"path": "cjk"}, {ord("한")})]
        with patch.object(sheet_layout, "regular_faces", return_value=iter(faces)):
            model = sheet_layout.model("tsv", table_bytes("tsv", [["한\t한", "Z"]]))
        first, neighbor = model["cells"]
        self.assertEqual((first["row"], first["column"], first["runs"]),
                         (0, 0, [("한", 1), ("\t", 0), ("한", 1)]))
        self.assertEqual((neighbor["row"], neighbor["column"], neighbor["runs"]),
                         (0, 1, [("Z", 0)]))


@unittest.skipUnless(preview.docx_layout_worker(), "Build the Rust helper for CSV and TSV rendering checks")
class SheetPreviewTests(unittest.TestCase):
    def setUp(self):
        evidence = os.environ.get("GITDOC_SHEET_RUST_EVIDENCE")
        if evidence:
            Path(evidence).mkdir(parents=True, exist_ok=True)
            self.root = Path(tempfile.mkdtemp(dir=evidence, prefix="sheet-layout-"))
        else:
            self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="sheet-layout-")))
        cache = self.root / "previews"
        cache.mkdir()
        self.enterContext(patch.object(preview, "CACHE", cache))
        self.enterContext(patch.object(bridge, "CACHE", cache))
        self.enterContext(patch.object(store, "DATABASE", self.root / "synthetic.sqlite3"))
        self.enterContext(document_repository())
        self.searches = 0
        self.layouts = 0
        executable, run = preview.executable, subprocess.run

        def find(name, *args):
            if name == "soffice":
                self.searches += 1
                raise preview.PreviewError("미리보기 도구 soffice을 찾을 수 없습니다.")
            return executable(name, *args)

        def observe(args, *positional, **kwargs):
            self.layouts += "--layout-sheet" in map(str, args)
            return run(args, *positional, **kwargs)

        self.enterContext(patch.object(preview, "executable", side_effect=find))
        self.enterContext(patch.object(subprocess, "run", observe))
        render_trace.events(clear=True)
        preview.conversion_log(clear=True)

    def register(self, name, data):
        source = self.root / name
        source.write_bytes(data)
        doc = bridge.register(source, "Synthetic table")
        return doc, bridge.detail(doc, "main")["branch"]["head_id"]

    def content(self, doc, identity):
        with store.database(readonly=True) as db:
            return bridge.item(db, doc, identity, "content")["content"]

    def characters(self, page):
        """Text matrix origin of every character, in reading order."""
        return [tuple(map(float, match)) for match in MATRIX.findall(page.get_contents().get_data())]

    def check_desktop_pages(self, doc, version, path, page_count):
        view = bridge.view(doc, [version], mode="pages")
        self.assertEqual((view["paths"], view["counts"]), ([str(path)], [page_count]))
        self.assertEqual(view["pairs"], [[page] for page in range(1, page_count + 1)])
        self.assertTrue(view["delimited_pages"])
        for (number,) in view["pairs"]:
            before = len(render_trace.events())
            raster = bridge.font_raster(view["paths"][0], number, prefer_pdfium=view["delimited_pages"])
            backends = [event["backend"] for event in render_trace.events()[before:]
                        if event["name"] == "raster"]
            self.assertEqual(backends, ["pdfium"], f"desktop page {number}")
            with Image.open(raster) as image:
                # Require ink in the sheet body, excluding the page-number band.
                width, height = image.size
                body = image.crop((0, height // 12, width, height * 9 // 10)).convert("L")
                self.assertLess(body.getextrema()[0], 128, f"empty desktop page {number}")

    def test_every_entry_point_prints_fields_without_office(self):
        import app
        import docvers
        import mcp_server

        web = app.app.test_client()
        for extension in ("csv", "tsv"):
            with self.subTest(extension=extension):
                source = table_bytes(extension, FIELDS)
                doc, base = self.register(f"fields.{extension}", source)
                before = self.layouts
                path = Path(bridge.print_preview(doc, base)["path"])
                self.assertEqual(bridge.print_preview(doc, base)["path"], str(path))
                data = path.read_bytes()
                self.check_desktop_pages(doc, base, path, 1)

                prefix = f"/documents/{doc}/versions/{base}/preview"
                info = web.get(prefix)
                self.assertEqual(info.status_code, 200, info.get_data(as_text=True))
                self.assertEqual((info.json["pages"], info.json["requires_poppler"]), (1, False))
                with web.get(prefix + "/export.pdf") as exported:
                    self.assertEqual(exported.data, data)
                target = self.root / f"mcp-{extension}.pdf"
                mcp_server.export_document(document_id=doc, version_id=base, output_path=str(target))
                self.assertEqual(target.read_bytes(), data)
                cli_target = self.root / f"cli-{extension}.pdf"
                args = dict(document_id=doc, version_id=base, output_path=str(cli_target))
                with patch.object(sys, "argv", ["docvers", "tool", "export_document", "--json", json.dumps(args)]):
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(docvers.main(), 0)
                self.assertEqual(cli_target.read_bytes(), data)
                bridge.save_file(doc, base, self.root / f"desktop-{extension}.pdf", "pdf", overwrite=False)
                self.assertEqual((self.root / f"desktop-{extension}.pdf").read_bytes(), data)

                png = preview.pdfium_png(path, 1)
                (self.root / f"{extension}.png").write_bytes(png)
                self.assertEqual(self.layouts, before + 1)
                self.assertEqual(self.content(doc, base), source)
                self.check_positions(path)
        self.assertEqual(self.searches, 0)
        self.assertEqual(preview.conversion_log(), [])
        self.assertNotIn("office_converter_called", {event["name"] for event in render_trace.events()})

    def check_positions(self, path):
        page, = PdfReader(path).pages
        self.assertIn("한글\tABC", page.extract_text())
        placed = self.characters(page)
        rows, columns, used = {}, {}, 0
        for row, record in enumerate(FIELDS):
            for column, value in enumerate(record):
                length = len(value.replace("\n", ""))
                if not length:
                    continue
                cell = placed[used:used + length]
                used += length
                columns.setdefault(column, set()).add(cell[0][0])
                rows.setdefault(row, set()).update(y for _, y in cell)
                self.assertEqual(len({y for _, y in cell}), value.count("\n") + 1, value)
        self.assertEqual(used, len(placed))
        self.assertEqual([len(lefts) for lefts in columns.values()], [1, 1, 1])
        lefts = [min(columns[column]) for column in range(3)]
        self.assertEqual(lefts, sorted(lefts))
        for upper, lower in zip(range(3), range(1, 4)):
            self.assertGreater(min(rows[upper]), max(rows[lower]))

    def test_pages_run_down_then_right_and_skip_empty_pages(self):
        long = [[str(number)] for number in range(120)]
        wide = [["M" * 45, "W" * 40]] + [["left", "right"] for _ in range(59)]
        sparse = [["top"]] + [[""] for _ in range(150)] + [["bottom"]]
        for name, rows, expected in (
            ("long", long, [53, 53, 14]), ("wide", wide, [53, 7, 53, 7]),
            ("sparse", sparse, [1, 1]), ("empty", [[]], [0]),
        ):
            with self.subTest(name=name):
                doc, base = self.register(f"{name}.csv", table_bytes("csv", rows))
                path = Path(bridge.print_preview(doc, base)["path"])
                pages = PdfReader(path).pages
                self.assertEqual([len({y for _, y in self.characters(page)}) for page in pages], expected)
                if name == "wide":
                    self.check_desktop_pages(doc, base, path, 4)
        self.assertEqual(self.searches, 0)

    def test_text_that_does_not_fit_keeps_the_existing_converter(self):
        for name, value in (("wide", "M" * 200), ("rtl", "שלום")):
            with self.subTest(name=name):
                source = table_bytes("csv", [["id", value]])
                doc, base = self.register(f"{name}.csv", source)
                target = self.root / f"{name}.pdf"
                before = self.searches
                render_trace.events(clear=True)
                with self.assertRaisesRegex(preview.PreviewError, "soffice"):
                    bridge.save_file(doc, base, target, "pdf", overwrite=False)
                self.assertEqual(self.searches, before + 1)
                self.assertIn("sheet_reader_fallback", {event["name"] for event in render_trace.events()})
                self.assertFalse(target.exists())
                self.assertEqual(self.content(doc, base), source)


if __name__ == "__main__":
    unittest.main()
