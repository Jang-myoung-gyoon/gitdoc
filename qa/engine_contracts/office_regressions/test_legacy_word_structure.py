"""Regression checks exercise real DOC import, export and the desktop save transaction.

Run in the isolated engine job, outside the product guard:
    python -B -m unittest qa.engine_contracts.office_regressions.test_legacy_word_structure -v
"""

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import olefile
from lxml import etree
from pypdf import PdfReader

import docvers
import preview
import store
from qa.engine_contracts.document_repository import document_repository
from blank_documents import blank_bytes
from desktop import bridge
from desktop.document_objects import word_table
from desktop.exporting import convert_format
from desktop.legacy_word import OPERATION, W, apply_edits, text_content
from editing import open_package, parse_part, rewrite_package
from preview import BUNDLED_BIN, executable, run_office_converter

DOCUMENT = "word/document.xml"
NS = {"w": W[1:-1]}


class LegacyWordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # An isolated engine check must not pass by skipping when LibreOffice is missing.
        cls.soffice = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        cls.tmp = tempfile.TemporaryDirectory(prefix="gitdoc-legacy-regression-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name)
        source = blank_bytes("docx")
        with open_package(source) as archive:
            xml = parse_part(archive, DOCUMENT)
            body = xml.find(W + "body")
            body.remove(body[0])
            for label in ("Synthetic Alpha", "Synthetic Beta", "Synthetic Gamma"):
                p = etree.Element(W + "p")
                etree.SubElement(etree.SubElement(p, W + "r"), W + "t").text = label
                body[-1].addprevious(p)
            core = parse_part(archive, "docProps/core.xml")
            key = "{http://purl.org/dc/terms/}created"
            created = core.find(key)
            if created is None:
                created = etree.SubElement(core, key)
            created.set("{http://www.w3.org/2001/XMLSchema-instance}type", "dcterms:W3CDTF")
            created.text = "2014-05-16T12:00:00Z"
            source = rewrite_package(archive, {DOCUMENT: xml, "docProps/core.xml": core})
        cls.source_docx = source
        cls.source = convert_format("docx", "doc", cls.source_docx)

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=self.folder)
        self.addCleanup(folder.cleanup)
        self.case = Path(folder.name)
        database = patch.object(store, "DATABASE", self.case / "synthetic.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        cache = patch.object(preview, "CACHE", self.case / "cache")
        cache.start()
        self.addCleanup(cache.stop)
        self.enterContext(document_repository())
        self.register_fixture("original", self.source)
        self.session = bridge.CanvasSession()
        self.addCleanup(self.session.close)

    def register_fixture(self, name, data):
        self.source = data
        self.original = self.case / f"{name}.doc"
        self.original.write_bytes(data)
        self.doc = bridge.register(str(self.original), "Synthetic DOC")
        with store.database(readonly=True) as db:
            self.base = store.find_branch(db, self.doc, "main")["head_id"]

    def direct_convert(self, file, extension, filter_name):
        """Invoke an independent LibreOffice profile on the saved binary."""
        destination = self.case / f"independent-{extension}"
        destination.mkdir()
        profile = destination / "office-profile"
        run_office_converter(self.soffice, ["--headless", "--convert-to", f"{extension}:{filter_name}",
                                            "--outdir", str(destination), str(file)], profile, destination)
        return destination / (file.stem + "." + extension)

    def export(self, revision, name="edited"):
        result = self.case / f"{name}.doc"
        bridge.save_file(self.doc, revision, str(result), "doc", overwrite=False)
        with olefile.OleFileIO(result) as doc:
            fib = doc.openstream("WordDocument").read(32)
            self.assertEqual(fib[:2], b"\xec\xa5")
            self.assertIn(int.from_bytes(fib[2:4], "little"), (0x00C1, 0x00D9, 0x0101, 0x010C))
            self.assertTrue(doc.exists("1Table") or doc.exists("0Table"))
        self.assertEqual(self.original.read_bytes(), self.source)
        with store.database(readonly=True) as db:
            base = store.find_version(db, self.doc, self.base, "content, sha256")
            self.assertEqual(base["content"], self.source)
            self.assertEqual(base["sha256"], hashlib.sha256(self.source).hexdigest())
        return result

    def save_edits(self, edits):
        result = bridge.edit(self.doc, "main", self.base, {"operation": OPERATION, "edits": edits}, "Synthetic edit")
        return result["id"]

    def assert_source_anchor(self, root):
        start, = root.xpath("//w:bookmarkStart[@w:name='SourceAnchor']", namespaces=NS)
        ident = start.get(W + "id")
        end, = start.xpath("following-sibling::w:bookmarkEnd[@w:id=$ident]", namespaces=NS, ident=ident)
        paragraph = start.getparent()
        contents = paragraph[paragraph.index(start) + 1:paragraph.index(end)]
        self.assertEqual("".join(text_content(node) for node in contents), "Synthetic Alpha")
        self.assertFalse(any(next(node.iter(W + "footnoteReference"), None) is not None for node in contents))

    def test_canvas_structure_save_and_independent_reopen(self):
        start = self.session.open(self.doc, "main", self.base, 1)
        self.assertEqual(start["count"], 1)
        edits = [
            {"op": "section_break", "paragraph": 2, "kind": "nextPage"},
            {"op": "page_setup", "section": 2, "properties": {
                "size": {"width": 16838, "height": 11906, "orientation": "landscape"},
                "margins": {"left": 1710, "right": 1240},
                "page_start": 7, "columns": 2,
            }},
            {"op": "running_text", "section": 2, "kind": "header", "text": "Running Beta"},
            {"op": "running_text", "section": 2, "kind": "footer", "text": "Page ", "page_number": True},
            {"op": "page_break", "paragraph": 3, "kind": "column"},
        ]
        page = self.session.page(number=2, operation=OPERATION, value=edits)
        self.assertEqual(page["count"], 2)
        self.assertTrue(page["dirty"])
        self.assertFalse(self.session.page(number=1, operation="undo")["dirty"])
        self.assertTrue(self.session.page(number=2, operation="redo")["dirty"])
        revision = self.session.save("Synthetic canvas edit", 2)["id"]
        output = self.export(revision)
        reopened = self.direct_convert(output, "docx", "Office Open XML Text")
        with ZipFile(reopened) as package:
            root = etree.fromstring(package.read(DOCUMENT))
            sections = root.xpath("//w:sectPr", namespaces=NS)
            self.assertEqual(len(sections), 2)
            self.assertEqual(sections[1].find(W + "pgMar").get(W + "left"), "1710")
            self.assertEqual(sections[1].find(W + "pgMar").get(W + "right"), "1240")
            self.assertEqual(sections[1].find(W + "pgNumType").get(W + "start"), "7")
            self.assertEqual(sections[1].find(W + "cols").get(W + "num"), "2")
            self.assertEqual(root.xpath("//w:br/@w:type", namespaces=NS), ["column"])
        pdf = PdfReader(self.direct_convert(output, "pdf", "writer_pdf_Export"))
        self.assertEqual(len(pdf.pages), 2)
        self.assertAlmostEqual(float(pdf.pages[1].mediabox.width), 841.9, delta=1)
        self.assertAlmostEqual(float(pdf.pages[1].mediabox.height), 595.3, delta=1)
        self.assertIn("Running Beta", pdf.pages[1].extract_text())
        self.assertRegex(pdf.pages[1].extract_text(), r"Page\s*7")
        self.assertEqual(self.session.open(self.doc, "main", revision, 2)["count"], 2)

    def test_multi_section_edit_keeps_other_sections_and_objects(self):
        with open_package(self.source_docx) as package:
            root = parse_part(package, DOCUMENT)
            # Hosted LibreOffice shortened Alpha's bookmark when the same paragraph also
            # held the footnote and ended the section. Put the footnote and the section
            # break in their own paragraph so Alpha contains only the bookmark.
            noted = etree.Element(W + "p")
            etree.SubElement(etree.SubElement(noted, W + "r"), W + "t").text = "Synthetic Note"
            root.find(f"{W}body/{W}p").addnext(noted)
            fixture = rewrite_package(package, {DOCUMENT: root})
        fixture = apply_edits(fixture, [
            {"op": "running_text", "section": 1, "kind": "header", "text": "Original running header"},
            {"op": "section_break", "paragraph": 3, "kind": "nextPage"},
            {"op": "section_break", "paragraph": 4, "kind": "nextPage"},
            {"op": "bookmark", "paragraph": 1, "name": "SourceAnchor"},
            {"op": "note", "paragraph": 2, "kind": "footnote", "text": "Existing footnote"},
        ])
        with open_package(fixture) as package:
            root = parse_part(package, DOCUMENT)
            body = root.find(W + "body")
            self.assert_source_anchor(root)
            table = word_table(2, 2)
            cell = table.find(f"{W}tr/{W}tc/{W}p")
            etree.SubElement(etree.SubElement(cell, W + "r"), W + "t").text = "Existing cell"
            body[-1].addprevious(table)
            fixture = rewrite_package(package, {DOCUMENT: root})
        self.register_fixture("three-sections", convert_format("docx", "doc", fixture))
        with open_package(convert_format("doc", "docx", self.source)) as package:
            before = parse_part(package, DOCUMENT)
        self.assertEqual(len(before.xpath("//w:sectPr", namespaces=NS)), 3)
        self.assert_source_anchor(before)
        self.assertEqual(self.session.open(self.doc, "main", self.base, 2)["count"], 3)
        with self.assertRaisesRegex(ValueError, "홀짝 설정"):
            self.session.page(number=2, operation=OPERATION, value=[
                {"op": "running_text", "section": 2, "kind": "header", "variant": "even", "text": "Even"},
            ])
        self.assertFalse(self.session.page(number=2)["dirty"])

        page = self.session.page(number=2, operation=OPERATION, value=[
            {"op": "page_setup", "section": 2, "properties": {"margins": {"left": 1700}}},
            {"op": "running_text", "section": 2, "kind": "header", "text": "Revised middle header"},
            {"op": "hyperlink", "paragraph": 3, "target": "#SourceAnchor", "text": "Open source"},
            {"op": "field", "paragraph": 3, "kind": "reference", "name": "SourceAnchor"},
        ])
        self.assertTrue(page["dirty"])
        revision = self.session.save("Synthetic scoped edit", 2)["id"]
        output = self.export(revision)
        reopen = self.direct_convert(output, "docx", "Office Open XML Text")
        with ZipFile(reopen) as package:
            after = etree.fromstring(package.read(DOCUMENT))
        self.assert_source_anchor(after)
        before_margins = before.xpath("//w:sectPr/w:pgMar/@w:left", namespaces=NS)
        self.assertNotEqual(before_margins[1], "1700")
        self.assertEqual(after.xpath("//w:sectPr/w:pgMar/@w:left", namespaces=NS),
                         [before_margins[0], "1700", before_margins[2]])
        table_rows = after.xpath("//w:body/w:tbl/w:tr", namespaces=NS)
        self.assertEqual([len(row.findall(W + "tc")) for row in table_rows], [2, 2])
        self.assertEqual(after.xpath("//w:tbl//w:t/text()", namespaces=NS), ["Existing cell"])
        structure = bridge.legacy_word_structure(self.doc, revision)
        alpha, noted, beta, gamma = structure["paragraphs"][:4]
        self.assertEqual(structure["bookmarks"], ["SourceAnchor"])
        self.assertEqual((alpha["text"], alpha["notes"]), ("Synthetic Alpha", []))
        self.assertEqual(noted["text"], "Synthetic Note")
        self.assertEqual(noted["notes"], [{"kind": "footnote", "text": "Existing footnote"}])
        self.assertEqual(beta["links"], [{"target": "#SourceAnchor", "text": "Open source"}])
        self.assertEqual(beta["fields"], [{"instruction": "REF SourceAnchor \\h", "result": "Synthetic Alpha"}])
        self.assertEqual(gamma["text"], "Synthetic Gamma")
        pdf = PdfReader(self.direct_convert(output, "pdf", "writer_pdf_Export"))
        pages = [page.extract_text() for page in pdf.pages]
        self.assertEqual(len(pages), 3)
        self.assertIn("Original running header", pages[0])
        self.assertIn("Revised middle header", pages[1])
        self.assertIn("Original running header", pages[2])
        self.assertEqual(self.session.open(self.doc, "main", revision, 2)["count"], 3)

    def test_cli_links_live_fields_and_notes(self):
        edits = [
            {"op": "set_title", "text": "First title"},
            {"op": "bookmark", "paragraph": 1, "name": "AlphaTarget"},
            {"op": "hyperlink", "paragraph": 2, "target": "#AlphaTarget", "text": "Go to Alpha"},
            {"op": "hyperlink", "paragraph": 2, "target": "https://example.org/", "text": "External"},
            {"op": "field", "paragraph": 2, "kind": "title"},
            {"op": "field", "paragraph": 2, "kind": "created"},
            {"op": "field", "paragraph": 2, "kind": "sequence", "name": "Figure", "label": "Figure"},
            {"op": "field", "paragraph": 3, "kind": "sequence", "name": "Figure", "label": "Figure"},
            {"op": "field", "paragraph": 3, "kind": "reference", "name": "AlphaTarget"},
            {"op": "static_date", "paragraph": 3, "date": "2020-07-12"},
            {"op": "note", "paragraph": 1, "kind": "footnote", "text": "Synthetic footnote"},
            {"op": "note", "paragraph": 2, "kind": "endnote", "text": "Synthetic endnote"},
        ]
        path = self.case / "edits.json"
        path.write_text(json.dumps(edits), encoding="utf-8")
        stdout = io.StringIO()
        with (patch.object(sys, "argv", ["docvers", "word", str(self.doc), str(self.base), "--edits", str(path)]),
              contextlib.redirect_stdout(stdout)):
            self.assertEqual(docvers.main(), 0)
        revision = json.loads(stdout.getvalue())["id"]
        output = self.export(revision)
        reopen = self.direct_convert(output, "docx", "Office Open XML Text")
        with ZipFile(reopen) as package:
            xml = etree.fromstring(package.read(DOCUMENT))
            self.assertEqual(xml.xpath("//w:hyperlink/@w:anchor", namespaces=NS), ["AlphaTarget"])
            for kind in ("footnote", "endnote"):
                refs = xml.xpath(f"//w:{kind}Reference/@w:id", namespaces=NS)
                note_xml = etree.fromstring(package.read(f"word/{kind}s.xml"))
                self.assertEqual(len(refs), 1)
                markers = note_xml.xpath(f"//w:{kind}[@w:id='{refs[0]}']//w:{kind}Ref", namespaces=NS)
                self.assertEqual(len(markers), 1)
        info = bridge.legacy_word_structure(self.doc, revision)
        beta = info["paragraphs"][1]
        self.assertEqual([link["target"] for link in beta["links"]], ["#AlphaTarget", "https://example.org/"])
        gamma = info["paragraphs"][2]
        self.assertEqual([field["result"] for field in beta["fields"]], ["First title", "2014-05-16", "1"])
        self.assertEqual([field["result"] for field in gamma["fields"]], ["2", "Synthetic Alpha"])
        self.assertIn("2020-07-12", gamma["text"])
        pdf = PdfReader(self.direct_convert(output, "pdf", "writer_pdf_Export"))
        self.assertIn("Synthetic footnote", "\n".join(page.extract_text() for page in pdf.pages))
        self.assertIn("Synthetic endnote", "\n".join(page.extract_text() for page in pdf.pages))
        later = bridge.edit(self.doc, "main", revision, {"operation": OPERATION, "edits": [
            {"op": "set_title", "text": "Updated title"},
            {"op": "hyperlink", "action": "rename", "paragraph": 2, "link": 1, "text": "New label"},
            {"op": "hyperlink", "action": "remove", "paragraph": 2, "link": 2},
            {"op": "convert_note", "paragraph": 1, "kind": "footnote", "note": 1},
            {"op": "move_note", "paragraph": 2, "kind": "endnote", "note": 1, "to_paragraph": 3},
            {"op": "update_fields"},
        ]}, "Synthetic update")["id"]
        updated = bridge.legacy_word_structure(self.doc, later)
        self.assertEqual(updated["paragraphs"][1]["fields"][0]["result"], "Updated title")
        self.assertEqual(updated["paragraphs"][1]["links"], [{"text": "New label", "target": "#AlphaTarget"}])
        self.assertIn("External", updated["paragraphs"][1]["text"])
        self.assertEqual(updated["paragraphs"][0]["notes"], [{"kind": "endnote", "text": "Synthetic footnote"}])
        self.assertEqual(updated["paragraphs"][2]["notes"], [{"kind": "endnote", "text": "Synthetic endnote"}])

    def test_cover_blank_page_and_loss_leave_original_unchanged(self):
        with self.assertRaisesRegex(ValueError, "DOC 변환 후"):
            self.save_edits([{"op": "field", "paragraph": 1, "kind": "toc", "levels": 2}])
        with store.database(readonly=True) as db:
            self.assertEqual(len(db.versions), 1)
        output = self.export(self.save_edits([
            {"op": "page_break", "paragraph": 1, "kind": "cover", "text": "Synthetic Cover"},
            {"op": "page_break", "paragraph": 3, "kind": "blank"},
            {"op": "field", "paragraph": 4, "kind": "index_entry", "text": "Topic:detail"},
            {"op": "hyphenation", "enabled": True},
            {"op": "page_setup", "section": 1, "properties": {"border": {"size": 8}}},
        ]))
        reopen = self.direct_convert(output, "docx", "Office Open XML Text")
        with ZipFile(reopen) as package:
            root = etree.fromstring(package.read(DOCUMENT))
            self.assertEqual(len(root.xpath("//w:pgBorders/*", namespaces=NS)), 4)
            self.assertTrue(any('XE "Topic:detail' in code for code in root.xpath(
                "//w:instrText/text()", namespaces=NS)))
        pdf = PdfReader(self.direct_convert(output, "pdf", "writer_pdf_Export"))
        self.assertEqual(len(pdf.pages), 4)
        self.assertIn("Synthetic Cover", pdf.pages[0].extract_text())
        self.assertIn("Synthetic Alpha", pdf.pages[1].extract_text())
        self.assertEqual(pdf.pages[2].extract_text().strip(), "")
        self.assertIn("Synthetic Beta", pdf.pages[3].extract_text())
