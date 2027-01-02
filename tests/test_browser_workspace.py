import io
import os
import re
import runpy
import unittest
from contextlib import ExitStack, closing, contextmanager
from ctypes import c_ubyte, c_ushort
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from unicodedata import normalize
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.actions import JavaScript
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, RectangleObject, TextStringObject,
)
from pypdfium2 import PdfDocument, raw

from app import aligned_tables, app, approval_token, workbook_token
from browser_scroll_fixtures import make_print_sheet, reader_fixture, verify_print_dialog, write_fixture_pdf
from browser_viewer import STORE_ID, WORKSPACE_PREFIX, viewer_ports, viewer_url, workspace_port
from delimited import TABLE_NAME, table_rows
from desktop.bridge import desktop_workspace, open_browser_view
import app as web
from desktop import bridge
from gitdoc import bootstrap
from gitdoc.application.use_cases import history
from gitdoc.application.use_cases.revisions import register_initial
from qa.engine_contracts.memory_revisions import MemoryRevisions
from qa.engine_contracts.pdf_raster import synthetic_pdf
from gitdoc.domain.layout import NATIVE_ENGINE, LayoutFallback, LayoutOutcome, fallback
import preview
from uploads import prepare_upload
from workflow import save_proposal


@contextmanager
def browser_repository():
    repo = MemoryRevisions()

    def version(db, document, version_id, fields=""):
        return db.version(document, version_id, content="content" in fields)

    def branches(db, document):
        return [
            dict(branch, number=repo.versions[branch["head_id"]]["number"],
                 pending=sum(row["status"] == "pending" for row in repo.history(branch)))
            for (document_id, _), branch in db.branches.items() if document_id == document
        ]

    def set_policy(enabled):
        repo.policy = enabled

    with ExitStack() as patches:
        patches.enter_context(patch.object(bootstrap, "revision_transaction", repo.transaction))
        patches.enter_context(patch.multiple(bridge, database=lambda **options: repo.transaction(),
                                             desktop_review_enabled=lambda db: db.policy))
        mocks = dict(
            database=lambda **options: repo.transaction(),
            find_document=lambda db, document: db.documents.get(document),
            find_version=version,
            read_comparison_version=version,
            resolve_view_branch=history.view_branch,
            read_full_history=history.read_history,
            comparison_history=history.comparison_history,
            branch_list=branches,
            search_documents=lambda db, query: [],
            desktop_review_enabled=lambda db: db.policy,
            set_desktop_review=set_policy,
        )
        patches.enter_context(patch.multiple(web, **mocks))
        save = patches.enter_context(patch.object(web, "save_document_edit", wraps=web.save_document_edit))
        yield repo, save


class BrowserWorkspaceTests(unittest.TestCase):
    def test_reader_fixture_serves_hangul_preview_and_comparison_without_engines(self):
        with TemporaryDirectory() as directory, reader_fixture(Path(directory)) as (routes, hwp):
            current, comparison = routes["hwp"]
            path = urlsplit(current)
            version, = parse_qs(path.query)["version"]
            preview = f"{path.path}/versions/{version}/preview"
            with app.test_client() as client:
                for url in (current, comparison):
                    response = client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(hwp["title"], response.get_data(as_text=True))
                response = client.get(preview)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["pages"], hwp["pages"])
                response = client.get(f"{preview}/{hwp['pages']}.png")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "image/png")

                reflow = routes["reflow"]
                response = client.get(reflow)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"data-pdf-changes", response.data)
                changes = reflow.replace("/compare?", "/pdf-page-changes?")
                # TAIL only moved to page 2, so the inserted lines are the only marks.
                for pages, expected in (("left=1&right=1", ["ADD1", "ADD2"]), ("left=0&right=2", [])):
                    response = client.get(f"{changes}&{pages}")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual([target["text"] for _, target in response.json["marks"]], expected)

    def test_workbook_print_uses_paginated_layout_without_replacing_preview(self):
        with TemporaryDirectory() as folder, browser_repository():
            fixture = Path(folder) / "print-settings.xlsx"
            make_print_sheet(fixture, changed=False)
            doc, version = bootstrap.register_document("Print settings", prepare_upload(fixture.name, fixture.read_bytes()))
            # The distinct paths stand in for Calc's sheet preview and paginated export.
            paths = [Path(folder) / name for name in ("sheet.pdf", "print.pdf")]
            for path, count in zip(paths, (1, 2)):
                writer = PdfWriter()
                for index in range(count):
                    page = writer.add_blank_page(840, 594)
                    if count == 2:
                        # The second page has more blank space. Both sheets must print at the same scale.
                        inset = 44 if index == 0 else 60
                        body = DecodedStreamObject()
                        body.set_data(f"{inset} {inset} {840 - 2 * inset} {594 - 2 * inset} re f\n".encode("ascii"))
                        page.replace_contents(body)
                if count == 2:
                    writer.add_outline_item("Second print page", 1)
                    writer.add_open_action(JavaScript("app.alert('synthetic fixture');"))
                    writer.add_js("app.alert('synthetic document script');")
                    writer.create_viewer_preferences().print_pagerange = ArrayObject([NumberObject(1), NumberObject(1)])
                writer.write(path)

            url = f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{version}/preview"
            with app.test_client() as client, patch("app.preview_version", return_value=paths[0]), \
                    patch("app.workbook_print_path", return_value=paths[1]), \
                    patch("app.preview_png", return_value=b"page") as raster:
                self.assertEqual(client.get(url).json["pages"], 1)
                info = client.get(url + "?print=1").json
                self.assertEqual(info["dimensions"], [[840, 594], [840, 594]])
                self.assertEqual(info["pdf"], url + "/export.pdf?print=1")
                self.assertEqual(info["print_dialog_pdf"], url + "/print-dialog.pdf")
                self.assertNotIn("print_dialog_pdf", client.get(url).json)
                self.assertEqual(client.get(url + "/2.png").status_code, 404)
                self.assertEqual(client.get(url + "/2.png?print=1").data, b"page")
                raster.assert_called_once_with(paths[1], 2, prefer_pdfium=True)
                with client.get(info["pdf"]) as print_pdf:
                    self.assertEqual(print_pdf.mimetype, "application/pdf")
                    self.assertEqual(print_pdf.data, paths[1].read_bytes())
                    self.assertTrue(print_pdf.headers["Content-Disposition"].startswith("inline;"))
                    self.assertIn("frame-ancestors 'none'; object-src 'none';",
                                  print_pdf.headers["Content-Security-Policy"])
                with client.get(info["pdf"] + "&download=1") as download:
                    self.assertTrue(download.headers["Content-Disposition"].startswith("attachment;"))
                    self.assertEqual(download.data, paths[1].read_bytes())
                with client.get(url + "/export.pdf") as preview_pdf:
                    self.assertIn("frame-ancestors 'none';", preview_pdf.headers["Content-Security-Policy"])
                with client.get(info["print_dialog_pdf"]) as native_print:
                    self.assertEqual(native_print.mimetype, "application/pdf")
                    self.assertTrue(native_print.headers["Content-Disposition"].startswith("inline;"))
                    # Safari's plugin wrapper needs the object and inline style allowances.
                    self.assertEqual(native_print.headers["Content-Security-Policy"],
                                     "default-src 'none'; object-src 'self'; style-src 'unsafe-inline'; "
                                     "frame-ancestors 'self'; form-action 'none'; base-uri 'none'")
                    pdf = PdfReader(io.BytesIO(native_print.data))
                    self.assertEqual(len(pdf.pages), 2)
                    fit_scale = 684 / (840 - 2 * 42)
                    for page in pdf.pages:
                        self.assertEqual(page.cropbox, page.mediabox)
                        self.assertAlmostEqual(float(page.cropbox.left), 42 * fit_scale, places=3)
                        self.assertAlmostEqual(float(page.cropbox.width), 684, places=3)
                        self.assertAlmostEqual(float(page.cropbox.height), (594 - 2 * 42) * fit_scale, places=3)
                    with PdfDocument(native_print.data) as fitted:
                        for index, inset in enumerate((44, 60)):
                            with closing(fitted[index]) as page:
                                box = page.get_bbox()
                                left, bottom, right, top = next(page.get_objects()).get_bounds()
                                for clearance in (left - box[0], bottom - box[1], box[2] - right, box[3] - top):
                                    self.assertAlmostEqual(clearance, (inset - 42) * fit_scale, places=3)
                    self.assertNotIn("/OpenAction", pdf.root_object)
                    self.assertNotIn("/ViewerPreferences", pdf.root_object)
                    scripts = pdf.root_object["/Names"]["/JavaScript"]["/Names"]
                    self.assertEqual(len(scripts), 2)
                    action = scripts[1].get_object()
                    self.assertEqual(action["/S"], "/JavaScript")
                    self.assertEqual(action["/JS"], "this.print();")
                    self.assertEqual(pdf.get_destination_page_number(pdf.outline[0]), 1)
                styles = client.get(url + "/print.css?print=1")
                self.assertEqual(styles.mimetype, "text/css")
                self.assertIn("style-src 'self';", styles.headers["Content-Security-Policy"])
                self.assertRegex(styles.text, r"^@page \{ size: 840(\.0)?pt 594(\.0)?pt; margin: 0; \}")
                self.assertEqual(styles.text.count("@page gitdoc-print-"), 1)
                self.assertEqual(styles.text.count(".print-page:nth-child("), 2)

    def test_safari_print_fits_mixed_pages_using_visible_bounds_and_keeps_rotation(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "mixed.pdf"
            writer = PdfWriter()
            writer.add_blank_page(480, 700)
            landscape = writer.add_blank_page(600, 820).rotate(90)
            # A crop box can extend beyond the visible page on either axis.
            landscape.mediabox = RectangleObject((0, 60, 600, 880))
            landscape.cropbox = RectangleObject((50, 20, 650, 760))
            landscape[NameObject("/UserUnit")] = NumberObject(2)
            body = DecodedStreamObject()
            # Fill the 2-point border as a ring. PDFium's bounds for a stroked path can exceed its ink.
            body.set_data(b"61 71 528 678 re 63 73 524 674 re f*\n")
            landscape.replace_contents(body)
            writer.add_blank_page(320, 240)
            writer.write(path)
            url = f"{WORKSPACE_PREFIX}/documents/1/versions/1/preview"
            with app.test_client() as client, patch("app.document_preview",
                    return_value=({"filename": path.name, "extension": "pdf", "sha256": "synthetic"}, path, None)):
                self.assertEqual(client.get(url + "?print=1").json["dimensions"],
                                 [[480, 700], [1400, 1100], [320, 240]])
                self.assertIn("size: 1400.0pt 1100.0pt;", client.get(url + "/print.css?print=1").text)
                with client.get(url + "/export.pdf?print=1&download=1") as original:
                    self.assertEqual(original.data, path.read_bytes())
                with client.get(url + "/print-dialog.pdf") as response:
                    self.assertEqual(response.status_code, 200)
                    fitted = response.data

            pages = list(PdfReader(io.BytesIO(fitted)).pages)
            self.assertEqual([page.rotation for page in pages], [0, 90, 0])
            self.assertTrue(all(page.user_unit == 1 for page in pages))
            landscape_scale = 504 / 550
            expected_boxes = ((480 * 684 / 700, 684), (504, 700 * landscape_scale), (320, 240))
            for page, (width, height) in zip(pages, expected_boxes, strict=True):
                self.assertEqual(page.mediabox, page.cropbox)
                self.assertAlmostEqual(float(page.cropbox.width), width, places=3)
                self.assertAlmostEqual(float(page.cropbox.height), height, places=3)
            self.assertAlmostEqual(float(pages[1].cropbox.left), 50 * landscape_scale, places=3)
            self.assertAlmostEqual(float(pages[1].cropbox.bottom), 60 * landscape_scale, places=3)
            with PdfDocument(fitted) as pdf, closing(pdf[1]) as page:
                bounds = page.get_bbox()
                left, bottom, right, top = next(page.get_objects()).get_bounds()
                for clearance in (left - bounds[0], bottom - bounds[1], bounds[2] - right, bounds[3] - top):
                    self.assertAlmostEqual(clearance, 11 * landscape_scale, places=3)

    def test_print_dialog_check_reports_page_text_and_paper_errors(self):
        first = (480, 680, [("PRINT PAGE 1", 38, 600)])
        second = (680, 480, [("PRINT PAGE 2", 38, 400)])
        with TemporaryDirectory() as folder:
            source, response = (Path(folder) / name for name in ("original.pdf", "dialog.pdf"))
            write_fixture_pdf(source, [first, second], framed=True)
            write_fixture_pdf(response, [first, second], framed=True)
            self.assertEqual(verify_print_dialog(response, source, framed=True), [[480, 680], [680, 480]])
            for pages, message in (
                ([first], "has 1 pages, expected 2"),
                ([first, (680, 480, [("PRINT PAGE", 38, 400)])], "page 2 has different text"),
                ([(612, 792, first[2]), second], "page 1 paper is 612.00 × 792.00 pt"),
                ([(480, 680, [("PRINT PAGE 1", 440, 600)]), second], "page 1 content is outside the paper"),
            ):
                with self.subTest(message):
                    write_fixture_pdf(response, pages)
                    with self.assertRaisesRegex(ValueError, message):
                        verify_print_dialog(response, source)
            response.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "response is empty"):
                verify_print_dialog(response, source)

    def test_print_pages_render_unembedded_fonts_and_forms_without_poppler(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "unembedded.pdf"
            writer = PdfWriter()
            for number, size in enumerate(((480, 700), (700, 480)), 1):
                text = f"BT /F1 32 Tf 60 400 Td (B PAGE {number}) Tj ET".encode("ascii")
                writer.append(io.BytesIO(synthetic_pdf(text, size=size)))
            # A saved form value must stay visible on the printed page.
            appearance = DecodedStreamObject()
            appearance.set_data(b"0 0 1 rg 0 0 100 40 re f")
            appearance.update({
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Form"),
                NameObject("/BBox"): RectangleObject((0, 0, 100, 40)),
                NameObject("/Resources"): DictionaryObject(),
            })
            field = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/FT"): NameObject("/Tx"),
                NameObject("/T"): TextStringObject("value"),
                NameObject("/F"): NumberObject(4),
                NameObject("/Rect"): RectangleObject((100, 200, 200, 240)),
                NameObject("/AP"): DictionaryObject({NameObject("/N"): writer._add_object(appearance)}),
            }))
            writer.pages[0][NameObject("/Annots")] = ArrayObject([field])
            writer.root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): ArrayObject([field])})
            writer.write(path)

            self.assertTrue(preview.requires_poppler(path))
            url = f"{WORKSPACE_PREFIX}/documents/1/versions/1/preview"
            missing = preview.PreviewError("pdftoppm is not installed")
            with app.test_client() as client, patch("preview.executable", side_effect=missing), \
                    patch("app.document_preview",
                          return_value=({"filename": path.name, "extension": "pdf", "sha256": "synthetic"}, path, None)):
                info = client.get(url + "?print=1").json
                self.assertEqual(info["dimensions"], [[480, 700], [700, 480]])
                images = []
                for number, (width, height) in enumerate(info["dimensions"], 1):
                    # Comparisons request Poppler explicitly, so cover that route too.
                    for query in ("print=1", "renderer=poppler"):
                        response = client.get(f"{url}/{number}.png?{query}")
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.mimetype, "image/png")
                        with Image.open(io.BytesIO(response.data)) as page:
                            image = page.convert("RGB")
                        self.assertEqual(max(image.size), 1650)
                        self.assertEqual(image.width > image.height, width > height)
                        scale = 1650 / max(width, height)
                        text = image.crop([round(value * scale) for value in (50, height - 440, 300, height - 390)])
                        self.assertLess(text.convert("L").getextrema()[0], 100)
                        images.append(image)
                scale = 1650 / 700
                for image in images[:2]:
                    self.assertEqual(image.getpixel((round(150 * scale), round((700 - 220) * scale))), (0, 0, 255))

    def test_native_hangul_print_pdfs_keep_sparse_table_values_searchable(self):
        font_path = Path(__file__).resolve().parents[1] / "assets/fonts/nanummyeongjo/NanumMyeongjo-Regular.ttf"
        font_bytes = font_path.read_bytes()
        data = (c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)
        markers = ("123", "246")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "hangul-layout.pdf"
            with PdfDocument.new() as pdf:
                font = raw.FPDFText_LoadFont(pdf, data, len(data), raw.FPDF_FONT_TRUETYPE, 1)
                self.assertTrue(font)
                try:
                    for marker in markers:
                        with closing(pdf.new_page(595.28, 841.89)) as page:
                            # Skia's laid-out pages can paint a separate object for each glyph.
                            for text, x, y, advance in (("인쇄 검수", 85, 735, 12), (marker, 365, 716, 7.44),
                                                        ("인쇄 끝", 85, 689, 12)):
                                for index, char in enumerate(text):
                                    if char == " ":
                                        continue
                                    glyph = raw.FPDFPageObj_CreateTextObj(pdf, font, 12)
                                    self.assertTrue(glyph)
                                    raw.FPDFPage_InsertObject(page, glyph)
                                    self.assertTrue(raw.FPDFText_SetText(glyph, (c_ushort * 2)(ord(char), 0)))
                                    raw.FPDFPageObj_Transform(glyph, 1, 0, 0, 1, x + index * advance, y)
                            page.gen_content()
                    pdf.save(path)
                finally:
                    raw.FPDFFont_Close(font)

            item = {"filename": "print.hwp", "extension": "hwp"}
            url = f"{WORKSPACE_PREFIX}/documents/1/versions/1/preview"
            with app.test_client() as client, patch(
                "app.document_preview", return_value=(item, path, LayoutOutcome(NATIVE_ENGINE)),
            ):
                with client.get(url + "/export.pdf") as response:
                    self.assertEqual(response.data, path.read_bytes())
                outputs = (("/export.pdf?print=1&download=1", "original-size.pdf", 841.89),
                           ("/print-dialog.pdf", "system-print.pdf", 684))
                for route, filename, height in outputs:
                    with self.subTest(route=route), client.get(url + route) as response:
                        self.assertEqual(response.status_code, 200)
                        written = Path(folder) / filename
                        written.write_bytes(response.data)
                        self.assertEqual(preview.unembedded_fonts(written), {})
                        pages = PdfReader(io.BytesIO(response.data)).pages
                        self.assertEqual(len(pages), 2)
                        with PdfDocument(response.data) as pdf:
                            for index, marker in enumerate(markers):
                                self.assertAlmostEqual(float(pages[index].mediabox.height), height, places=2)
                                with closing(pdf[index]) as page, closing(page.get_textpage()) as text:
                                    self.assertIn("인쇄 검수", text.get_text_range())
                                    with closing(text.search(marker)) as match:
                                        self.assertIsNotNone(match.get_next())
                                        self.assertIsNone(match.get_next())

    def test_hangul_print_without_native_engine_uses_complete_direct_pdf(self):
        a4, letter = (595.28, 841.89), (612, 792)
        cases = (
            ("direct", [a4, a4], True),
            ("missing page", [a4], False),
            ("different paper", [a4, letter], False),
            ("direct failure", None, False),
        )
        item = {"filename": "print.hwp", "extension": "hwp", "sha256": "synthetic", "content": b"synthetic hwp"}
        layout = fallback(LayoutFallback.ENGINE_UNAVAILABLE)
        url = f"{WORKSPACE_PREFIX}/documents/1/versions/1/preview"

        def write_pages(path, sizes, label):
            writer = PdfWriter()
            for number, size in enumerate(sizes, 1):
                text = f"BT /F1 32 Tf 60 400 Td ({label} PAGE {number}) Tj ET".encode("ascii")
                writer.append(io.BytesIO(synthetic_pdf(text, size=size)))
            writer.write(path)

        for name, direct_sizes, uses_direct in cases:
            with self.subTest(name), TemporaryDirectory() as folder:
                def convert(args, *_):
                    direct = args[args.index("--backend") + 1] == "direct" if "--backend" in args else False
                    if direct and direct_sizes is None:
                        raise preview.PreviewError("synthetic direct failure")
                    write_pages(args[args.index("-o") + 1], direct_sizes if direct else [a4, a4],
                                "DIRECT" if direct else "DEFAULT")

                with app.test_client() as client, patch("preview.CACHE", Path(folder)), \
                        patch("preview.rhwp_command", return_value="rhwp"), \
                        patch("preview.run_converter", side_effect=convert) as converter, \
                        patch.object(bootstrap, "saved_hangul_preview_pdf", return_value=(None, layout)), \
                        patch("app.database"), patch("app.version", return_value=item):
                    with client.get(url + "/export.pdf") as response:
                        self.assertIn("DEFAULT PAGE 1", PdfReader(io.BytesIO(response.data)).pages[0].extract_text())
                    # Previews outside printing keep the default backend.
                    self.assertEqual(converter.call_count, 1)
                    expected = "DIRECT" if uses_direct else "DEFAULT"
                    for route in ("/export.pdf?print=1&download=1", "/print-dialog.pdf"):
                        with client.get(url + route) as response:
                            self.assertEqual(response.status_code, 200)
                            pages = PdfReader(io.BytesIO(response.data)).pages
                            self.assertEqual(len(pages), 2)
                            for number, page in enumerate(pages, 1):
                                self.assertIn(f"{expected} PAGE {number}", page.extract_text())
                            if "download=1" in route:
                                self.assertEqual(response.headers["X-GitDoc-Layout"],
                                                 "rhwp-pdf; fallback=engine_unavailable")
                                for page in pages:
                                    self.assertAlmostEqual(float(page.mediabox.width), a4[0], places=2)
                                    self.assertAlmostEqual(float(page.mediabox.height), a4[1], places=2)

    def test_calc_print_export_keeps_saved_page_settings(self):
        with TemporaryDirectory() as folder, patch("preview.executable", return_value="soffice"), \
                patch("preview.run_office_converter") as converter:
            for paginated, expected in ((True, "pdf:calc_pdf_Export"), (False, "SinglePageSheets")):
                target = Path(folder) / str(paginated)
                target.mkdir()
                preview.convert_office(target / "fixture.xlsx", "xlsx", {}, page_range=None,
                                       hidden_slides=False, paginated_sheet=paginated)
                options = converter.call_args.args[1]
                filter_value = options[options.index("--convert-to") + 1]
                if paginated:
                    self.assertEqual(filter_value, expected)
                else:
                    self.assertIn(expected, filter_value)

    def test_workspace_label_composes_a_decomposed_database_filename(self):
        title = "커서 동작 확인"
        path = Path(normalize("NFD", title) + ".sqlite3")
        self.assertNotEqual(path.stem, title)
        with patch("browser_viewer.DATABASE", path), patch("desktop.bridge.database"):
            self.assertEqual(desktop_workspace()["workspace_name"], title)
            with app.test_client() as client:
                workspace = client.get(f"{WORKSPACE_PREFIX}/healthz").json
                self.assertEqual(workspace["workspace_name"], title)
                self.assertEqual(workspace["workspace_id"], STORE_ID)

    def test_workspace_mount_keeps_links_scoped_and_rejects_a_foreign_store(self):
        with app.test_client() as client:
            response = client.get(f"{WORKSPACE_PREFIX}/static/app.css")
            self.assertEqual(response.status_code, 200)
            response.close()
            self.assertEqual(client.get(f"{WORKSPACE_PREFIX}/healthz").json["workspace_id"], STORE_ID)
            self.assertEqual(client.get("/workspace/foreign/documents/1").status_code, 404)
            with patch("app.search_documents", return_value=[]), patch("app.database"), \
                    patch("app.desktop_review_enabled", return_value=False):
                library = client.get(f"{WORKSPACE_PREFIX}/").get_data(as_text=True)
                self.assertIn(f'href="{WORKSPACE_PREFIX}/static/app.css"', library)
                self.assertIn('<form method="get"', library)
                self.assertIn(f'action="{WORKSPACE_PREFIX}/settings/review"', library)

    def test_web_viewer_limits_its_write_routes(self):
        self.assertEqual({rule.endpoint for rule in app.url_map.iter_rules() if "POST" in rule.methods},
                         {"approve", "paste_workbook", "review_setting"})
        with app.test_client() as client:
            self.assertEqual(client.post(f"{WORKSPACE_PREFIX}/documents/1/edit").status_code, 404)

    def test_web_paste_follows_the_shared_policy_and_requires_the_current_head(self):
        with browser_repository() as (repo, save):
            doc, base = register_initial(repo, "Range", prepare_upload("sample.tsv", b"a\tb\nc\td\n"))
            detail = f"{WORKSPACE_PREFIX}/documents/{doc}"
            endpoint = f"{detail}/versions/{base}/workbook/paste"
            headers = {"Origin": "http://localhost"}
            payload = {"branch": "main", "token": workbook_token(doc, base, "main"),
                       "sheet": TABLE_NAME, "cell": "A1", "clipboard": 'x\t"two\nlines"\n\tz'}
            with app.test_client() as client:
                library = client.get(f"{WORKSPACE_PREFIX}/").get_data(as_text=True)
                self.assertIn("수정안 검토 꺼짐", library)
                setting = f"{WORKSPACE_PREFIX}/settings/review"
                token = re.search(r'name="token" value="([0-9a-f]{64})"', library)[1]
                html = client.get(detail).get_data(as_text=True)
                self.assertIn("셀 범위 편집", html)
                self.assertIn(endpoint, html)
                self.assertEqual(client.post(endpoint, json=payload).status_code, 403)
                self.assertEqual(client.post(endpoint, json=dict(payload, token="0" * 64), headers=headers).status_code, 403)
                save.assert_not_called()
                result = client.post(endpoint, json=payload, headers=headers)
                self.assertEqual(result.status_code, 200)
                save.assert_called_once_with(doc, "main", base, {"operation": "paste_cells", "sheet": TABLE_NAME,
                                             "cell": "A1", "clipboard": payload["clipboard"]}, "셀 범위 편집",
                                             expected_mode="cell", use_workspace_policy=True)
                automatic = int(re.search(r"version=(\d+)", result.json["url"])[1])
                self.assertIn("data-workbook-paste-form", client.get(result.json["url"]).get_data(as_text=True))
                self.assertEqual(repo.documents[doc]["current_id"], automatic)
                self.assertEqual(repo.version(doc, automatic)["status"], "approved")
                self.assertEqual(client.post(endpoint, json=payload, headers=headers).status_code, 409)
                self.assertEqual(client.post(setting, data={"enabled": "on", "token": token}).status_code, 400)
                enabled = client.post(setting + "?return=reader&x=a%2Bb", data={"enabled": "on", "token": token},
                                      headers=headers)
                self.assertEqual(enabled.status_code, 303)
                self.assertEqual(enabled.headers["Location"], f"{WORKSPACE_PREFIX}/")
                self.assertTrue(desktop_workspace()["desktop_review"])
                endpoint = f"{detail}/versions/{automatic}/workbook/paste"
                payload.update(token=workbook_token(doc, automatic, "main"), cell="B2", clipboard="review")
                result = client.post(endpoint, json=payload, headers=headers)
                self.assertEqual(result.status_code, 200)
                self.assertNotIn("data-workbook-paste-form", client.get(result.json["url"]).get_data(as_text=True))
                draft = int(re.search(r"target=(\d+)", result.json["url"])[1])
                self.assertEqual(repo.documents[doc]["current_id"], automatic)
                self.assertEqual(repo.version(doc, draft)["status"], "pending")
                self.assertIn("검토 대기 1", client.get(detail).get_data(as_text=True))
                self.assertIn('class="reader-review"', client.get(f"{detail}?version={draft}").get_data(as_text=True))
                self.assertEqual(client.post(setting, data={"enabled": "off", "token": token}, headers=headers).status_code, 303)
                self.assertEqual(client.post(f"{detail}/versions/{draft}/approve",
                                             data={"base": automatic, "token": approval_token(doc, draft, automatic)},
                                             headers=headers).status_code, 303)
                self.assertEqual(client.post(endpoint, json=payload, headers=headers).status_code, 409)
            item = repo.version(doc, draft, content=True)
            self.assertEqual((item["extension"], item["base_id"]), ("tsv", automatic))
            self.assertEqual(table_rows("tsv", item["content"]), [["x", "two\nlines"], ["", "review"]])
            self.assertEqual(len(repo.history(repo.branch(doc, "main"))), 3)

    def test_web_approval_uses_the_same_head_when_desktop_review_is_off(self):
        with browser_repository() as (repo, _):
            doc, base = register_initial(repo, "Local document", prepare_upload("sample.csv", b"old,value\n"))
            self.assertFalse(repo.policy)
            draft = save_proposal(doc, "main", base, prepare_upload("sample.csv", b"new,value\n"), "change")
            stale = save_proposal(doc, "main", base, prepare_upload("sample.csv", b"stale,value\n"), "change")
            with app.test_client() as client:
                def compare(number):
                    return client.get(f"{WORKSPACE_PREFIX}/documents/{doc}/compare?base={base}&target={number}").get_data(as_text=True)

                def token(page):
                    return re.search(r'name="token" value="([0-9a-f]{64})"', page)[1]

                page = compare(draft)
                self.assertIn("검토 및 확정", page)
                self.assertIn(f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{draft}/approve", page)
                endpoint = f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{draft}/approve"
                payload = {"base": base, "token": token(page)}
                stale_token = token(compare(stale))
                self.assertEqual(client.post(endpoint, data={"base": base, "token": "0" * 64}).status_code, 400)
                self.assertEqual(client.post(endpoint, data=payload, headers={"Origin": "https://other.example"}).status_code, 400)
                approved = client.post(endpoint + "?x=a%2Bb&branch=discard",
                                       data=payload, headers={"Origin": "http://localhost"})
                self.assertEqual(approved.status_code, 303)
                self.assertEqual(approved.headers["Location"],
                                 f"{WORKSPACE_PREFIX}/documents/{doc}/compare?branch=main&base={base}&target={draft}")
                self.assertEqual(client.post(f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{stale}/approve",
                                             data={"base": base, "token": stale_token}).status_code, 409)
            self.assertEqual(repo.documents[doc]["current_id"], draft)
            self.assertEqual(repo.version(doc, stale)["status"], "pending")

    def test_page_viewer_links_the_preview_pdf_of_the_open_version(self):
        with browser_repository() as (repo, _), TemporaryDirectory() as directory:
            before, after = b"old,value\n", b"new,value\n"
            previews = {}
            for source, width in ((before, 200), (after, 300)):
                writer = PdfWriter()
                writer.add_blank_page(width, 200)
                path = Path(directory) / f"{width}.pdf"
                writer.write(path)
                previews[source] = path
            doc, base = register_initial(repo, "Table", prepare_upload("sample.csv", before))
            original, _ = register_initial(
                repo, "Original", prepare_upload("sample.pdf", previews[before].read_bytes()))
            draft = save_proposal(doc, "main", base, prepare_upload("sample.csv", after), "change")
            documents = f"{WORKSPACE_PREFIX}/documents"

            def convert(extension, digest, load_content):
                self.assertEqual(extension, "csv")
                return previews[load_content()]

            with patch("gitdoc.entrypoints.formats.preview_path", side_effect=convert), app.test_client() as client:
                for number, source in ((base, before), (draft, after)):
                    response = client.get(f"{documents}/{doc}?version={number}&view=pages")
                    self.assertEqual(response.status_code, 200)
                    menu = re.search(r'<details class="reader-more">(.+?)</details>',
                                     response.get_data(as_text=True), re.DOTALL)
                    self.assertIsNotNone(menu)
                    links = re.findall(r'<a href="([^"]+)">미리보기 PDF 열기', menu[1])
                    self.assertEqual(links, [f"{documents}/{doc}/versions/{number}/preview/export.pdf"])
                    with client.get(links[0]) as exported:
                        self.assertEqual((exported.status_code, exported.mimetype), (200, "application/pdf"))
                        self.assertIn("sample.pdf", exported.headers["Content-Disposition"])
                        self.assertEqual(exported.data, previews[source].read_bytes())
                sheet = client.get(f"{documents}/{doc}").get_data(as_text=True)
                self.assertNotIn("미리보기 PDF 열기", sheet)
                # A stored PDF already is its preview, so the original download is enough.
                page = client.get(f"{documents}/{original}").get_data(as_text=True)
                self.assertIn("원본 다운로드", page)
                self.assertNotIn("미리보기 PDF 열기", page)

    def test_row_key_comparison_preserves_the_original_cell_row(self):
        left = {"extension": "csv", "content": b"id,value\na,first\nb,second\n"}
        right = {"extension": "csv", "content": b"id,value\nb,second\na,updated\nc,new\n"}
        with patch("app.version", side_effect=[left, right]):
            rows, source = aligned_tables(None, 1, 2, 3, "id", include_source=True)
        self.assertEqual(rows[1][1], ["a", "updated"])
        self.assertEqual(source, [[1, 2, 3, None], [1, 3, 2, 4]])

    def test_foreground_entry_point_passes_loopback_and_selected_port_to_flask(self):
        # browser_viewer starts the published root launcher, which runs gitdoc.entrypoints.web.app.main.
        launcher = str(Path(__file__).resolve().parents[1] / "app.py")
        for environment, port in (({}, 8796), ({"DOCVERS_PORT": "48796"}, 48796)):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True), \
                    patch("gitdoc.entrypoints.web.app.initialize") as initialize, patch("flask.Flask.run") as serve:
                runpy.run_path(launcher, run_name="__main__")
                initialize.assert_called_once_with()
                serve.assert_called_once_with(host="127.0.0.1", port=port)

        for value in ("invalid", "0", "65536"):
            with self.subTest(value=value), patch.dict(os.environ, {"DOCVERS_PORT": value}), \
                    patch("gitdoc.entrypoints.web.app.initialize"), patch("flask.Flask.run") as serve:
                with self.assertRaises(ValueError):
                    runpy.run_path(launcher, run_name="__main__")
                serve.assert_not_called()

    def test_default_ports_are_ordered_and_wrap_at_end_of_dynamic_range(self):
        with patch.dict(os.environ, {}, clear=True), patch("browser_viewer.STORE_ID", "00003fff"):
            self.assertEqual(list(viewer_ports()), [8796, 65535, *range(49152, 49159)])

    def test_existing_viewer_is_reused_even_when_preferred_port_is_free(self):
        with patch.dict(os.environ, {}, clear=True), patch("browser_viewer.STORE_ID", "00003fff"), \
                patch("browser_viewer.viewer_status", side_effect=[None, True]) as status, \
                patch("browser_viewer.ensure_viewer") as start:
            self.assertEqual(workspace_port(), 65535)
            self.assertEqual([call.args[0] for call in status.call_args_list], [8796, 65535])
            start.assert_not_called()

    def test_occupied_default_leaves_first_free_alternate_for_startup(self):
        with patch.dict(os.environ, {}, clear=True), patch("browser_viewer.STORE_ID", "00003fff"), \
                patch("browser_viewer.viewer_status", side_effect=[False, None, None, *([False] * 6)]), \
                patch("browser_viewer.ensure_viewer", return_value=True) as start:
            self.assertEqual(workspace_port(), 65535)
            start.assert_called_once_with(65535)

    def test_occupied_fixed_port_has_no_fallback(self):
        with patch.dict(os.environ, {"DOCVERS_PORT": "48796"}), \
                patch("browser_viewer.viewer_status", return_value=False) as status, \
                patch("browser_viewer.ensure_viewer") as start:
            self.assertEqual(list(viewer_ports()), [48796])
            with self.assertRaisesRegex(ValueError, r"48796.*DOCVERS_PORT"):
                workspace_port()
            status.assert_called_once_with(48796)
            start.assert_not_called()

    def test_native_copy_uses_workspace_url_without_launching_browser(self):
        with patch("browser_viewer.workspace_port", return_value=8796), \
                patch("browser_viewer.webbrowser.open") as launch:
            result = open_browser_view(doc=1, ids=[2, 3], branch="main", page=5,
                                       change=2, open_tab=False)
            self.assertEqual(result, {"opened": False, "browser_url":
                             viewer_url("/documents/1/compare?base=2&target=3&branch=main&page=5&change=2")})
            self.assertIn(WORKSPACE_PREFIX, result["browser_url"])
            launch.assert_not_called()
