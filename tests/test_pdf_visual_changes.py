import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from document_render import changed_regions
from preview import pdfium_png


def make_pdf(path, lines, shape=None):
    writer = PdfWriter()
    page = writer.add_blank_page(600, 800)
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    commands = [f"BT /F1 14 Tf {color} rg 1 0 0 1 72 {y} Tm ({text}) Tj ET"
                for text, y, color in lines]
    if shape is not None:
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
