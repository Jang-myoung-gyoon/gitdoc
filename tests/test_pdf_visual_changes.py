import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from document_render import changed_regions, comparison_marks
from preview import pdfium_png
from qa.engine_contracts.pdf_raster import pdftoppm_double


def make_pdf(path, lines, shape=None, following_pages=()):
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for index, rows in enumerate((lines, *following_pages)):
        page = writer.add_blank_page(600, 800)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        commands = [f"BT /F1 14 Tf {color} rg 1 0 0 1 72 {y} Tm ({text}) Tj ET"
                    for text, y, color in rows]
        if shape is not None and index == 0:
            commands.append(f"{shape} rg 430 480 120 95 re f")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


class PdfVisualChangesTests(unittest.TestCase):
    black = "0 0 0"
    moved = ("First unchanged reference", "Second unchanged reference", "And the last unchanged reference")

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = tuple(Path(folder.name) / name for name in ("base.pdf", "target.pdf"))

    def references(self, shift=0, color=None):
        anchor = [("Reference list", 690, self.black)]
        tail = [(line, 656 - index * 34 - shift, color if index == 1 and color else self.black)
                for index, line in enumerate(self.moved)]
        return anchor, tail

    def render(self, base, target, shape=None):
        make_pdf(self.paths[0], base, "0.1 0.4 0.1" if shape else None)
        make_pdf(self.paths[1], target, shape)
        return [Image.open(BytesIO(pdfium_png(path, 1))).convert("RGB") for path in self.paths]

    def compare(self, images):
        return changed_regions(*images, (self.paths, (1, 1)))

    def test_inserted_reference_does_not_highlight_the_reflowed_lines(self):
        anchor, old = self.references()
        _, moved = self.references(shift=34)
        added = [("A genuinely new reference", 656, self.black)]
        images = self.render(anchor + old, anchor + added + moved)
        before = changed_regions(*images)
        after = self.compare(images)
        self.assertGreater(max(box[3] for box in before), 0.30)
        self.assertTrue(after)
        self.assertLess(max(box[3] for box in after), 0.21)
        reversed_regions = changed_regions(*reversed(images), (tuple(reversed(self.paths)), (1, 1)))
        self.assertEqual(reversed_regions, after)

    def test_a_small_raster_shift_in_identical_text_is_ignored(self):
        anchor, refs = self.references()
        _, nudged = self.references(shift=0.7)
        images = self.render(anchor + refs, anchor + nudged)
        self.assertTrue(changed_regions(*images))
        self.assertEqual(self.compare(images), [])

    def test_no_text_edit_does_not_hide_a_deliberate_move(self):
        anchor, old = self.references()
        _, moved = self.references(shift=34)
        images = self.render(anchor + old, anchor + moved)
        self.assertEqual(self.compare(images), changed_regions(*images))
        self.assertTrue(self.compare(images))

    def test_changed_text_color_and_graphics_still_show(self):
        anchor, old = self.references()
        _, moved = self.references(shift=34, color="0.75 0.1 0.1")
        added = [("A genuinely new reference", 656, self.black)]
        images = self.render(anchor + old, anchor + added + moved, shape="0.7 0.1 0.1")
        regions = self.compare(images)
        self.assertTrue(any(left <= 0.16 <= right and top <= 0.258 <= bottom
                            for left, top, right, bottom in regions))
        self.assertTrue(any(left <= 0.8 <= right and top <= 0.3 <= bottom
                            for left, top, right, bottom in regions))


class PagedTextChangesTests(unittest.TestCase):
    black = "0 0 0"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = tuple(Path(folder.name) / name for name in ("base.pdf", "target.pdf"))
        self.prepare_raster()

    def prepare_raster(self):
        # qa/engine_contracts/office_regressions overrides this to render with Poppler.
        self.enterContext(pdftoppm_double())

    def make_versions(self, before, after):
        for path, pages in zip(self.paths, (before, after)):
            positioned = [[(text, y, self.black) for text, y in page] for page in pages]
            make_pdf(path, positioned[0], following_pages=positioned[1:])

    def compare(self, *pair):
        result = comparison_marks(self.paths, pair or (1, 1))
        return [tuple(mark and mark["text"] for mark in entry) for entry in result["marks"]]

    def test_inline_insert_delete_and_replace(self):
        for before, after, expected in (
            ("abc", "aXbc", (None, "X")),
            ("aXbc", "abc", ("X", None)),
            ("aXc", "aYc", ("X", "Y")),
        ):
            with self.subTest(before=before, after=after):
                self.paths = tuple(path.with_name(f"{before}-{after}-{path.name}") for path in self.paths)
                self.make_versions([[(before, 690)]], [[(after, 660)]])
                self.assertEqual(self.compare(), [expected])
                marks, = comparison_marks(self.paths, (1, 1))["marks"]
                for mark in filter(None, marks):
                    self.assertEqual((mark["line"], mark["start"], mark["end"]), (1, 1, 2))

    def test_repeated_lines_and_following_page(self):
        self.make_versions(
            [[("HEAD", 700), ("SAME", 670), ("MIDDLE", 640), ("SAME", 610), ("END", 580)]],
            [[("HEAD", 700), ("SAME", 670), ("MIDDLE", 640), ("INSERTED", 610), ("SAME", 580)],
             [("END", 700)]],
        )
        self.assertEqual(self.compare(1, 1), [(None, "INSERTED")])
        self.assertEqual(self.compare(None, 2), [])

    def test_wrap_and_pagination_only(self):
        self.make_versions(
            [[("START END", 660), ("TAIL", 620)]],
            [[("START", 700), ("END", 670)], [("TAIL", 700)]],
        )
        self.assertEqual(self.compare(1, 1), [])
        self.assertEqual(self.compare(None, 2), [])

    def test_style_change_is_limited_to_the_corresponding_glyph(self):
        make_pdf(self.paths[0], [("abc", 690, self.black)])
        make_pdf(self.paths[1], [])
        # Different paint runs of the same line preserve the character offsets.
        writer = PdfWriter(clone_from=PdfReader(self.paths[1]))
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 14 Tf 0 0 0 rg 72 650 Td (a) Tj 1 0 0 rg (b) Tj 0 0 0 rg (c) Tj ET")
        writer.pages[0][NameObject("/Contents")] = writer._add_object(stream)
        writer.write(self.paths[1])
        self.assertEqual(self.compare(), [("b", "b")])

    def test_invisible_ocr_text_does_not_create_a_visible_change(self):
        make_pdf(self.paths[0], [("Same visible text", 690, self.black)])
        writer = PdfWriter(clone_from=PdfReader(self.paths[0]))
        original = writer.pages[0].get_contents().get_data()
        stream = DecodedStreamObject()
        stream.set_data(original + b"\nBT /F1 14 Tf 3 Tr 72 550 Td (OCR text) Tj ET")
        writer.pages[0][NameObject("/Contents")] = writer._add_object(stream)
        writer.write(self.paths[1])
        self.assertEqual(self.compare(), [])

    def test_graphic_changes_survive_text_reflow(self):
        make_pdf(self.paths[0], [("REUSE ME", 690, self.black)], "0 0.5 0")
        make_pdf(self.paths[1], [("REUSE ME", 650, self.black)], "0.5 0 0")
        result = comparison_marks(self.paths, (1, 1))
        self.assertEqual(len(result["regions"]), 1)
        left, _, right, _ = result["regions"][0]
        self.assertLess(left, 0.80)
        self.assertGreater(right, 0.88)
        self.assertGreater(left, 0.60)

    def test_two_additions_keep_separate_navigation_marks(self):
        self.make_versions(
            [[("HEAD", 700), ("KEEP", 650), ("TAIL", 600)]],
            [[("HEAD", 700), ("ADD1", 670), ("KEEP", 640), ("ADD2", 610), ("TAIL", 580)]],
        )
        self.assertEqual(self.compare(), [(None, "ADD1"), (None, "ADD2")])

    def test_web_and_desktop_use_the_same_side_specific_marks(self):
        import gitdoc_src  # noqa: F401
        import preview
        from gitdoc import bootstrap
        from gitdoc.entrypoints.desktop_bridge import server as desktop
        from gitdoc.entrypoints.web.app import app
        from qa.engine_contracts.document_repository import document_repository
        from uploads import load_local_file

        self.make_versions(
            [[("HEAD", 700), ("KEEP", 650), ("TAIL", 600)]],
            [[("HEAD", 700), ("ADD1", 670), ("KEEP", 640), ("ADD2", 610)], [("TAIL", 700)]],
        )
        base_bytes, target_bytes = (path.read_bytes() for path in self.paths)
        folder = self.paths[0].parent
        cache = folder / "previews"
        with document_repository(), patch.object(preview, "CACHE", cache), patch.object(desktop, "CACHE", cache):
            doc, base = bootstrap.register_document("Synthetic reflow", load_local_file(str(self.paths[0])))
            target = bootstrap.save_proposal(doc, "main", base, load_local_file(str(self.paths[1])), "Insert text")
            query = f"base={base}&target={target}"
            view = desktop.view(doc, [base, target])
            with app.test_client() as client:
                html = client.get(f"/documents/{doc}/compare?{query}")
                self.assertEqual(html.status_code, 200)
                self.assertIn(b"data-pdf-changes", html.data)
                alignment = client.get(f"/documents/{doc}/page-alignment?{query}").json
                self.assertEqual(alignment["pairs"], view["pairs"])
                selected = []
                for pair in view["pairs"]:
                    left, right = pair
                    response = client.get(f"/documents/{doc}/pdf-page-changes?{query}"
                                          f"&left={left or 0}&right={right or 0}")
                    self.assertEqual(response.status_code, 200)
                    native = desktop.pdf_changes(view["paths"], pair)
                    self.assertEqual(response.json["marks"], [list(mark) for mark in native["marks"]])
                    self.assertEqual(response.json["regions"], native["regions"])
                    selected.extend(mark[1]["text"] for mark in response.json["marks"])
                self.assertEqual(selected, ["ADD1", "ADD2"])
            # The MCP comparison tools report and draw the same document marks.
            from mcp_server import list_visual_changes
            from document_render import render_page

            expected = []
            for position, pair in enumerate(view["pairs"], 1):
                native = desktop.pdf_changes(view["paths"], pair)
                if native["regions"]:
                    expected.append((position, [list(box) for box in native["regions"]],
                                     [[side and list(side["box"]) for side in mark] for mark in native["marks"]]))
                info, _ = render_page(doc, [base, target], position, 600)
                self.assertEqual([list(box) for box in info["regions"]],
                                 [list(box) for box in native["regions"]])
            listed = list_visual_changes(doc, base, target)
            self.assertEqual(listed["failures"], [])
            self.assertEqual([(change["position"], [list(region["box"]) for region in change["regions"]],
                               [[side and list(side) for side in region["version_boxes"]]
                                for region in change["regions"]]) for change in listed["changes"]], expected)
            self.assertEqual([position for position, *_ in expected], [1])
            self.assertEqual(bootstrap.read_original(doc, base), base_bytes)
            self.assertEqual(bootstrap.read_original(doc, target), target_bytes)
        self.assertEqual(tuple(path.read_bytes() for path in self.paths), (base_bytes, target_bytes))
