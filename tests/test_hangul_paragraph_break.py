"""Enter splits Hangul body paragraphs in the source format; Shift+Enter keeps a line break."""

import io
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

from desktop.hangul_format import HANGUL, HEADER, HH, set_text_with_breaks
from desktop.hangul_paragraphs import (
    BREAK_MISMATCH, BREAK_UNSUPPORTED, blank_paragraphs, section_structure, sections,
    split_hwpx, split_plan, verify_split,
)
from extract import extract_for_version
from gitdoc.domain.comparison import text_diff
import preview
import render_trace

SECTION = "Contents/section0.xml"
SECTION_TAG = "{http://www.hancom.co.kr/hwpml/2011/section}sec"


def package(paragraphs, *, para_styles=("0",), following_sections=()):
    """Synthetic HWPX: each paragraph is (paraPrIDRef, [(charPrIDRef, text-with-\\n), ...])."""
    header = etree.Element(HH + "head")
    references = etree.SubElement(header, HH + "refList")
    characters = etree.SubElement(references, HH + "charProperties", itemCnt="2")
    for ident, height in (("0", "1000"), ("1", "1800")):
        style = etree.SubElement(characters, HH + "charPr", id=ident, height=height)
        etree.SubElement(style, HH + "fontRef", hangul="0", latin="0")
        if ident == "1":
            etree.SubElement(style, HH + "bold")
    paragraph_styles = etree.SubElement(references, HH + "paraProperties", itemCnt=str(len(para_styles)))
    for ident in para_styles:
        style = etree.SubElement(paragraph_styles, HH + "paraPr", id=ident)
        etree.SubElement(style, HH + "align", horizontal="CENTER" if ident == "1" else "LEFT")
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/content.hpf", "<package/>")
        archive.writestr(HEADER, etree.tostring(header))
        for section_number, contents in enumerate((paragraphs, *following_sections)):
            root = etree.Element(SECTION_TAG)
            for index, (para_style, runs) in enumerate(contents):
                paragraph = etree.SubElement(root, HANGUL + "p", id=str(index), paraPrIDRef=para_style,
                                             styleIDRef="0")
                for char_style, value in runs:
                    run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef=char_style)
                    if value is not None:
                        set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
            archive.writestr(f"Contents/section{section_number}.xml", etree.tostring(root))
    return output.getvalue()


class SplitStructureTests(unittest.TestCase):
    BEFORE = [("0", [("0", "보호 R78")]),
              ("1", [("0", "앞문단 "), ("1", "굵게"), ("0", " 뒤")]),
              ("0", [("0", "후속 S90")])]

    def test_split_keeps_characters_styles_and_paragraph_format(self):
        before = package(self.BEFORE, para_styles=("0", "1"))
        self.assertEqual(split_plan(before, 0, 1, 6), "앞문단 굵게 뒤")
        for caret, first, second in (
            (0, [("0", None)], [("0", "앞문단 "), ("1", "굵게"), ("0", " 뒤")]),
            (5, [("0", "앞문단 "), ("1", "굵")], [("1", "게"), ("0", " 뒤")]),
            (8, [("0", "앞문단 "), ("1", "굵게"), ("0", " 뒤")], [("0", None)]),
        ):
            with self.subTest(caret=caret):
                after = package([self.BEFORE[0], ("1", first), ("1", second), self.BEFORE[2]],
                                para_styles=("0", "1"))
                verify_split(before, after, 0, 1, caret)
                self.assertEqual(blank_paragraphs(after), {(0, 1)} if caret == 0 else
                                 {(0, 2)} if caret == 8 else set())
                edited = split_hwpx(before, 0, 1, caret, caret)
                verify_split(before, edited, 0, 1, caret)
                self.assertEqual(blank_paragraphs(edited), blank_paragraphs(after))
        selected = split_hwpx(before, 0, 1, 4, 5)
        header, roots = sections(selected)
        chars, _, starts = section_structure(header, roots[0])
        self.assertEqual("".join(char for char, _ in chars), "보호 R78앞문단 게 뒤후속 S90")
        self.assertEqual([offset for offset, *_ in starts], [0, 6, 10, 13])

    def test_line_break_lost_format_or_new_paragraph_style_is_rejected(self):
        before = package(self.BEFORE, para_styles=("0", "1"))
        wrong = {
            "line break": [self.BEFORE[0], ("1", [("0", "앞문단 \n"), ("1", "굵게"), ("0", " 뒤")]), self.BEFORE[2]],
            "lost bold": [self.BEFORE[0], ("1", [("0", "앞문단 ")]), ("1", [("0", "굵게 뒤")]), self.BEFORE[2]],
            "reset paragraph": [self.BEFORE[0], ("1", [("0", "앞문단 ")]),
                                ("0", [("1", "굵게"), ("0", " 뒤")]), self.BEFORE[2]],
            "wrong offset": [self.BEFORE[0], ("1", [("0", "앞문단")]),
                             ("1", [("0", " "), ("1", "굵게"), ("0", " 뒤")]), self.BEFORE[2]],
        }
        for label, paragraphs in wrong.items():
            with self.subTest(label), self.assertRaisesRegex(ValueError, BREAK_MISMATCH):
                verify_split(before, package(paragraphs, para_styles=("0", "1")), 0, 1, 4)

    def test_shift_enter_line_break_counts_as_one_caret_position(self):
        before = package([("0", [("0", "첫 줄\n둘째 줄")])])
        self.assertEqual(split_plan(before, 0, 0, 4), "첫 줄\n둘째 줄")
        after = package([("0", [("0", "첫 줄\n")]), ("0", [("0", "둘째 줄")])])
        verify_split(before, after, 0, 0, 4)
        header, roots = sections(after)
        chars, _, starts = section_structure(header, roots[0])
        self.assertEqual([start for start, *_ in starts], [0, 4])
        self.assertEqual("".join(char for char, _ in chars), "첫 줄\n둘째 줄")
        verify_split(before, split_hwpx(before, 0, 0, 4, 4), 0, 0, 4)

    def test_paragraph_with_inline_tab_or_bad_caret_is_not_split(self):
        data = package([("0", [("0", "가나")])])
        with self.assertRaises(ValueError):
            split_plan(data, 0, 0, 3)
        with self.assertRaises(ValueError):
            split_plan(data, 0, 1, 0)
        with ZipFile(io.BytesIO(data)) as archive:
            root = etree.fromstring(archive.read(SECTION))
            header = archive.read(HEADER)
        etree.SubElement(root.find(f"{HANGUL}p/{HANGUL}run/{HANGUL}t"), HANGUL + "tab")
        output = io.BytesIO()
        with ZipFile(output, "w") as archive:
            archive.writestr(HEADER, header)
            archive.writestr(SECTION, etree.tostring(root))
        protected = output.getvalue()
        for operation in (lambda: split_plan(protected, 0, 0, 1),
                          lambda: split_hwpx(protected, 0, 0, 1, 1)):
            with self.assertRaises(ValueError) as raised:
                operation()
            self.assertEqual(str(raised.exception), BREAK_UNSUPPORTED)
        self.assertEqual(output.getvalue(), protected)


class ParagraphExtractionTests(unittest.TestCase):
    def test_saved_versions_and_desktop_diff_keep_both_markers(self):
        from desktop import bridge
        from qa.engine_contracts.document_repository import document_repository
        from test_legacy_slides import compound_file

        upper = ("0", [("0", "Upper guard 012")])
        lower = ("0", [("0", "Lower guard 890")])
        mixed = ("0", [("0", "가A12 mixed 한글 "), ("1", "Z89")])
        edited = ("0", [("0", "한mixed 한글 "), ("1", "\nZ89")])
        original = package([upper, mixed, lower], following_sections=([mixed],))
        saved = package([upper, ("0", [("0", "가A12")]), edited, lower], following_sections=([mixed],))
        expected_original = "Upper guard 012\n가A12 mixed 한글 Z89\nLower guard 890\n가A12 mixed 한글 Z89"
        expected_saved = "Upper guard 012\n가A12\n한mixed 한글\nZ89\nLower guard 890\n가A12 mixed 한글 Z89"

        # Accept each envelope through the HWP upload signature check and let the converter double supply its body.
        hwp_files = tuple(compound_file({"FileHeader": b"HWP Document File", "SyntheticRevision": marker})
                          for marker in (b"original", b"saved"))
        converted = dict(zip(hwp_files, (original, saved), strict=True))

        def export_hwpx(command, folder, *, env):
            self.assertEqual(command, ["synthetic-rhwp", "export-hwpx", str(folder / "document.hwp"),
                                       str(folder / "document.hwpx")])
            self.assertEqual(env["RHWP_WEBFONT_OFFLINE"], "1")
            (folder / "document.hwpx").write_bytes(converted[(folder / "document.hwp").read_bytes()])

        for extension, files in (("hwpx", (original, saved)), ("hwp", hwp_files)):
            with (
                self.subTest(extension=extension),
                TemporaryDirectory() as directory,
                document_repository(),
                patch("extract.subprocess.run", side_effect=CalledProcessError(1, "hwp5txt")) as pyhwp,
                patch.object(preview, "rhwp_command", return_value="synthetic-rhwp"),
                patch.object(preview, "run_converter", side_effect=export_hwpx) as convert,
                patch.object(bridge, "inspect_preview", return_value=(2, None, None, 1.0, None)),
            ):
                initial_path = Path(directory) / f"original.{extension}"
                saved_path = Path(directory) / f"saved.{extension}"
                for path, data in zip((initial_path, saved_path), files, strict=True):
                    path.write_bytes(data)

                doc = bridge.OPERATIONS["register"](file=str(initial_path), title="Synthetic Hangul extraction")
                base = bridge.OPERATIONS["detail"](doc=doc, branch="main")["branch"]["head_id"]
                version = bridge.OPERATIONS["submit"](
                    doc=doc, branch="main", base=base, file=str(saved_path), reason="Synthetic Enter and Shift+Enter",
                )["id"]
                ids = [base, version]
                self.assertEqual([bridge.content(doc, version_id) for version_id in ids], list(files))
                self.assertEqual([row["extracted"] for row in bridge.versions(doc, ids, text=True)],
                                 [expected_original, expected_saved])
                result = bridge.OPERATIONS["view"](doc=doc, ids=ids)
                self.assertEqual(result["diff"].splitlines(), [
                    "@@ -1,4 +1,6 @@", " Upper guard 012", "-가A12 mixed 한글 Z89", "+가A12",
                    "+한mixed 한글", "+Z89", " Lower guard 890", " 가A12 mixed 한글 Z89",
                ])
                expected_calls = 2 if extension == "hwp" else 0
                self.assertEqual((pyhwp.call_count, convert.call_count), (expected_calls, expected_calls))

    def test_shift_enter_text_diff_keeps_both_markers(self):
        upper = ("0", [("0", "Upper guard 012")])
        lower = ("0", [("0", "Lower guard 890")])
        mixed = ("0", [("0", "가A12 mixed 한글 "), ("1", "Z89")])
        broken = ("0", [("0", "가A12 mixed 한글 "), ("1", "\nZ89")])
        source, source_note = extract_for_version("hwpx", package([upper, mixed, lower, mixed]))
        saved, saved_note = extract_for_version("hwpx", package([upper, broken, lower, mixed]))
        self.assertEqual((source_note, saved_note), ("", ""))
        self.assertEqual(source, "Upper guard 012\n가A12 mixed 한글 Z89\nLower guard 890\n가A12 mixed 한글 Z89")
        self.assertEqual(saved, source.replace("한글 Z89", "한글\nZ89", 1))
        rows, truncated = text_diff(source, saved)
        self.assertFalse(truncated)
        self.assertEqual(rows[1:], [" Upper guard 012", "-가A12 mixed 한글 Z89", "+가A12 mixed 한글",
                                    "+Z89", " Lower guard 890", " 가A12 mixed 한글 Z89"])

    def test_hwp_fallback_preserves_inline_text_tail_and_records_extraction_backends(self):
        original = "가A12 mixed 한글 Z89"
        converted = package([
            ("0", [("1", "한mixed 한글 \nZ89")]),
            ("0", [("1", original)]),
        ])
        binary = b"synthetic HWP sent to the converter double"

        def export_hwpx(command, folder, *, env):
            self.assertEqual(command, ["synthetic-rhwp", "export-hwpx", str(folder / "document.hwp"),
                                       str(folder / "document.hwpx")])
            self.assertEqual(Path(command[2]).read_bytes(), binary)
            self.assertEqual(env["RHWP_WEBFONT_OFFLINE"], "1")
            Path(command[3]).write_bytes(converted)

        render_trace.events(clear=True)
        self.addCleanup(render_trace.events, clear=True)
        with patch("extract.subprocess.run", side_effect=CalledProcessError(1, "hwp5txt")), \
                patch.object(preview, "rhwp_command", return_value="synthetic-rhwp"), \
                patch.object(preview, "run_converter", side_effect=export_hwpx) as convert, \
                render_trace.request("deck_save"):
            self.assertEqual(extract_for_version("hwp", binary), (f"한mixed 한글\nZ89\n{original}", ""))

        convert.assert_called_once()
        pyhwp, rhwp, request = render_trace.events()
        self.assertEqual([(event["name"], event["backend"], event["ok"]) for event in (pyhwp, rhwp)],
                         [("hwp_text_converter", "pyhwp", False), ("hwp_text_converter", "rhwp", True)])
        for event in (pyhwp, rhwp):
            self.assertEqual(set(event), {"name", "request", "ms", "end_wall_ms", "backend", "ok"})
            self.assertEqual(event["request"], request["request"])


if __name__ == "__main__":
    unittest.main()
