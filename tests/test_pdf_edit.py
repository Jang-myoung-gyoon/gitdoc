import io
import unittest

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link, Text
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject,
    RectangleObject, TextStringObject,
)

from editing import edit_pdf, read_pdf_notes


def write(writer):
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def pdf_pages(data):
    return list(PdfReader(io.BytesIO(data)).pages)


class PdfEditTests(unittest.TestCase):
    def test_move_preserves_page_references_and_inherited_properties_after_reopen(self):
        writer = PdfWriter()
        moved = writer.add_blank_page(200, 400)
        middle = writer.add_blank_page(300, 500)
        writer.add_blank_page(400, 600)
        parent = moved["/Parent"]
        parent[NameObject("/MediaBox")] = moved.pop("/MediaBox")
        parent[NameObject("/CropBox")] = RectangleObject([10, 20, 190, 390])
        parent[NameObject("/Rotate")] = NumberObject(90)
        middle[NameObject("/Rotate")] = NumberObject(180)
        moved.pop("/Resources")
        parent[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })}),
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 40 80 Td (Moved page) Tj ET")
        moved[NameObject("/Contents")] = writer._add_object(content)
        writer.add_annotation(0, Text(rect=(0, 0, 10, 10), text="Page note"))
        writer.add_annotation(1, Link(rect=(0, 0, 10, 10), target_page_index=0))
        writer.add_named_destination("Moved page", 0)
        writer.add_outline_item("Moved page", 0)
        parent[NameObject("/Kids")] = writer._add_object(parent["/Kids"])

        original = write(writer)
        before = pdf_pages(original)
        edited, receipt = edit_pdf(original, {"operation": "move", "page": 1, "destination": 3})
        reader = PdfReader(io.BytesIO(edited), strict=True)
        after = list(reader.pages)
        self.assertEqual(receipt, (3, None, 0, None))
        self.assertEqual([page.indirect_reference.idnum for page in after],
                         [before[i].indirect_reference.idnum for i in (1, 2, 0)])
        self.assertEqual([page.mediabox.width for page in after], [300, 400, 200])
        self.assertEqual([page.rotation for page in after], [180, 90, 90])
        self.assertEqual(list(after[2].cropbox), [10, 20, 190, 390])
        self.assertEqual(after[2].extract_text(), "Moved page")
        self.assertEqual(read_pdf_notes(edited, 3), ["Page note"])
        self.assertEqual(after[2]["/Annots"][0].get_object().raw_get("/P"), after[2].indirect_reference)
        self.assertEqual(after[0]["/Annots"][0].get_object()["/Dest"][0], after[2].indirect_reference)
        self.assertEqual(reader.get_destination_page_number(reader.named_destinations["Moved page"]), 2)
        self.assertEqual(reader.get_destination_page_number(reader.outline[0]), 2)

        restored, reverse_receipt = edit_pdf(edited, {"operation": "move", "page": 3, "destination": 1})
        self.assertEqual(reverse_receipt, receipt)
        self.assertEqual([page.mediabox.width for page in pdf_pages(restored)], [200, 300, 400])

    def test_move_rejects_invalid_positions(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        writer.add_blank_page(300, 500)
        original = write(writer)
        for invalid in (None, True, 1.0, "1", 0, -1, 3):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "PDF 페이지 번호"):
                    edit_pdf(original, {"operation": "move", "page": invalid, "destination": 2})
                with self.assertRaisesRegex(ValueError, "PDF 페이지 이동 위치"):
                    edit_pdf(original, {"operation": "move", "page": 1, "destination": invalid})
        with self.assertRaisesRegex(ValueError, "다른 이동 위치"):
            edit_pdf(original, {"operation": "move", "page": 1, "destination": 1})

    def test_move_stays_within_one_leaf_parent(self):
        writer = PdfWriter()
        root = writer.root_object.raw_get("/Pages")
        pages = [writer.add_blank_page(width, 400) for width in (200, 300, 400)]
        branches = []
        for siblings, rotation in ((pages[:2], 90), (pages[2:], 180)):
            branch = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Pages"),
                NameObject("/Parent"): root,
                NameObject("/Kids"): ArrayObject([page.indirect_reference for page in siblings]),
                NameObject("/Count"): NumberObject(len(siblings)),
                NameObject("/Rotate"): NumberObject(rotation),
            }))
            for page in siblings:
                page[NameObject("/Parent")] = branch
            branches.append(branch)
        root.get_object()[NameObject("/Kids")] = ArrayObject(branches)
        original = write(writer)
        with self.assertRaisesRegex(ValueError, "PDF 페이지 구조"):
            edit_pdf(original, {"operation": "move", "page": 1, "destination": 3})
        edited, _ = edit_pdf(original, {"operation": "move", "page": 1, "destination": 2})
        self.assertEqual([(page.mediabox.width, page.rotation) for page in pdf_pages(edited)],
                         [(300, 90), (200, 90), (400, 180)])

    def test_import_preserves_inherited_geometry_and_renderable_content(self):
        source = PdfWriter()
        page = source.add_blank_page(300, 420)
        parent = page["/Parent"]
        parent[NameObject("/MediaBox")] = page.pop("/MediaBox")
        parent[NameObject("/CropBox")] = RectangleObject([20, 30, 280, 400])
        parent[NameObject("/Rotate")] = NumberObject(90)
        page.pop("/Resources")
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        parent[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 40 80 Td (Imported page) Tj ET")
        page[NameObject("/Contents")] = source._add_object(content)

        target = PdfWriter()
        target.add_blank_page(210, 310)
        target.add_blank_page(220, 320)
        original = write(target)
        edited, receipt = edit_pdf(original, {"operation": "insert", "page": 2}, write(source))
        before, imported, after = pdf_pages(edited)
        self.assertEqual(receipt, (2, 2, 1, None))
        self.assertEqual([before.mediabox.width, after.mediabox.width], [210, 220])
        self.assertEqual(list(imported.cropbox), [20, 30, 280, 400])
        self.assertEqual(imported.rotation, 90)
        self.assertEqual(imported.extract_text(), "Imported page")
        self.assertEqual(len(pdf_pages(original)), 2)

    def test_rotation_and_unicode_note_preserve_an_existing_annotation(self):
        writer = PdfWriter()
        page = writer.add_blank_page(200, 400)
        page["/Parent"][NameObject("/Rotate")] = NumberObject(270)
        writer.add_annotation(0, Text(rect=(0, 0, 10, 10), text="First"))
        page[NameObject("/Annots")] = writer._add_object(page["/Annots"])
        rotated, receipt = edit_pdf(write(writer), {"operation": "right", "page": 1})
        self.assertEqual(receipt, (1, None, 0, None))
        self.assertEqual(pdf_pages(rotated)[0].rotation, 0)
        edit = {"operation": "note", "page": 1, "note": "한글 메모\n검토 👋"}
        annotated, _ = edit_pdf(rotated, edit)
        self.assertEqual(read_pdf_notes(annotated, 1), ["First", edit["note"]])

    def test_encrypted_and_signed_originals_remain_read_only(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        writer.add_blank_page(300, 500)
        writer.encrypt("")
        operations = [{"operation": "right", "page": 1}, {"operation": "move", "page": 1, "destination": 2}]
        encrypted = write(writer)

        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        writer.add_blank_page(300, 500)
        signature = DictionaryObject({
            NameObject("/FT"): NameObject("/Sig"),
            NameObject("/V"): TextStringObject("signed"),
        })
        writer.root_object[NameObject("/AcroForm")] = DictionaryObject({
            NameObject("/Fields"): ArrayObject([writer._add_object(signature)]),
        })
        signed = write(writer)
        for original in (encrypted, signed):
            for operation in operations:
                with self.assertRaisesRegex(ValueError, "암호가 걸렸거나 서명된"):
                    edit_pdf(original, operation)

    def test_delete_rejects_removing_the_last_page(self):
        writer = PdfWriter()
        writer.add_blank_page(200, 400)
        with self.assertRaisesRegex(ValueError, "적어도 한 페이지"):
            edit_pdf(write(writer), {"operation": "delete", "page": 1})
