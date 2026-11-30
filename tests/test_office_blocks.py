import io
import unittest
from zipfile import ZipFile

from lxml import etree

from editing import WORD, editable_office_blocks, replace_office_blocks


class OfficeBlockTests(unittest.TestCase):
    def test_word_font_only_changes_the_selected_part_of_one_run(self):
        original = io.BytesIO()
        with ZipFile(original, "w") as archive:
            archive.writestr("word/document.xml", f"""
                <w:document xmlns:w="{WORD}"><w:body><w:p><w:r>
                  <w:rPr><w:b/></w:rPr><w:t>before middle after</w:t>
                </w:r></w:p></w:body></w:document>
            """)
        edited = replace_office_blocks("docx", original.getvalue(), [
            {"id": 1, "text": "before middle after", "style": {"font": "Courier New"}},
        ], font_selection=[7, 13])
        with ZipFile(io.BytesIO(edited)) as archive:
            document = etree.fromstring(archive.read("word/document.xml"))
        self.assertEqual(document.xpath("//w:r/w:t/text()", namespaces={"w": WORD}),
                         ["before ", "middle", " after"])
        self.assertEqual(document.xpath("//w:r[w:rPr/w:rFonts/@w:ascii='Courier New']/w:t/text()",
                                        namespaces={"w": WORD}), ["middle"])
        self.assertEqual(len(document.xpath("//w:rPr/w:b", namespaces={"w": WORD})), 3)

    def test_separate_line_breaks_and_typing_keep_word_font_runs(self):
        original = io.BytesIO()
        with ZipFile(original, "w") as archive:
            archive.writestr("word/document.xml", f"""
                <w:document xmlns:w="{WORD}"><w:body><w:p>
                  <w:r><w:t>Alpha </w:t></w:r>
                  <w:r><w:rPr><w:rFonts w:ascii="Courier New"/></w:rPr><w:t>Beta</w:t></w:r>
                  <w:r><w:t> Gamma</w:t></w:r>
                </w:p></w:body></w:document>
            """)
        edited = replace_office_blocks("docx", original.getvalue(),
                                       [{"id": 1, "text": "Alpha\nOne Beta\nTwo Gamma"}],
                                       allow_line_breaks=True)
        self.assertEqual([item["text"] for item in editable_office_blocks("docx", edited)],
                         ["Alpha", "One Beta", "Two Gamma"])
        with ZipFile(io.BytesIO(edited)) as archive:
            document = etree.fromstring(archive.read("word/document.xml"))
        self.assertEqual(document.xpath("//w:r[w:rPr/w:rFonts/@w:ascii='Courier New']/w:t/text()",
                                        namespaces={"w": WORD}), ["Beta", "Two"])

    def test_word_font_after_a_line_break_in_the_same_run(self):
        original = io.BytesIO()
        with ZipFile(original, "w") as archive:
            archive.writestr("word/document.xml", f"""
                <w:document xmlns:w="{WORD}"><w:body><w:p><w:r>
                  <w:rPr><w:b/></w:rPr><w:t>before</w:t><w:br/><w:t>middle after</w:t>
                </w:r></w:p></w:body></w:document>
            """)
        edited = replace_office_blocks("docx", original.getvalue(), [
            {"id": 2, "text": "middle after", "style": {"font": "Courier New"}},
        ], allow_line_breaks=True, font_selection=[0, 6])
        self.assertEqual([item["text"] for item in editable_office_blocks("docx", edited)],
                         ["before", "middle after"])
        with ZipFile(io.BytesIO(edited)) as archive:
            document = etree.fromstring(archive.read("word/document.xml"))
        self.assertEqual(document.xpath("//w:r[w:rPr/w:rFonts/@w:ascii='Courier New']/w:t/text()",
                                        namespaces={"w": WORD}), ["middle"])
        self.assertEqual(len(document.xpath("//w:r/w:br", namespaces={"w": WORD})), 1)

    def test_text_change_preserves_other_runs_and_can_style_only_one_block(self):
        initial = etree.fromstring(f"""
            <w:document xmlns:w="{WORD}"><w:body>
              <w:p><w:r><w:rPr><w:b/></w:rPr><w:t>prefix </w:t></w:r>
                <w:r><w:rPr><w:i/></w:rPr><w:t>old suffix</w:t></w:r></w:p>
              <w:p><w:r><w:t>second</w:t></w:r></w:p>
            </w:body></w:document>
        """)
        data = io.BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("word/document.xml", etree.tostring(initial))
            archive.writestr("word/media/example", b"unchanged")
        edits = [{"id": 1, "text": "prefix new suffix"}, {"id": 2, "text": "second",
                 "style": {"bold": True, "size": 14, "color": "1a2b3c", "align": "center"}}]
        edited = replace_office_blocks("docx", data.getvalue(), edits)
        self.assertEqual([item["text"] for item in editable_office_blocks("docx", edited)],
                         ["prefix new suffix", "second"])
        ns = {"w": WORD}
        with ZipFile(io.BytesIO(edited)) as archive:
            self.assertEqual(archive.read("word/media/example"), b"unchanged")
            document = etree.fromstring(archive.read("word/document.xml"))
        self.assertEqual(document.xpath("//w:p[1]/w:r/w:t/text()", namespaces=ns), ["prefix ", "new suffix"])
        self.assertEqual(document.xpath("//w:p[2]/w:r/w:rPr/w:sz/@w:val", namespaces=ns), ["28"])
        self.assertEqual(document.xpath("//w:p[2]/w:r/w:rPr/w:color/@w:val", namespaces=ns), ["1A2B3C"])
        self.assertEqual(document.xpath("//w:p[2]/w:pPr/w:jc/@w:val", namespaces=ns), ["center"])
