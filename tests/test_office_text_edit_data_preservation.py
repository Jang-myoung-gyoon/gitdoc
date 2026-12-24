"""Exercise desktop text saves and file round trips with synthetic documents."""

import codecs
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lxml import etree

from blank_documents import blank_builtin_bytes, blank_bytes
from delimited import SEPARATORS, TABLE_NAME, decode, table_rows, update_fields
from desktop.bridge import detail, edit, edit_contents, register, save_file, save_worksheet, view
from editing import SLIDE, WORD, format_block, office_blocks, open_package, parse_part, rewrite_package
import store
from qa.engine_contracts.document_repository import document_repository


def export_and_reopen(directory, extension, doc, version):
    path = directory / f"reopened.{extension}"
    save_file(doc, version, str(path), extension, overwrite=False)
    reopened = register(str(path), "Reopened synthetic text edit")
    head = detail(reopened, "main")["branch"]["head_id"]
    return reopened, head, path.read_bytes()


class DelimitedTextPreservationTests(unittest.TestCase):
    def test_record_endings_and_bom_survive_edit_export_and_reopen(self):
        encodings = (
            ("utf-8", b"", "\n", ""),
            ("utf-8", codecs.BOM_UTF8, "\r\n", "\r\n"),
            ("utf-16-le", codecs.BOM_UTF16_LE, "\n", "\n"),
            ("utf-16-be", codecs.BOM_UTF16_BE, "\r\n", ""),
            ("cp949", b"", "\r", ""),
        )
        for extension, delimiter in SEPARATORS.items():
            for encoding, bom, ending, final in encodings:
                with self.subTest(extension=extension, encoding=encoding, ending=ending):
                    self.check_record_endings(extension, delimiter, encoding, bom, ending, final)

    def check_record_endings(self, extension, delimiter, encoding, bom, ending, final):
        first = delimiter.join(('""', '"00123"', '"한글\r\n원본"', '', '')) + ending
        second = delimiter.join(('편집', '', '"보호""값"', '')) + final
        value = f'새{delimiter}값\r\n"따옴표"\n마지막\r'
        escaped_value = value.replace('"', '""')
        before = bom + (first + second).encode(encoding)
        after = bom + (first + delimiter.join((
            f'"{escaped_value}"', '', '"보호""값"', '',
        )) + final).encode(encoding)
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with patch.object(store, "DATABASE", directory / "synthetic.sqlite3"), document_repository():
                path = directory / f"source.{extension}"
                path.write_bytes(before)
                doc = register(str(path), "Synthetic row endings")
                base = detail(doc, "main")["branch"]["head_id"]
                version = save_worksheet(doc, "main", base, [{
                    "sheet": TABLE_NAME, "cell": "A2", "value_kind": "text", "value": value,
                }])["id"]
                reopened, head, output = export_and_reopen(directory, extension, doc, version)
                self.assertEqual(output, after)
                self.assertEqual(path.read_bytes(), before)
                with store.database(readonly=True) as database:
                    self.assertEqual(store.find_version(database, doc, base, "content")["content"], before)
                self.assertEqual(table_rows(extension, output),
                                 [["", "00123", "한글\r\n원본", "", ""], [value, "", '보호"값', ""]])
                sheet, = view(reopened, [head])["books"][0]
                self.assertEqual((sheet["row_count"], sheet["column_count"]), (2, 5))
                self.assertEqual(sheet["cells"]["A2"][:2], [value, None])
                self.assertEqual(sheet["cells"]["B1"][:2], ["00123", None])
                self.assertEqual(sheet["cells"]["C1"][:2], ["한글\r\n원본", None])
                self.assertEqual(sheet["cells"]["C2"][:2], ['보호"값', None])
                self.assertNotIn("B2", sheet["cells"])

    def test_mixed_record_endings_and_append_after_unterminated_row(self):
        for extension, delimiter in SEPARATORS.items():
            with self.subTest(extension=extension):
                before = f'"original"{delimiter}\nchange\r\n"last"'.encode()
                after = update_fields(extension, before, [(1, 0, ""), (4, 0, "new\rvalue")])
                self.assertEqual(after, f'"original"{delimiter}\n""\r\n"last"\n\n"new\rvalue"'.encode())
                self.assertEqual(table_rows(extension, after),
                                 [["original", ""], [""], ["last"], [], ["new\rvalue"]])

    def test_bom_like_first_value_is_quoted_and_unencodable_edits_fail(self):
        for extension in SEPARATORS:
            with self.subTest(extension=extension):
                data = update_fields(extension, b"first\n", [(0, 0, "\ufefftext")])
                self.assertEqual(table_rows(extension, data), [["\ufefftext"]])
                self.assertFalse(data.startswith(codecs.BOM_UTF8))
                with self.assertRaisesRegex(ValueError, "원본 인코딩"):
                    update_fields(extension, "한글\n".encode("cp949"), [(0, 0, "🙂")])

    def test_cp949_edit_cannot_reopen_as_different_utf8_text(self):
        for extension in SEPARATORS:
            with self.subTest(extension=extension):
                original = "한글\n".encode("cp949")
                with self.assertRaisesRegex(ValueError, "다시 열 때 텍스트가 손실"):
                    update_fields(extension, original, [(0, 0, "징")])
                self.assertEqual(update_fields(extension, original, [(0, 0, "ASCII")]), b"ASCII\n")

    def test_multiline_text_keeps_neighbor_fields_and_original_encoding(self):
        originals = (
            ("csv", codecs.BOM_UTF16_BE, "utf-16-be", ','),
            ("tsv", b"", "cp949", '\t'),
        )
        for extension, bom, encoding, delimiter in originals:
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                with patch.object(store, "DATABASE", directory / "synthetic.sqlite3"), document_repository():
                    self.check_round_trip(directory, extension, bom, encoding, delimiter)

    def check_round_trip(self, directory, extension, bom, encoding, delimiter):
        first_row = delimiter.join(('보호 A12', '"=literal"', '0007'))
        second_row = delimiter.join(('"기존 B34"', f'"있음{delimiter}quoted"', ''))
        source = bom + f"{first_row}\r\n{second_row}\r\n".encode(encoding)
        path = directory / f"multiline.{extension}"
        path.write_bytes(source)
        doc = register(str(path), "Synthetic multiline data")
        base = detail(doc, "main")["branch"]["head_id"]
        value = f'새 B34{delimiter}"quoted"\n둘째 C56'
        saved = edit(doc, "main", base, {
            "sheet": TABLE_NAME, "cell": "A2", "value_kind": "text", "value": value,
        }, "Replace only synthetic cell A2")

        with store.database(readonly=True) as database:
            original = store.find_version(database, doc, base, "content")
            reopened = store.find_version(database, doc, saved["id"], "filename, extension, content")
        self.assertEqual(path.read_bytes(), source)
        self.assertEqual(original["content"], source)
        self.assertEqual((reopened["filename"], reopened["extension"]), (path.name, extension))
        self.assertEqual(decode(reopened["content"])[1:], (encoding, bom))
        expected = table_rows(extension, source)
        expected[1][0] = value
        imported_doc, imported_head, output = export_and_reopen(directory, extension, doc, saved["id"])
        self.assertEqual(output, reopened["content"])
        self.assertEqual(table_rows(extension, output), expected)
        sheet, = view(imported_doc, [imported_head])["books"][0]
        self.assertEqual(sheet["cells"]["A2"][:2], [value, None])
        self.assertEqual(sheet["cells"]["C1"][:2], ["0007", None])
        self.assertEqual(sheet["cells"]["B1"][:2], ["=literal", None])


class WorkbookTextPreservationTests(unittest.TestCase):
    def test_multiline_cell_edit_keeps_neighbor_rich_runs(self):
        for extension in ("xlsx", "xlsm"):
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                with patch.object(store, "DATABASE", directory / "synthetic.sqlite3"), document_repository():
                    self.check_round_trip(directory, extension)

    def check_round_trip(self, directory, extension):
        part = "xl/worksheets/sheet1.xml"
        rich_cell = (
            '<c r="B1" t="inlineStr"><is>'
            '<r><rPr><b/><color rgb="FF24548F"/><sz val="11"/></rPr><t>보호 A12</t></r>'
            '<r><rPr><i/><color rgb="FF873125"/><sz val="16"/></rPr><t xml:space="preserve"> / B34</t></r>'
            '</is></c>'
        )
        with open_package(blank_bytes(extension)) as package:
            sheet = parse_part(package, part)
            namespace = etree.QName(sheet).namespace
            data = sheet.find("{*}sheetData")
            row = etree.fromstring((
                f'<row xmlns="{namespace}" r="1">'
                '<c r="A1" t="inlineStr"><is><t>기존 C56</t></is></c>'
                f'{rich_cell}<c r="C1"><f>3*2</f><v>6</v></c></row>'
            ).encode())
            data.append(row)
            source = rewrite_package(package, {part: sheet})

        path = directory / f"multiline.{extension}"
        path.write_bytes(source)
        doc = register(str(path), "Synthetic rich-run neighbor")
        base = detail(doc, "main")["branch"]["head_id"]
        value = "새 C56\n둘째 D78"
        saved = edit(doc, "main", base, {
            "sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": value,
        }, "Replace only synthetic cell A1")

        with store.database(readonly=True) as database:
            reopened = store.find_version(database, doc, saved["id"], "filename, extension, content")
        self.assertEqual((reopened["filename"], reopened["extension"]), (path.name, extension))
        imported_doc, imported_head, output = export_and_reopen(directory, extension, doc, saved["id"])
        self.assertEqual(output, reopened["content"])
        with open_package(source) as before, open_package(output) as after:
            self.assertEqual(before.namelist(), after.namelist())
            original_sheet = parse_part(before, part)
            edited_sheet = parse_part(after, part)
            for address in ("B1", "C1"):
                selection = f".//{{*}}c[@r='{address}']"
                self.assertEqual(etree.tostring(original_sheet.find(selection)),
                                 etree.tostring(edited_sheet.find(selection)))
        sheet, = view(imported_doc, [imported_head])["books"][0]
        self.assertEqual(sheet["cells"]["A1"][:2], [value, None])
        self.assertEqual(sheet["cells"]["B1"][0], "보호 A12 / B34")
        self.assertEqual(sheet["cells"]["C1"][:2], ["6", "3*2"])


class BlockFormTextPreservationTests(unittest.TestCase):
    def test_documents_and_slides_keep_the_other_block_and_run_styles(self):
        formats = (
            ("docx", "word/document.xml", WORD),
            ("docm", "word/document.xml", WORD),
            ("pptx", "ppt/slides/slide1.xml", SLIDE),
            ("pptm", "ppt/slides/slide1.xml", SLIDE),
        )
        for extension, part, namespace in formats:
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                with patch.object(store, "DATABASE", directory / "synthetic.sqlite3"), document_repository():
                    self.check_round_trip(directory, extension, part, namespace)

    def check_round_trip(self, directory, extension, part, namespace):
        tag = f"{{{namespace}}}"
        template = (blank_builtin_bytes(extension, editable_slide=True)
                    if extension == "pptx" else blank_bytes(extension))
        with open_package(template) as package:
            root = parse_part(package, part)
            reference = next(root.iter(tag + "p"))
            target = etree.Element(tag + "p")
            reference.addnext(target)
            for paragraph, texts in ((reference, ("기준 A12 / ", "영문 D78")),
                                     (target, ("대상 B34 / ", "유지 C56"))):
                for text, style in zip(texts, (
                    {"font": "Arial", "size": 14, "color": "225CA0"},
                    {"font": "Courier New", "size": 19, "color": "452A61", "bold": True},
                ), strict=True):
                    run = etree.Element(tag + "r")
                    end = paragraph.find(tag + "endParaRPr")
                    paragraph.insert(paragraph.index(end) if end is not None else len(paragraph), run)
                    node = etree.SubElement(run, tag + "t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
                    node.text = text
                    format_block(tag, paragraph, [node], style)
            source = rewrite_package(package, {part: root})

        path = directory / f"mixed.{extension}"
        path.write_bytes(source)
        doc = register(str(path), "Synthetic mixed-style blocks")
        base = detail(doc, "main")["branch"]["head_id"]
        original_blocks = edit_contents(doc, base)
        target_block = next(block for block in original_blocks if block["text"] == "대상 B34 / 유지 C56")
        replacement = "대상 X90 / 유지 C56"
        saved = edit(doc, "main", base, {
            "operation": "edit_blocks", "changes": [{"id": target_block["id"], "text": replacement}],
        }, "Replace one synthetic text fragment")["id"]
        imported_doc, imported_head, output = export_and_reopen(directory, extension, doc, saved)
        self.assertEqual(edit_contents(imported_doc, imported_head), [
            block | {"text": replacement} if block == target_block else block for block in original_blocks
        ])
        with store.database(readonly=True) as database:
            reopened = store.find_version(database, doc, saved, "extension, filename, content")
        self.assertEqual((reopened["extension"], reopened["filename"]), (extension, path.name))
        self.assertEqual(output, reopened["content"])
        with open_package(output) as package:
            changed = next(block for block in office_blocks(package, extension) if block[0] == target_block["id"])
            self.assertEqual([node.text for node in changed[-1]], ["대상 X90 / ", "유지 C56"])
            target.find(f"{tag}r/{tag}t").text = "대상 X90 / "
            self.assertEqual(etree.tostring(changed[3], method="c14n"), etree.tostring(root, method="c14n"))
