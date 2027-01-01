import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lxml import etree
import olefile
from pypdf import PdfReader

import docvers
from blank_documents import blank_bytes
from desktop import bridge, legacy_word_text
from desktop.exporting import convert_format
from desktop.legacy_word import (
    WordStructure, doc_streams, grid_signature, restore_section_grid, section_grids, signed_grid_spacing,
)
from desktop.paged_editor import PagedEditor
from editing import WORD, XML_SPACE, editable_office_blocks, office_blocks, open_package, parse_part, rewrite_package
from preview import BUNDLED_BIN, executable, office_profile, run_office_converter
from qa.engine_contracts.document_repository import document_repository

W =f"{{{WORD}}}"
NS = {"w": WORD}
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
LINK = "https://example.org/"


def fixture(*, linked=False, case_sample=False):
    with open_package(blank_bytes("docx")) as package:
        root = parse_part(package, "word/document.xml")
        styles = parse_part(package, "word/styles.xml")
        if not styles.xpath("w:style[w:name/@w:val='heading 1']", namespaces=NS):
            heading = etree.SubElement(styles, W + "style", {W + "type": "paragraph", W + "styleId": "Heading1"})
            etree.SubElement(heading, W + "name", {W + "val": "heading 1"})
            etree.SubElement(etree.SubElement(heading, W + "pPr"), W + "outlineLvl", {W + "val": "0"})
        body = root.find(W + "body")
        body.remove(body.find(W + "p"))
        for index, texts in enumerate([
            ("prefix ", "한글 focus", " adjacent"), ("Neighbor paragraph",), ("List alpha",),
            ("List bravo",), ("List charlie",), ("lead hit middle ", "hit trailer"),
            ("Another page hit",),
        ]):
            if case_sample and index == 0:
                texts = ("prefix ", "한글 straße", " mix adjacent")
            paragraph = etree.Element(W + "p")
            body.insert(index, paragraph)
            if index == 6:
                etree.SubElement(etree.SubElement(paragraph, W + "pPr"), W + "pageBreakBefore")
            for number, value in enumerate(texts):
                run = etree.SubElement(paragraph, W + "r")
                if index == 0:
                    props = etree.SubElement(run, W + "rPr")
                    if number == 2:
                        etree.SubElement(props, W + "i")
                    if number == 0:
                        etree.SubElement(props, W + "b")
                if index == 5 and number == 1:
                    etree.SubElement(etree.SubElement(run, W + "rPr"), W + "i")
                etree.SubElement(run, W + "t", {XML_SPACE: "preserve"}).text = value
        parts = {"word/document.xml": root, "word/styles.xml": styles}
        if linked:
            path = "word/_rels/document.xml.rels"
            rels = parse_part(package, path)
            etree.SubElement(rels, legacy_word_text.PKG_REL + "Relationship", Id="rIdSyntheticLink",
                             Type=R.strip("{}") + "/hyperlink", Target=LINK, TargetMode="External")
            source = body.find(W + "p")
            first, link_run = source.findall(W + "r")[:2]
            for run, name in [(first, "Liberation Serif"), (link_run, "Courier New")]:
                font = etree.Element(W + "rFonts", {W + key: name for key in ("ascii", "hAnsi", "eastAsia", "cs")})
                run.find(W + "rPr").insert(0, font)
            link = etree.Element(W + "hyperlink", {R + "id": "rIdSyntheticLink"})
            link_run.addprevious(link)
            link.append(link_run)
            parts[path] = rels
        return rewrite_package(package, parts)


def properties(path):
    with open_package(path.read_bytes()) as archive:
        return parse_part(archive, "word/document.xml")


class LegacyWordTextChecks:
    """Run by qa/engine_contracts/office_regressions on real LibreOffice, outside the product guard."""

    @classmethod
    def setUpClass(cls):
        cls.soffice = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        cls.source = convert_format("docx", "doc", fixture())

    def start_bridge(self, original=None):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = folder = Path(scratch.name)
        for module in ("preview", "desktop.bridge", "desktop.presentation"):
            self.enterContext(patch(f"{module}.CACHE", folder / "previews"))
        # The desktop operations and CLI share one repository, as they share one database file.
        self.enterContext(document_repository())
        self.addCleanup(bridge.canvas_editor.shutdown)
        self.source_path = folder / "source.doc"
        self.original = original if original is not None else self.source
        self.source_path.write_bytes(self.original)
        registered = self.cli("add", str(self.source_path), "--title", "Synthetic DOC")
        self.doc = int(registered.partition(" · ")[0])
        self.request("desktop_review", enabled=False)
        self.base = self.request("detail", doc=self.doc)["branch"]["head_id"]
        self.page = self.request("deck_open", doc=self.doc, branch="main", base=self.base, number=1)

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        working_directory = Path.cwd()
        try:
            with (patch("sys.argv", ["docvers", *args]), contextlib.redirect_stdout(stdout),
                  contextlib.redirect_stderr(stderr)):
                code = docvers.main()
        finally:
            os.chdir(working_directory)
        self.assertEqual(code, 0, stderr.getvalue())
        return stdout.getvalue()

    def request(self, op, **params):
        # Keep the JSON boundary of the desktop protocol without a second process.
        params = json.loads(json.dumps(params))
        return json.loads(json.dumps(bridge.OPERATIONS[op](**params), ensure_ascii=False))

    def edit(self, operation, value=None, *, text=None, selection=None, number=None):
        if text is not None:
            matches = [item for item in self.page["objects"] if item["text"] == text]
            self.assertEqual(len(matches), 1, [item["text"] for item in self.page["objects"]])
            target = {"id": matches[0]["id"]}
        else:
            target = None
        self.page = self.request("deck_page", number=number or self.page["page"], operation=operation,
                                 value=value, target=target, selection=selection)
        return self.page

    def export_and_inspect(self):
        saved = self.request("deck_save", reason="Synthetic DOC edits", number=self.page["page"])
        path = self.folder / "revision.doc"
        self.request("save", doc=self.doc, version=saved["id"], path=str(path), format="doc")
        checkout = self.folder / "checkout"
        checkout.mkdir()
        self.cli("-C", str(checkout), "checkout", str(self.doc))
        self.assertEqual((checkout / self.source_path.name).read_bytes(), path.read_bytes())
        self.assertEqual(self.source_path.read_bytes(), self.original)
        original = self.folder / "base-version.doc"
        self.request("save", doc=self.doc, version=self.base, path=str(original), format="doc")
        self.assertEqual(original.read_bytes(), self.original)
        self.assertNotEqual(hashlib.sha256(path.read_bytes()).digest(), hashlib.sha256(self.original).digest())
        with olefile.OleFileIO(io.BytesIO(path.read_bytes())) as ole:
            fib = ole.openstream("WordDocument").read(12)
            self.assertEqual(fib[:2], b"\xec\xa5")
            self.assertGreaterEqual(int.from_bytes(fib[2:4], "little"), 0xC1)
            self.assertTrue(ole.exists("1Table" if int.from_bytes(fib[10:12], "little") & 0x200 else "0Table"))
        reopened = self.request("deck_open", doc=self.doc, branch="main", base=saved["id"], number=1)
        self.assertTrue(Path(reopened["image"]).is_file())
        self.request("deck_close")
        self.saved = saved["id"]
        # Open the binary from disk in a separate LibreOffice process/profile.
        independent = self.folder / "independent"
        independent.mkdir()
        profile = office_profile(independent)
        run_office_converter(self.soffice, ["--headless", "--convert-to", "docx:Office Open XML Text",
                                            "--outdir", str(independent), str(path)], profile, independent)
        self.independent_docx = independent / "revision.docx"
        return properties(self.independent_docx)

    def test_italic_toggle_preserves_declared_size_grid_and_parts(self):
        with open_package(fixture()) as package:
            root = parse_part(package, "word/document.xml")
            body = root.find(W + "body")
            section = body.find(W + "sectPr")
            grid = section.find(W + "docGrid")
            if grid is None:
                grid = etree.SubElement(section, W + "docGrid")
            grid.attrib.update({W + "type": "default", W + "linePitch": "200", W + "charSpace": "-4097"})
            for props in body.find(W + "p").iter(W + "rPr"):
                etree.SubElement(props, W + "sz", {W + "val": "28"})
            source = rewrite_package(package, {"word/document.xml": root})
        binary = convert_format("docx", "doc", source)
        baseline = convert_format("doc", "docx", binary)
        self.start_bridge(binary)
        paragraph = "prefix 한글 focus adjacent"

        def item(page):
            return next(obj for obj in page["objects"] if obj["text"] == paragraph)

        before = item(self.page)
        self.assertEqual(before["word_character_sizes"], [[0, 14.0]])
        self.assertTrue(before["text_marks"][-1][1] & 2)
        selection = [len(paragraph) - len(" adjacent"), len(paragraph)]
        after = item(self.edit("italic", False, text=paragraph, selection=selection))
        self.assertEqual(after["word_character_sizes"], before["word_character_sizes"])
        self.assertFalse(after["text_marks"][-1][1] & 2)
        self.export_and_inspect()
        with open_package(baseline) as initial, open_package(self.independent_docx.read_bytes()) as saved:
            self.assertEqual(grid_signature(WordStructure(initial)), grid_signature(WordStructure(saved)))
            self.assertEqual(set(initial.namelist()), set(saved.namelist()))
            root = parse_part(saved, "word/document.xml")
            self.assertEqual(set(root.xpath("w:body/w:p[1]/w:r/w:rPr/w:sz/@w:val", namespaces=NS)), {"28"})
            _, _, _, _, _, para, runs = next(office_blocks(saved, "docx"))
            self.assertFalse(legacy_word_text.mark_spans(*legacy_word_text.style_catalog(saved), para, runs)[-1][1] & 2)

    def test_drifted_section_grid_is_restored_without_other_byte_changes(self):
        with open_package(fixture()) as package:
            root = parse_part(package, "word/document.xml")
            section = root.find(f"{W}body/{W}sectPr")
            grid = section.find(W + "docGrid")
            if grid is None:
                grid = etree.SubElement(section, W + "docGrid")
            grid.attrib.update({W + "type": "default", W + "linePitch": "200", W + "charSpace": "-4097"})
            binary = convert_format("docx", "doc", rewrite_package(package, {"word/document.xml": root}))
        output = io.BytesIO(binary)
        with olefile.OleFileIO(output, write_mode=True) as container:
            word, table = doc_streams(container)
            drifted = bytearray(word)
            offset, size = section_grids(word, table)[-1][0x7030]
            drifted[offset:offset + size] = (-4302).to_bytes(4, "little", signed=True)
            container.write_stream("WordDocument", bytes(drifted))
        self.assertNotEqual(output.getvalue(), binary)
        self.assertEqual(restore_section_grid(binary, output.getvalue()), binary)

    def test_case_conversion_updates_the_selection_and_preserves_runs_in_doc(self):
        self.start_bridge(convert_format("docx", "doc", fixture(case_sample=True)))
        original = "prefix 한글 straße mix adjacent"
        converted = "prefix 한글 STRASSE MIX adjacent"
        page = self.edit("word_case", "upper", text=original, selection=[10, 20])
        self.assertEqual(page["text_selection"], [10, 21])
        self.assertTrue(page["text_selection_focus"])
        self.assertIn(converted, [item["text"] for item in page["objects"]])
        undone = self.edit("undo")
        self.assertIn(original, [item["text"] for item in undone["objects"]])
        self.assertEqual(undone["text_selection"], [10, 20])
        redone = self.edit("redo")
        self.assertIn(converted, [item["text"] for item in redone["objects"]])
        self.assertEqual(redone["text_selection"], [10, 21])
        root = self.export_and_inspect()
        paragraph = root.find(f"{W}body/{W}p")
        self.assertEqual("".join(paragraph.itertext(tag=W + "t")), converted)
        self.assertTrue(paragraph.xpath("w:r[w:t='prefix ']/w:rPr/w:b", namespaces=NS))
        italic = "".join(paragraph.xpath("w:r[w:rPr/w:i]/w:t/text()", namespaces=NS))
        self.assertIn(" MIX adjacent", italic)

    def test_selected_format_paint_and_history_round_trip(self):
        self.start_bridge()
        text = "prefix 한글 focus adjacent"
        identity = {"id": next(item["id"] for item in self.page["objects"] if item["text"] == text)}
        digest = self.page["edit_digest"]
        with self.assertRaisesRegex(ValueError, "글자 범위"):
            self.edit("bold", text=text, selection=[7, 1200])
        bold = self.edit("bold", text=text, selection=[7, 15])
        self.assertNotEqual(bold["edit_digest"], digest)
        undo = self.edit("undo", text=text, selection=[7, 15])
        self.assertEqual((undo["edit_digest"], undo["text_selection"]), (digest, [7, 15]))
        redo = self.edit("redo", text=text, selection=[7, 15])
        self.assertEqual((redo["edit_digest"], redo["text_selection"]), (bold["edit_digest"], [7, 15]))
        for operation, value in [("underline", None), ("color", "B42D59"), ("word_highlight", "yellow"),
                                 ("word_script", "superscript"), ("strike", None), ("font", "Courier New")]:
            self.edit(operation, value, text=text, selection=[7, 15])
        self.page = self.request("deck_page", number=1, text_edit={
            "target": identity, "text": text, "sizes": [[7, 15, 16]],
        })
        copied = self.edit("word_copy_format", text=text, selection=[7, 15])
        self.assertTrue(copied["word_format_copied"])
        self.edit("word_paste_format", text="Neighbor paragraph", selection=[0, 8])
        self.edit("bold", text="List alpha", selection=[5, 10])
        root = self.export_and_inspect()
        for text in ("한글 focus", "Neighbor"):
            runs = root.xpath(f"//w:r[w:t='{text}']", namespaces=NS)
            # LibreOffice may split the Korean and Latin parts of a run by script.
            if not runs and text == "한글 focus":
                runs = root.xpath("//w:r[w:t='한글 '] | //w:r[w:t='focus']", namespaces=NS)
            self.assertTrue(runs)
            for run in runs:
                for property_name in ("b", "u", "strike", "highlight"):
                    self.assertIsNotNone(run.find(f"{W}rPr/{W}{property_name}"), text)
                self.assertEqual(run.find(f"{W}rPr/{W}color").get(W + "val"), "B42D59")
                self.assertEqual(run.find(f"{W}rPr/{W}vertAlign").get(W + "val"), "superscript")
                self.assertEqual(run.find(f"{W}rPr/{W}sz").get(W + "val"), "32")
        self.assertTrue(root.xpath("//w:r[w:t=' adjacent']/w:rPr/w:i", namespaces=NS))
        self.assertFalse(root.xpath("//w:r[w:t='prefix ']/w:rPr/w:color", namespaces=NS))
        self.assertTrue(root.xpath("//w:r[w:t='alpha']/w:rPr/w:b", namespaces=NS))
        for fragment in ("List ", " paragraph"):
            runs = root.xpath("//w:r[w:t=$fragment]", fragment=fragment, namespaces=NS)
            self.assertEqual(len(runs), 1)
            for mark in ("b", "u", "color", "strike", "highlight", "vertAlign"):
                self.assertIsNone(runs[0].find(f"{W}rPr/{W}{mark}"), (fragment, mark))

    def test_rich_clipboard_and_named_style_round_trip(self):
        self.start_bridge(convert_format("docx", "doc", fixture(linked=True)))
        self.edit("word_copy_text", text="prefix 한글 focus adjacent", selection=[0, 11])
        self.assertTrue(self.page["word_text_copied"])
        self.edit("word_paste_text", "source", text="Neighbor paragraph", selection=[0, 8])
        self.assertEqual(self.page["text_selection"], [0, 11])
        self.edit("word_defaults", {"property": "font", "value": "Arial"})
        self.edit("word_paragraph", {"property": "space_before", "value": 12}, text="List alpha")
        change = {"mode": "create", "name": "QA Body"}
        self.edit("word_style_define", change, text="List alpha")
        style = next(entry["id"] for entry in self.page["word_styles"] if entry["name"] == "QA Body")
        self.edit("word_style", style, text="List bravo")
        self.edit("word_paragraph", {"property": "space_before", "value": 18}, text="List alpha")
        self.edit("word_style_define", {**change, "mode": "update"}, text="List alpha")
        root = self.export_and_inspect()
        with open_package(self.independent_docx.read_bytes()) as archive:
            styles = parse_part(archive, "word/styles.xml")
        defaults = legacy_word_text.default_paragraph_style(
            {node.get(W + "styleId"): node for node in styles.findall(W + "style")}
        )
        self.assertEqual(defaults.find(f"{W}rPr/{W}rFonts").get(W + "ascii").split(";")[0], "Arial")
        style = styles.xpath("w:style[w:name/@w:val='QA Body']", namespaces=NS)[0]
        self.assertEqual(style.find(f"{W}pPr/{W}spacing").get(W + "before"), "360")
        for text in ("List alpha", "List bravo"):
            props = root.xpath(f"//w:p[w:r/w:t='{text}']/w:pPr", namespaces=NS)[0]
            self.assertEqual(props.find(W + "pStyle").get(W + "val"), style.get(W + "styleId"))
            self.assertIsNone(props.find(W + "spacing"))
        self.assertTrue(root.xpath("//w:p[2]/w:r[w:t='prefix ']/w:rPr/w:b", namespaces=NS))
        self.assertEqual("".join(root.xpath("//w:p[2]//w:t/text()", namespaces=NS)),
                         "prefix 한글 f paragraph")
        paragraph = root.find(f"{W}body").findall(W + "p")[1]
        link = paragraph.find(W + "hyperlink")
        self.assertEqual("".join(link.xpath(".//w:t/text()", namespaces=NS)), "한글 f")
        with open_package(self.independent_docx.read_bytes()) as archive:
            rels = parse_part(archive, "word/_rels/document.xml.rels")
        relationship = next(rel for rel in rels if rel.get("Id") == link.get(R + "id"))
        self.assertEqual(relationship.get("Target"), LINK)
        fonts = paragraph.xpath(
            "w:r[w:t='prefix ']/w:rPr/w:rFonts/@w:ascii | "
            "w:hyperlink/w:r[contains(w:t, 'f')]/w:rPr/w:rFonts/@w:ascii", namespaces=NS)
        self.assertEqual([font.split(";")[0] for font in fonts], ["Liberation Serif", "Courier New"])

    def test_lists_style_paragraph_and_replace_current_round_trip(self):
        self.start_bridge()
        self.assertEqual(self.page["count"], 2)
        text = "Neighbor paragraph"
        for name, value in [("space_before", 12), ("space_after", 18), ("line_spacing", 360),
                            ("left_indent", 36), ("first_line", -18), ("right_tab", 144), ("shading", "FFF2CC"),
                            ("bottom_border", True), ("keep_next", True), ("keep_lines", True),
                            ("widow_control", False)]:
            self.edit("word_paragraph", {"property": name, "value": value}, text=text)
        self.edit("align", "right", text=text)
        style = next(style["id"] for style in self.page["word_styles"]
                     if style["name"].lower() == "heading 1")
        self.edit("word_style", style, text=text)
        heading = next(heading for heading in self.page["word_headings"] if heading["text"] == text)
        digest = self.page["edit_digest"]
        navigated = self.edit("word_heading", heading["id"], number=2)
        self.assertEqual((navigated["page"], navigated["selected"]), (1, {"id": heading["id"]}))
        self.assertEqual(navigated["edit_digest"], digest)
        self.edit("word_defaults", {"property": "space_after", "value": 6})
        for text in ("List alpha", "List bravo", "List charlie"):
            self.edit("word_list", "decimal", text=text)
        self.edit("word_list", "restart", text="List bravo")
        self.assertEqual(self.edit("find", {"find": "hit"})["text_selection"], [5, 8])
        match = self.edit("find", {"find": "hit", "after": self.page["find_hit"]})
        self.assertEqual(match["text_selection"], [16, 19])
        found = "lead hit middle hit trailer"
        with self.assertRaisesRegex(ValueError, "일치 범위"):
            self.edit("replace_current", {"find": "different", "replacement": "new"}, text=found, selection=[16, 19])
        self.edit("replace_current", {"find": "hit", "replacement": "new"}, text=found, selection=[16, 19])
        self.assertEqual(self.page["text_selection"], [16, 19])
        self.assertTrue(any(item["text"] == "lead hit middle new trailer" for item in self.page["objects"]))
        root = self.export_and_inspect()
        paragraph = root.xpath("//w:p[w:r/w:t='Neighbor paragraph']/w:pPr", namespaces=NS)[0]
        self.assertEqual(paragraph.find(W + "pStyle").get(W + "val"), style)
        for name, attribute, expected in [
            ("spacing", "before", "240"), ("spacing", "after", "360"), ("spacing", "line", "360"),
            ("ind", "hanging", "360"), ("shd", "fill", "FFF2CC"),
        ]:
            child = paragraph.find(W + name)
            self.assertIsNotNone(child, name)
            self.assertEqual(child.get(W + attribute), expected, name)
        self.assertIn(paragraph.find(W + "jc").get(W + "val"), ("right", "end"))
        ind = paragraph.find(W + "ind")
        self.assertEqual(ind.get(W + "start", ind.get(W + "left")), "720", dict(ind.attrib))
        for name, expected in [("keepNext", True), ("keepLines", True), ("widowControl", False)]:
            prop = paragraph.find(W + name)
            self.assertIsNotNone(prop, name)
            self.assertEqual(legacy_word_text.boolean(prop), expected, name)
        self.assertIsNotNone(paragraph.find(f"{W}pBdr/{W}bottom"))
        tab = paragraph.find(f"{W}tabs/{W}tab[@{W}pos='2880']")
        self.assertEqual(tab.get(W + "pos"), "2880")
        self.assertIn(tab.get(W + "val"), ("right", "end"))
        with open_package(self.independent_docx.read_bytes()) as archive:
            styles = parse_part(archive, "word/styles.xml")
        self.assertTrue(styles.xpath(
            "w:style[@w:styleId='Normal']/w:pPr/w:spacing[@w:after='120'] | "
            "w:docDefaults/w:pPrDefault/w:pPr/w:spacing[@w:after='120']", namespaces=NS))
        self.assertTrue(root.xpath("//w:r[w:rPr/w:i]/w:t[.='new trailer']", namespaces=NS))
        numbers = root.xpath("//w:p[w:r/w:t[starts-with(., 'List ')]]/w:pPr/w:numPr/w:numId/@w:val", namespaces=NS)
        self.assertEqual(len(numbers), 3)
        self.assertEqual(numbers[1], numbers[2])
        self.assertNotEqual(numbers[0], numbers[1])
        # The imported DOC numbering remains editable even if the converter expanded its definitions.
        restored = legacy_word_text.apply_format(self.independent_docx.read_bytes(), 4, "word_list", "restart", None)
        with open_package(restored) as archive:
            self.assertIsNotNone(parse_part(archive, "word/numbering.xml"))
        preview = self.request("print", doc=self.doc, version=self.saved)
        generated = self.folder / "revision.pdf"
        self.request("save", doc=self.doc, version=self.saved, path=str(generated), format="pdf")
        self.assertEqual(generated.read_bytes(), Path(preview["path"]).read_bytes())
        pages = PdfReader(generated).pages
        self.assertEqual(len(pages), 2)
        labels = [" ".join(line.split()) for line in pages[0].extract_text().splitlines() if "List " in line]
        self.assertEqual(labels, ["1. List alpha", "1. List bravo", "2. List charlie"])


class LegacyWordPackageTests(unittest.TestCase):
    def test_length_changing_commands_restore_each_history_selection(self):
        editor = PagedEditor("docx", fixture(case_sample=True))
        self.addCleanup(editor.close)
        # Exercise the legacy session's history with its working package and controlled page mapping.
        editor.extension = "doc"

        def page_mapping(data, number, **_):
            editor.page_objects = editable_office_blocks("docx", data)
            return {"objects": editor.page_objects}

        with patch.object(editor, "render", side_effect=page_mapping):
            editor.page(1)
            converted = editor.page(1, operation="word_case", value="upper", target={"id": 1}, selection=[10, 20])
            self.assertEqual(converted["text_selection"], [10, 21])
            replaced = editor.page(1, operation="replace_current", target={"id": 1}, selection=[10, 17],
                                   value={"find": "STRASSE", "replacement": "road"})
            self.assertEqual(replaced["text_selection"], [10, 14])
            for operation, selected, text in [
                ("undo", [10, 17], "prefix 한글 STRASSE MIX adjacent"),
                ("undo", [10, 20], "prefix 한글 straße mix adjacent"),
                ("redo", [10, 21], "prefix 한글 STRASSE MIX adjacent"),
                ("redo", [10, 14], "prefix 한글 road MIX adjacent"),
            ]:
                state = editor.page(1, operation=operation)
                self.assertEqual(state["selected"], {"id": 1})
                self.assertEqual(state["text_selection"], selected)
                self.assertEqual(state["objects"][0]["text"], text)

    def test_default_font_changes_only_default_style(self):
        original = fixture(linked=True)
        updated = legacy_word_text.apply_defaults(original, {"property": "font", "value": "Arial"})
        with open_package(original) as source, open_package(updated) as package:
            for part in source.namelist():
                if part != "word/styles.xml":
                    self.assertEqual(source.read(part), package.read(part), part)
            _, styles = legacy_word_text.style_catalog(package)
            fonts = legacy_word_text.default_paragraph_style(styles).find(f"{W}rPr/{W}rFonts")
            self.assertEqual({fonts.get(W + script) for script in ("ascii", "hAnsi", "eastAsia", "cs")}, {"Arial"})

    def test_case_conversion_across_runs_preserves_context_and_interleaved_styles(self):
        with open_package(fixture()) as package:
            root = parse_part(package, "word/document.xml")
            paragraph = root.find(f"{W}body/{W}p")
            for node, value in zip(paragraph.iter(W + "t"), ("a Ο", "Σ İ", " z")):
                node.text = value
            source = rewrite_package(package, {"word/document.xml": root})
        output, selection, text = legacy_word_text.change_case(source, 1, [2, 6], "lower")
        self.assertEqual((selection, text), ([2, 7], "a ος i\u0307 z"))
        with open_package(output) as package:
            paragraph = parse_part(package, "word/document.xml").find(f"{W}body/{W}p")
            self.assertTrue(paragraph.xpath("w:r[w:t='a ']/w:rPr/w:b", namespaces=NS))
            self.assertTrue(paragraph.xpath("w:r[w:t='ο']/w:rPr/w:b", namespaces=NS))
            self.assertTrue(paragraph.xpath("w:r[w:t=' z']/w:rPr/w:i", namespaces=NS))

    def test_numbering_is_added_to_a_package_without_a_list(self):
        data = fixture()
        with open_package(data) as package:
            self.assertNotIn(legacy_word_text.NUMBERING, package.namelist())
        output = legacy_word_text.apply_format(data, 3, "word_list", "bullet", None)
        with open_package(output) as package:
            root = parse_part(package, legacy_word_text.NUMBERING)
            self.assertEqual(root.find(f".//{W}numFmt").get(W + "val"), "bullet")

    def test_rich_paste_policies_move_exact_text_and_preserve_link_destination_and_suffix(self):
        relationships = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
        with open_package(fixture()) as package:
            root = parse_part(package, "word/document.xml")
            rel_path = "word/_rels/document.xml.rels"
            rels = parse_part(package, rel_path)
            etree.SubElement(rels, legacy_word_text.PKG_REL + "Relationship", Id="rIdSyntheticLink",
                             Type=relationships.strip("{}") + "/hyperlink",
                             Target="https://example.org/", TargetMode="External")
            source, destination = root.find(W + "body").findall(W + "p")[:2]
            link_run = source.findall(W + "r")[1]
            link = etree.Element(W + "hyperlink", {relationships + "id": "rIdSyntheticLink"})
            link_run.addprevious(link)
            link.append(link_run)
            emphasis = etree.SubElement(link_run.find(W + "rPr"), W + "i")
            emphasis.set(W + "val", "1")
            destination_run = destination.find(W + "r")
            props = etree.Element(W + "rPr")
            destination_run.insert(0, props)
            etree.SubElement(props, W + "color", {W + "val": "447722"})
            data = rewrite_package(package, {"word/document.xml": root, rel_path: rels})

        copied = legacy_word_text.copy_text(data, 1, [3, 10])
        for mode in ("source", "merge", "text"):
            with self.subTest(mode=mode):
                updated, selection, complete = legacy_word_text.paste_text(data, 2, [0, 8], copied, mode)
                self.assertEqual(selection, [0, 7])
                self.assertEqual(complete, "fix 한글  paragraph")
                with open_package(updated) as package:
                    root = parse_part(package, "word/document.xml")
                    destination = root.find(W + "body").findall(W + "p")[1]
                    self.assertEqual("".join(node.text for node in destination.iter(W + "t")), complete)
                    self.assertEqual(destination[-1].find(W + "t").text, " paragraph")
                    self.assertEqual(destination[-1].find(f"{W}rPr/{W}color").get(W + "val"), "447722")
                    link = destination.find(W + "hyperlink")
                    if mode == "text":
                        self.assertIsNone(link)
                    else:
                        self.assertEqual(link.get(relationships + "id"), "rIdSyntheticLink")
                        self.assertIsNotNone(link.find(f"{W}r/{W}rPr/{W}i"))
                        pasted_color = link.find(f"{W}r/{W}rPr/{W}color")
                        if mode == "merge":
                            self.assertEqual(pasted_color.get(W + "val"), "447722")
                        else:
                            self.assertIsNone(pasted_color)

    def test_grid_spacing_uses_the_same_signed_value_for_each_section(self):
        with open_package(fixture()) as package:
            root = parse_part(package, "word/document.xml")
            body = root.find(W + "body")
            final = body.find(W + "sectPr")
            boundary = etree.SubElement(etree.SubElement(body.find(W + "p"), W + "pPr"), W + "sectPr")
            for section, value in ((boundary, "4294963199"), (final, "6144")):
                grid = section.find(W + "docGrid")
                if grid is None:
                    grid = etree.SubElement(section, W + "docGrid")
                grid.set(W + "charSpace", value)
            source = rewrite_package(package, {"word/document.xml": root})
        with open_package(source) as package:
            original = WordStructure(package)
            expected = grid_signature(original)
            prepared = signed_grid_spacing(original)
        with open_package(prepared) as package:
            document = WordStructure(package)
            self.assertEqual(grid_signature(document), expected)
            self.assertEqual([section.find(W + "docGrid").get(W + "charSpace")
                              for section in document.sections()], ["-4097", "6144"])
            self.assertIsNone(signed_grid_spacing(document))

    def test_section_grid_operands_are_located_in_each_binary_section(self):
        def sprm(code, operand):
            return code.to_bytes(2, "little") + operand

        spacing = (-4097).to_bytes(4, "little", signed=True)
        grid = (sprm(0x5032, b"\1\0") + sprm(0xD202, b"\3abc") + sprm(0x3009, b"\2")
                + sprm(0x9031, b"\xc8\0") + sprm(0x7030, spacing))
        word = bytearray(0x200)
        first = len(word)
        word += len(grid).to_bytes(2, "little") + grid
        table = b"pad!" + b"".join(cp.to_bytes(4, "little") for cp in (0, 10, 20))
        for sepx in (first, 0xFFFFFFFF):
            table += bytes(2) + sepx.to_bytes(4, "little") + bytes(6)
        word[0xCA:0xCE] = (4).to_bytes(4, "little")
        word[0xCE:0xD2] = (len(table) - 4).to_bytes(4, "little")
        located = section_grids(bytes(word), table)
        self.assertEqual([{code: bytes(word[offset:offset + size]) for code, (offset, size) in section.items()}
                          for section in located],
                         [{0x5032: b"\1\0", 0x9031: b"\xc8\0", 0x7030: spacing}, {}])
        with self.assertRaisesRegex(ValueError, "구역 정보"):
            section_grids(bytes(word[:-1]), table)
        with self.assertRaisesRegex(ValueError, "구역 정보"):
            section_grids(bytes(word), table[:-1])

    def test_character_mark_toggle_uses_selected_runs_and_leaves_neighbors(self):
        data = fixture()
        for _ in range(2):
            data = legacy_word_text.apply_format(data, 1, "bold", None, [7, 15])
        with open_package(data) as package:
            root = parse_part(package, "word/document.xml")
            mark = root.xpath("//w:r[w:t='한글 focus']/w:rPr/w:b", namespaces=NS)[0]
            self.assertEqual(mark.get(W + "val"), "0")
            self.assertTrue(root.xpath("//w:r[w:t='prefix ']/w:rPr/w:b", namespaces=NS))
            self.assertTrue(root.xpath("//w:r[w:t=' adjacent']/w:rPr/w:i", namespaces=NS))
        caret = legacy_word_text.apply_format(data, 1, "bold", None, [7, 7])
        with open_package(caret) as package:
            root = parse_part(package, "word/document.xml")
            marks = root.xpath("w:body/w:p[1]/w:r/w:rPr/w:b/@w:val", namespaces=NS)
            self.assertEqual(marks, ["1", "1", "1"])
