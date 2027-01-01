"""Enter splits Hangul body paragraphs in the source format; Shift+Enter keeps a line break."""

from contextlib import closing
import hashlib
import io
from itertools import product
import json
import os
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

from desktop import paged_editor
from desktop.hangul_format import HANGUL, HEADER, HH, declared_character_readers, set_text_with_breaks
from desktop.hangul_paragraphs import (
    BREAK_MISMATCH, BREAK_UNSUPPORTED, blank_paragraphs, section_structure, sections,
    split_hwpx, split_plan, verify_split,
)
from desktop.paged_editor import PagedEditor, hwp_id, hwp_paragraphs
from editing import open_package, parse_part, rewrite_package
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

    def test_enter_checkpoint_preserves_stored_rows_and_stable_paragraph_ids(self):
        layout = HANGUL + "linesegarray"

        def with_rows(data, positions):
            with open_package(data) as archive:
                root = parse_part(archive, SECTION)
                for item, rows in zip(root.findall(HANGUL + "p"), positions, strict=True):
                    lines = etree.SubElement(item, layout)
                    for offset, position in rows:
                        etree.SubElement(lines, HANGUL + "lineseg", textpos=str(offset), vertpos=str(position),
                                         vertsize="1234", textheight="1100", baseline="940")
                return rewrite_package(archive, {SECTION: root})

        source = with_rows(package([("0", [("1", "가😀A12뒤")]), ("0", [("0", "다음 S90")])]),
                           [[(0, 200), (4, 1800)], [(0, 3400)]])
        result = split_hwpx(source, 0, 0, 6, 6)
        original, _, following = sections(result)[1][0].findall(HANGUL + "p")
        self.assertEqual([row.get("vertpos") for row in original.find(layout)], ["200", "1800"])
        self.assertEqual(following.get("id"), "1")

        worker_output = with_rows(package([("0", [("1", "가😀A")]), ("0", [("1", "12뒤")]),
                                           ("0", [("0", "다음 S90")])]),
                                  [[(0, 200)], [(0, 1750)], [(0, 3450)]])
        result = split_hwpx(source, 0, 0, 3, 3, laid_out=worker_output)
        paragraphs = sections(result)[1][0].findall(HANGUL + "p")
        self.assertEqual([item.get("id") for item in paragraphs], ["0", "2", "1"])
        self.assertEqual([item.find(layout)[0].get("vertpos") for item in paragraphs], ["200", "1750", "3450"])
        self.assertEqual([item.find(layout)[0].get("baseline") for item in paragraphs], ["940"] * 3)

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


class HwpConverter:
    """rhwp process double that maps each synthetic HWP envelope to its HWPX body."""

    def __init__(self):
        self.bodies = {}
        self.commands = []

    def envelope(self, body):
        from test_legacy_slides import compound_file

        data = compound_file({"FileHeader": b"HWP Document File", "SyntheticBody": hashlib.sha256(body).digest()})
        self.bodies[data] = body
        return data

    def package(self, extension, data):
        return data if extension == "hwpx" else self.bodies[data]

    def __call__(self, command, folder, *, env):
        assert command[0] == "synthetic-rhwp" and env["RHWP_WEBFONT_OFFLINE"] == "1"
        self.commands.append(command[1])
        match command[1:]:
            case ["export-hwpx", source, output]:
                Path(output).write_bytes(self.bodies[Path(source).read_bytes()])
            case ["search", source, text, "--json"]:
                return json.dumps({"matches": [
                    {"section": section, "paragraph": paragraph, "charOffset": 0}
                    for (section, paragraph), value in hwp_paragraphs(self.bodies[Path(source).read_bytes()])
                    if value == text
                ]}).encode()
            case ["edit", "split-paragraph", source, "--section", section, "--para", paragraph,
                  "--offset", offset, "-o", output]:
                body = self.bodies[Path(source).read_bytes()]
                Path(output).write_bytes(self.envelope(
                    split_hwpx(body, int(section), int(paragraph), int(offset), int(offset))))
            case _:
                raise AssertionError(f"Unexpected rhwp command: {command!r}")
        return b""

    def render(self, editor, data, number, *, break_frame=None, **_):
        """Publish the page state that later edits read, without layout or pixels."""
        body = self.package(editor.extension, data)
        editor.texts = dict(hwp_paragraphs(body))
        editor.current_key = hashlib.sha256(data).hexdigest()
        editor.current_page = break_frame[0]["geometry"]["page"] + 1 if break_frame else number
        editor.hwp_move_xml = body if editor.extension == "hwp" else None
        editor.page_objects = [{"id": hwp_id(*address), "text": text, "native_body": True}
                               for address, text in editor.texts.items()]
        result = {"page": editor.current_page, "edit_digest": editor.current_key, "objects": editor.page_objects}
        if break_frame:
            result["native_frame"] = {"edit": editor.native.last_edit}
        return result


class ResidentWorker:
    """Answer one paragraph break and its frame like the macOS worker protocol."""

    resident_protocol = False

    def __init__(self, source, checkpoint, frame, *, paragraph_break=True, error=None):
        self.digest = hashlib.sha256(source).hexdigest()
        self.checkpoint, self.frame = checkpoint, frame
        self.paragraph_break, self.error = paragraph_break, error
        self.calls = []
        self.last_edit = None
        self.closed = False

    def load(self, extension, data, digest):
        assert digest == self.digest, "a verified checkpoint must not reload the document"

    def edit(self, op, identity, text, first, last, *, insert):
        self.calls.append((op, identity, text, first, last, insert))
        if self.error:
            raise self.error
        self.last_edit = {"op": op, "reusedPrefixPages": 3}
        return self.checkpoint

    def render(self, number, catalog, caret, *, follow_caret):
        self.calls.append(("render", number, catalog, caret, follow_caret))
        return self.frame

    def close(self):
        self.closed = True


class EditingWorker:
    """Hold one revision and apply text and paragraph edits to the bytes it last loaded."""

    resident_protocol, paragraph_break = False, True

    def __init__(self, test, extension, source, *, load_error=None):
        self.test, self.extension, self.data = test, extension, source
        self.digest = hashlib.sha256(source).hexdigest()
        self.load_error = load_error
        self.calls, self.last_edit, self.catalog, self.closed = [], None, None, False

    def alive(self):
        return not self.closed

    def close(self):
        self.closed = True

    def load(self, extension, data, digest):
        if digest == self.digest:
            return
        self.calls.append("open")
        if self.load_error:
            raise self.load_error
        self.data, self.digest = data, digest

    def text(self, identity, original, first, last, inserted):
        """Edit the last text run of the styled paragraph."""
        self.calls.append("text")
        with open_package(self.test.converter.package(self.extension, self.data)) as archive:
            root = parse_part(archive, SECTION)
            node = root.findall(HANGUL + "p")[4].findall(f"{HANGUL}run/{HANGUL}t")[-1]
            offset = len(original) - len(node.text)
            node.text = node.text[:first - offset] + inserted + node.text[last - offset:]
            body = rewrite_package(archive, {SECTION: root})
        self.data = self.test.publish(self.extension, self.data, body)
        return self.data

    def edit(self, op, identity, text, first, last, *, insert):
        self.calls.append(op)
        body = self.test.converter.package(self.extension, self.data)
        self.catalog = self.test.worker_package(split_hwpx(body, 0, 4, first, last))
        self.last_edit = {"op": op}
        self.data = self.test.publish(self.extension, self.data, self.catalog)
        return self.data

    def render(self, number, catalog, caret, *, follow_caret):
        self.calls.append("render")
        return self.test.worker_frame(self.catalog)


class DesktopParagraphBreakTests(unittest.TestCase):
    """Desktop Enter rules with worker, converter and storage doubles.

    Layout, reused pixels and physical HWP/HWPX conversion are checked by the same test names in
    ``qa/engine_contracts/hangul_regressions/test_hangul_paragraph_roundtrip.py``.
    """

    BODY = "가A12 앞 문단 굵은 글 뒤 Z89"
    TARGET = hwp_id(0, 4)

    def setUp(self):
        self.converter = HwpConverter()
        self.enterContext(patch.dict(os.environ, DOCVERS_REQUIRE_NATIVE_HANGUL="0"))
        self.enterContext(patch.object(PagedEditor, "render", autospec=True, side_effect=self.converter.render))
        for module in (preview, paged_editor):
            self.enterContext(patch.object(module, "rhwp_command", return_value="synthetic-rhwp"))
            self.enterContext(patch.object(module, "run_converter", self.converter))

    def source_package(self):
        plain = [("0", [("0", text)]) for text in ("첫 페이지", "둘째 페이지", "셋째 페이지", "넷째 페이지")]
        styled = ("1", [("0", "가A12 앞 문단 "), ("1", "굵은 글"), ("0", " 뒤 Z89")])
        return package([*plain, styled, ("0", [("0", "다섯째 페이지")])], para_styles=("0", "1"))

    def worker_package(self, data, *, neighbor=None):
        """Add the stored rows that only the worker's layout supplies."""
        with open_package(data) as archive:
            root = parse_part(archive, SECTION)
            for index, item in enumerate(root.findall(HANGUL + "p")):
                rows = etree.SubElement(item, HANGUL + "linesegarray")
                etree.SubElement(rows, HANGUL + "lineseg", textpos="0", vertpos=str(1000 * (index + 1)))
            if neighbor is not None:
                root.find(f"{HANGUL}p/{HANGUL}run/{HANGUL}t").text = neighbor
            return rewrite_package(archive, {SECTION: root})

    def publish(self, extension, source, body):
        """Wrap an edited body. A spare HWP sector changes the digest and keeps every stream."""
        if extension == "hwpx":
            return body
        data = source + bytes(512)
        self.converter.bodies[data] = body
        return data

    def structure(self, extension, data):
        header, roots = sections(self.converter.package(extension, data))
        return section_structure(header, roots[0])

    @staticmethod
    def worker_frame(catalog, *, page=4, count=6):
        meta = {"geometry": {"page": page - 1, "pageCount": count}, "caretPage": page - 1,
                "caret": {"rects": [[40, 60, 40, 80]]}, "treeBuilds": 1,
                "timings": dict.fromkeys(("layoutMs", "glyphMs", "rasterMs", "catalogMs"), 1)}
        return meta, catalog, b"synthetic pixels"

    def press_enter(self, editor, offset, text_edit=None):
        return editor.page(4, operation="hangul_text_break", target={"id": self.TARGET},
                           value={"digest": editor.current_key}, selection=[offset, offset], text_edit=text_edit)

    def test_native_split_reuses_cached_prefix_and_matches_reference(self):
        # The reference is GitDoc's own package split. Only the isolated case compares pixels and layout.
        body = self.source_package()
        for extension, overflow, offset in product(("hwp", "hwpx"), (False, True),
                                                   (self.BODY.index("뒤"), len(self.BODY))):
            with self.subTest(format=extension, overflow=overflow, offset=offset):
                reference = split_hwpx(body, 0, 4, offset, offset)
                laid_out = self.worker_package(reference)
                if extension == "hwp":
                    source = self.converter.envelope(body)
                    # A spare sector changes the file digest and keeps every stream.
                    checkpoint = source + bytes(512)
                    self.converter.bodies[checkpoint] = laid_out
                else:
                    source, checkpoint = body, laid_out
                page, count = (5, 7) if overflow else (4, 6)
                worker = ResidentWorker(source, checkpoint, self.worker_frame(laid_out, page=page, count=count))
                with closing(PagedEditor(extension, source)) as editor:
                    editor.page(4)
                    editor.native, editor.native_executable = worker, "/synthetic/worker"
                    before = editor.current_key
                    self.converter.commands.clear()
                    result = self.press_enter(editor, offset)

                    caret = {"section": 0, "paragraph": 5, "first": 0, "last": 0}
                    self.assertEqual(worker.calls, [
                        ("paragraphBreak", self.TARGET, self.BODY, offset, offset, ""),
                        ("render", 4, True, caret, True),
                    ])
                    self.assertEqual(self.converter.commands, [])
                    self.assertEqual((result["break_backend"], result["break_render_backend"], result["page"]),
                                     ("native-rhwp", "native-rhwp", page))
                    self.assertEqual(result["hangul_reuse_prefix"], {"base": before, "pages": 3})
                    self.assertEqual((result["selected"], result["hangul_selection"]), ({"id": hwp_id(0, 5)}, [0, 0]))
                    published = editor.data
                    self.assertEqual(result["edit_digest"], hashlib.sha256(published).hexdigest())
                    self.assertEqual(self.structure(extension, published), self.structure("hwpx", reference))
                    if extension == "hwp":
                        self.assertEqual(published, checkpoint)
                    else:
                        paragraphs = sections(published)[1][0].findall(HANGUL + "p")
                        rows = [[row.get("vertpos") for row in item.iter(HANGUL + "lineseg")] for item in paragraphs]
                        self.assertEqual(rows, [[], [], [], [], ["5000"], ["6000"], []])

                    undone = editor.page(4, operation="undo")
                    self.assertEqual(editor.data, source)
                    self.assertEqual((undone["selected"], undone["hangul_selection"]),
                                     ({"id": self.TARGET}, [offset, offset]))
                    redone = editor.page(4, operation="redo")
                    self.assertEqual(editor.data, published)
                    self.assertEqual((redone["selected"], redone["hangul_selection"]),
                                     ({"id": hwp_id(0, 5)}, [0, 0]))

    def test_unverified_native_split_uses_the_compatibility_edit(self):
        body = self.source_package()
        offset = self.BODY.index("뒤")
        reference = split_hwpx(body, 0, 4, offset, offset)
        laid_out = self.worker_package(reference)
        changed = self.worker_package(reference, neighbor="바뀐 페이지")
        no_caret = self.worker_frame(laid_out)
        del no_caret[0]["caretPage"]
        for extension in ("hwp", "hwpx"):
            source = body if extension == "hwpx" else self.converter.envelope(body)
            # The HWP envelope for a changed body also changes a protected stream.
            damaged = changed if extension == "hwpx" else self.converter.envelope(changed)
            valid = laid_out if extension == "hwpx" else source + bytes(512)
            for label, checkpoint, frame, options, requests in (
                ("old worker", valid, self.worker_frame(laid_out), {"paragraph_break": False}, 0),
                ("worker exit", valid, self.worker_frame(laid_out), {"error": BrokenPipeError()}, 1),
                ("changed neighbor", damaged, self.worker_frame(changed), {}, 1),
                ("missing caret", valid, no_caret, {}, 2),
            ):
                with self.subTest(format=extension, case=label), closing(PagedEditor(extension, source)) as editor:
                    worker = ResidentWorker(source, checkpoint, frame, **options)
                    editor.page(4)
                    editor.native, editor.native_executable = worker, "/synthetic/worker"
                    result = self.press_enter(editor, offset)
                    self.assertEqual(len(worker.calls), requests)
                    self.assertEqual(worker.closed, requests > 0)
                    self.assertEqual((result["break_backend"], result["break_render_backend"]),
                                     ("hwpx-xml" if extension == "hwpx" else "rhwp-cli", "pdf"))
                    self.assertNotIn("hangul_reuse_prefix", result)
                    self.assertEqual((result["selected"], result["hangul_selection"]), ({"id": hwp_id(0, 5)}, [0, 0]))
                    self.assertEqual(self.structure(extension, editor.data), self.structure("hwpx", reference))

    def test_required_native_split_failure_stops_without_the_compatibility_edit(self):
        body = self.source_package()
        offset = self.BODY.index("뒤")
        for extension in ("hwp", "hwpx"):
            source = body if extension == "hwpx" else self.converter.envelope(body)
            with self.subTest(format=extension), closing(PagedEditor(extension, source)) as editor:
                editor.page(4)
                worker = ResidentWorker(source, None, None, error=BrokenPipeError())
                worker.alive = lambda: True
                editor.native, editor.native_executable, editor.native_required = worker, "/synthetic/worker", True
                self.converter.commands.clear()
                with self.assertRaisesRegex(preview.PreviewError, paged_editor.NATIVE_HANGUL_REQUIRED):
                    self.press_enter(editor, offset)
                self.assertTrue(worker.closed)
                self.assertEqual(self.converter.commands, [])
                self.assertEqual((editor.data, editor.position), (source, 0))

    def test_required_native_enter_keeps_pending_marks(self):
        body = self.source_package()
        bold, offset = self.BODY.index("굵"), self.BODY.index("뒤")
        typed = self.BODY[:offset] + "새" + self.BODY[offset:]
        cases = (
            ("typed", typed, [[offset, offset + 1, 2, 2]], offset + 1,
             [(0, 0), (bold, 1), (bold + 4, 0), (offset, 2)], ["text", "open", "paragraphBreak", "render"]),
            ("format only", self.BODY, [[0, 1, 2, 2]], offset,
             [(0, 2), (1, 0), (bold, 1), (bold + 4, 0)], ["open", "paragraphBreak", "render"]),
        )

        def checkpoint(data, _original, planned, _section):
            return self.publish("hwp", data, planned)

        for extension, (label, text, marks, caret, expected, calls) in product(("hwp", "hwpx"), cases):
            source = body if extension == "hwpx" else self.converter.envelope(body)
            with (
                self.subTest(format=extension, case=label),
                closing(PagedEditor(extension, source)) as editor,
                patch.object(PagedEditor, "split_paragraph",
                             side_effect=AssertionError("Enter used the compatibility editor")),
                patch.object(paged_editor, "checkpoint_hwp_marks", side_effect=checkpoint),
            ):
                editor.page(4)
                worker = EditingWorker(self, extension, source)
                editor.native, editor.native_executable, editor.native_required = worker, "/synthetic/worker", True
                result = self.press_enter(editor, caret, {
                    "target": {"id": self.TARGET}, "text": text, "marks": marks})
                self.assertEqual(worker.calls, calls)
                self.assertFalse(worker.closed)
                self.assertEqual((result["break_backend"], result["break_render_backend"]), ("native-rhwp",) * 2)
                self.assertEqual((result["selected"], result["hangul_selection"]), ({"id": hwp_id(0, 5)}, [0, 0]))
                saved = self.converter.package(extension, editor.data)
                texts = dict(hwp_paragraphs(saved))
                self.assertEqual((texts[0, 4], texts[0, 5]), (text[:caret], text[caret:]))
                marks_at = declared_character_readers(saved)[3]
                self.assertEqual(marks_at(self.TARGET, text[:caret]), expected)
                self.assertEqual(marks_at(hwp_id(0, 5), text[caret:]), [(0, 0)])

                editor.page(4, operation="undo")
                joined = self.converter.package(extension, editor.data)
                self.assertEqual(dict(hwp_paragraphs(joined))[0, 4], text)
                self.assertEqual(declared_character_readers(joined)[3](self.TARGET, text)[:4], expected)

    def test_required_native_enter_never_drops_formatting_it_cannot_apply(self):
        body = self.source_package()
        edit = {"target": {"id": self.TARGET}, "text": self.BODY, "marks": [[0, 1, 2, 2]]}
        for label, change, load_error, format_error, message, calls in (
            ("sizes", {"sizes": [[0, 1, 20]]}, None, None, paged_editor.NATIVE_HANGUL_BREAK_UNSUPPORTED, []),
            ("worker exit", {}, BrokenPipeError(), None, paged_editor.NATIVE_HANGUL_REQUIRED, ["open"]),
            ("format", {}, None, ValueError("synthetic format"), "synthetic format", []),
        ):
            with self.subTest(case=label), closing(PagedEditor("hwpx", body)) as editor:
                editor.page(4)
                worker = EditingWorker(self, "hwpx", body, load_error=load_error)
                editor.native, editor.native_executable, editor.native_required = worker, "/synthetic/worker", True
                with patch.object(paged_editor, "format_paragraph", side_effect=format_error,
                                  wraps=paged_editor.format_paragraph), \
                        self.assertRaisesRegex((ValueError, preview.PreviewError), message):
                    self.press_enter(editor, self.BODY.index("뒤"), {**edit, **change})
                self.assertEqual(worker.calls, calls)
                self.assertEqual(worker.closed, label != "sizes")
                self.assertEqual((editor.data, editor.position), (body, 0))

    def test_enter_saves_and_reopens_two_paragraphs_in_hwp_and_hwpx(self):
        from desktop.bridge import CanvasSession, content, detail, register, save_file, versions
        from qa.engine_contracts.document_repository import document_repository
        import store

        body = "앞문단 A12 굵은글 뒤문단 B34"
        caret = body.index("뒤문단")
        original = package([("0", [("0", "보호 R78")]),
                            ("1", [("0", "앞문단 A12 "), ("1", "굵은글"), ("0", " 뒤문단 B34")]),
                            ("0", [("0", "후속 S90")])], para_styles=("0", "1"))
        final = ["보호 R78", body[:caret], body[caret:], "후속 S90", ""]
        expected_text = "\n".join(line.strip() for line in final if line)
        for extension in ("hwp", "hwpx"):
            with (
                self.subTest(format=extension),
                TemporaryDirectory() as directory,
                closing(CanvasSession()) as canvas,
                document_repository(),
                patch("extract.subprocess.run", side_effect=CalledProcessError(1, "hwp5txt")),
            ):
                store.set_desktop_review(False)
                source = original if extension == "hwpx" else self.converter.envelope(original)
                path = Path(directory) / f"paragraphs.{extension}"
                path.write_bytes(source)
                before, _, _ = self.structure(extension, source)
                doc = register(str(path), f"Synthetic paragraph break {extension}")
                base = detail(doc, "main")["branch"]["head_id"]
                canvas.open(doc, "main", base, 1)
                for paragraph, offset in ((1, caret), (3, len("후속 S90"))):
                    result = canvas.page(number=1, operation="hangul_text_break", target={"id": hwp_id(0, paragraph)},
                                         value={"digest": canvas.working.current_key}, selection=[offset, offset])
                    self.assertEqual((result["selected"], result["hangul_selection"]),
                                     ({"id": hwp_id(0, paragraph + 1)}, [0, 0]))
                canvas.page(number=1, operation="undo")
                canvas.page(number=1, operation="redo")
                saved = canvas.save(f"Synthetic paragraph break {extension}", 1)

                exported = Path(directory) / f"saved.{extension}"
                save_file(doc, saved["id"], str(exported), extension, overwrite=False)
                data = exported.read_bytes()
                xml = self.converter.package(extension, data)
                self.assertEqual([text for _, text in sorted(hwp_paragraphs(xml))], final)
                self.assertEqual(self.structure(extension, data)[0], before)
                self.assertEqual(list(sections(xml)[1][0].iter(HANGUL + "lineBreak")), [])
                self.assertEqual(versions(doc, [saved["id"]], text=True)[0]["extracted"], expected_text)
                self.assertEqual(content(doc, base), source)
                self.assertEqual(path.read_bytes(), source)

                imported = register(str(exported), f"Reopened paragraph break {extension}")
                head = detail(imported, "main")["branch"]["head_id"]
                reopened = canvas.open(imported, "main", head, 1)
                self.assertEqual(canvas.extension, extension)
                self.assertEqual([item["text"] for item in reopened["objects"]], final)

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


if __name__ == "__main__":
    unittest.main()
