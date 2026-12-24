"""Enter splits Hangul body paragraphs in the source format; Shift+Enter keeps a line break."""

from contextlib import closing
import hashlib
import io
from itertools import product
from math import ceil, floor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

from desktop.hangul_format import HANGUL, HEADER, HH, format_paragraph, set_text_with_breaks
from desktop.hangul_paragraphs import (
    BREAK_MISMATCH, BREAK_UNSUPPORTED, blank_paragraphs, section_structure, sections,
    split_hwpx, split_plan, verify_split,
)
from extract import extract_for_version
from gitdoc.domain.comparison import text_diff

SECTION = "Contents/section0.xml"
SECTION_TAG = "{http://www.hancom.co.kr/hwpml/2011/section}sec"


def package(paragraphs, *, para_styles=("0",)):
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
    root = etree.Element(SECTION_TAG)
    for index, (para_style, runs) in enumerate(paragraphs):
        paragraph = etree.SubElement(root, HANGUL + "p", id=str(index), paraPrIDRef=para_style, styleIDRef="0")
        for char_style, value in runs:
            run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef=char_style)
            if value is not None:
                set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr(HEADER, etree.tostring(header))
        archive.writestr(SECTION, etree.tostring(root))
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
        from editing import open_package, parse_part, rewrite_package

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


class DesktopParagraphBreakTests(unittest.TestCase):
    def test_native_split_reuses_cached_prefix_and_matches_reference(self):
        from blank_documents import blank_hangul
        from desktop.exporting import convert_format
        from desktop.hangul_native import NativeHangul, native_worker
        from editing import open_package, parse_part, rewrite_package
        from preview import PreviewError, rhwp_command

        executable = native_worker()
        if not executable:
            self.skipTest("requires the native Hangul worker")
        try:
            rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        body = "가A12 앞 문단 굵은 글 뒤 Z89"
        template = blank_hangul("hwpx")

        def fixture(extension, padding=0, *, short=False):
            with open_package(template) as archive:
                root = parse_part(archive, SECTION)
                first = root.find(HANGUL + "p")
                # rhwp fills missing rows with cumulative vertical positions.
                # An explicit page break stays independent of that coordinate system.
                for segments in first.findall(HANGUL + "linesegarray"):
                    first.remove(segments)
                if short:
                    page = first.find(f".//{HANGUL}pagePr")
                    margin = page.find(HANGUL + "margin")
                    margins = sum(int(margin.get(key, "0")) for key in ("top", "bottom", "header", "footer"))
                    page.set("height", str(margins + 5_000))
                paragraphs = [
                    ("첫 페이지", False), ("둘째 페이지", True), ("셋째 페이지", True),
                    ("넷째 페이지", True), *[("채움", False)] * padding,
                    (body, False), ("다섯째 페이지", True), ("여섯째 페이지", True),
                ]
                for index, (value, page_break) in enumerate(paragraphs):
                    item = first if not index else etree.SubElement(root, HANGUL + "p", **dict(first.attrib))
                    item.set("id", str(index))
                    item.set("pageBreak", "1" if page_break else "0")
                    item.set("columnBreak", "0")
                    run = etree.SubElement(item, HANGUL + "run", charPrIDRef="0")
                    etree.SubElement(run, HANGUL + "t").text = value
                hwpx = rewrite_package(archive, {SECTION: root})
            return hwpx if extension == "hwpx" else convert_format("hwpx", "hwp", hwpx)

        def load(worker, extension, source):
            worker.load(extension, source, hashlib.sha256(source).hexdigest())
            opened, _, _ = worker.render(4, True)
            return opened["geometry"]["pageCount"]

        for extension in ("hwp", "hwpx"):
            for overflow, offset in product((False, True), (body.index("뒤"), len(body))):
                with self.subTest(format=extension, offset=offset, overflow=overflow), closing(
                        NativeHangul(executable)) as worker:
                    source = fixture(extension, short=overflow)
                    padding = 0
                    if overflow:
                        for next_padding in range(1, 9):
                            candidate = fixture(extension, next_padding, short=True)
                            if load(worker, extension, candidate) > 6:
                                break
                            source, padding = candidate, next_padding
                        else:
                            self.fail("short page did not overflow")
                    self.assertEqual(load(worker, extension, source), 6)
                    self.assert_native_split_matches_reference(
                        worker, 4 + padding, body, offset, overflow=overflow, protected_text="넷째 페이지")

    def assert_native_split_matches_reference(self, worker, paragraph, body, offset, *, overflow, protected_text):
        from desktop.hangul_native import hwp_id
        from PIL import Image

        def frame_payload(frame):
            meta, _, pixels = frame
            return meta["geometry"], meta["glyphs"], meta["fragments"], meta["caret"], pixels

        def guard(frame):
            meta, _, pixels = frame
            glyph = next(item for item in meta["glyphs"] if item["text"] == protected_text)
            width, height = meta["width"], meta["height"]
            page = meta["geometry"]["tree"]["bbox"]
            # Each native glyph box contains page-space left, top, right and bottom edges.
            self.assertEqual([index for index, _ in glyph["boxes"]],
                             [index for index, char in enumerate(glyph["text"]) if not char.isspace()])
            boxes = [bounds for _, bounds in glyph["boxes"]]
            region = (
                max(0, floor(min(box[0] for box in boxes) * width / page["w"]) - 1),
                max(0, floor(min(box[1] for box in boxes) * height / page["h"]) - 1),
                min(width, ceil(max(box[2] for box in boxes) * width / page["w"]) + 1),
                min(height, ceil(max(box[3] for box in boxes) * height / page["h"]) + 1),
            )
            self.assertLess(region[0], region[2])
            self.assertLess(region[1], region[3])
            crop = Image.frombytes("RGBA", (width, height), pixels).crop(region)
            self.assertLess(crop.getchannel("R").getextrema()[0], 255, "Protected text must paint pixels")
            return glyph, region, crop.tobytes()

        protected = [worker.render(page, False, passive=True) for page in (1, 2, 3)]
        old_page = worker.render(4, False)
        worker.edit("paragraphBreak", hwp_id(0, paragraph), body, offset, offset, insert="")
        self.assertEqual(worker.last_edit["reusedPrefixPages"], 3)
        self.assertEqual(worker.last_edit["typesetPages"], 2 if overflow else 1)
        caret = dict(section=0, paragraph=paragraph + 1, first=0, last=0)
        selected = worker.render(4, False, caret, follow_caret=True)
        destination = 5 if overflow else 4
        count = 7 if overflow else 6
        self.assertEqual(selected[0]["caretPage"], destination - 1)
        self.assertEqual(selected[0]["geometry"]["pageCount"], count)
        self.assertTrue(selected[0]["caret"]["rects"])
        self.assertEqual(selected[0]["revision"], worker.revision)
        pages = [worker.render(page, False, passive=True) for page in (1, 2, 3)]
        for before, after in zip(protected, pages):
            before[0]["geometry"]["pageCount"] = count
            self.assertEqual(frame_payload(after), frame_payload(before))
            self.assertEqual(after[0]["revision"], worker.revision)
            self.assertEqual(after[0]["treeBuilds"], 0)
            self.assertEqual(after[0]["timings"]["rasterPixels"], 0)
        pages.extend(selected if page == destination else worker.render(page, False)
                     for page in range(4, count + 1))
        # The paragraph at the top of the edited page never moves.
        self.assertEqual(guard(old_page), guard(pages[3]))

        reference = [worker.render(1, False, reference_layout=True)]
        reference.extend(worker.render(page, False, caret if page == destination else None)
                         for page in range(2, count + 1))
        for incremental, fresh in zip(pages, reference):
            self.assertEqual(frame_payload(incremental), frame_payload(fresh))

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

    def test_enter_saves_and_reopens_two_paragraphs_in_hwp_and_hwpx(self):
        from blank_documents import blank_hangul
        from desktop.bridge import CanvasSession, content, detail, register, save_file, versions
        from desktop.exporting import convert_format
        from desktop.paged_editor import hangul_xml, hwp_id, hwp_paragraphs
        from editing import open_package, parse_part, rewrite_package
        from preview import PreviewError, rhwp_command
        import store

        try:
            rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        body = "앞문단 A12 굵은글 뒤문단 B34"
        caret = body.index("뒤문단")
        with open_package(blank_hangul("hwpx")) as archive:
            root = parse_part(archive, SECTION)
            guard = root.find(HANGUL + "p")
            if (segments := guard.find(HANGUL + "linesegarray")) is not None:
                guard.remove(segments)
            for index, value in enumerate(("보호 R78", body, "후속 S90")):
                paragraph = guard if not index else etree.SubElement(root, HANGUL + "p", **dict(guard.attrib))
                paragraph.set("id", str(index))
                run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef="0")
                set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
            hwpx = rewrite_package(archive, {SECTION: root})
        bold = body.index("굵은글")
        for effect, value, span in (
            ("bold", True, (bold, bold + 3)), ("italic", True, (bold, bold + 3)),
            ("underline", True, (bold, bold + 3)), ("size", 18, (bold, bold + 3)),
            ("color", "3145A6", (caret, caret + 3)),
        ):
            hwpx = format_paragraph(hwpx, 0, 1, effect, value, selection=span, original=body)

        def structure(path):
            xml = hangul_xml(path)
            header, roots = sections(xml)
            chars, controls, _ = section_structure(header, roots[0])
            with open_package(xml) as archive:
                section = parse_part(archive, SECTION)
            texts = [text for _, text in sorted(hwp_paragraphs(xml))]
            return texts, len(section.findall(HANGUL + "p")), len(list(section.iter(HANGUL + "lineBreak"))), chars

        for extension in ("hwp", "hwpx"):
            with self.subTest(format=extension), TemporaryDirectory() as directory, patch.object(
                store, "DATABASE", Path(directory) / "synthetic.sqlite3"
            ), closing(CanvasSession()) as canvas:
                store.initialize()
                store.set_desktop_review(False)
                folder = Path(directory)
                original = hwpx if extension == "hwpx" else convert_format("hwpx", "hwp", hwpx)
                source = folder / f"paragraphs.{extension}"
                source.write_bytes(original)
                _, _, _, before_chars = structure(source)

                def current(stage):
                    path = folder / f"{stage}.{extension}"
                    path.write_bytes(canvas.working.final_data())
                    return structure(path)

                doc = register(str(source), f"Synthetic paragraph break {extension}")
                base = detail(doc, "main")["branch"]["head_id"]
                opened = canvas.open(doc, "main", base, 1)
                item = next(item for item in opened["objects"] if item["text"] == body)
                self.assertEqual(item["id"], hwp_id(0, 1))

                request = dict(number=1, operation="hangul_text_break", target={"id": item["id"]},
                               value={"digest": opened["edit_digest"]}, selection=[caret, caret])
                state = canvas.working.data, list(canvas.working.states), canvas.working.current_key
                with patch.object(canvas.working, "hwp_shapes_allowed", False), self.assertRaisesRegex(
                        ValueError, "보호된 한글 문서"):
                    canvas.page(**request, text_edit={"target": {"id": item["id"]}, "text": "보호 확인"})
                self.assertEqual((canvas.working.data, canvas.working.states, canvas.working.current_key), state)
                self.assertEqual(detail(doc, "main")["branch"]["head_id"], base)

                split = canvas.page(**request)
                expected = ["보호 R78", body[:caret], body[caret:], "후속 S90"]
                texts, count, breaks, chars = current("split")
                self.assertEqual((texts, count, breaks), (expected, 4, 0))
                self.assertEqual(chars, before_chars)
                if extension == "hwpx":
                    with open_package(original) as old, open_package(canvas.working.data) as new:
                        self.assertEqual(old.namelist(), new.namelist())
                        for part in old.namelist():
                            if part != SECTION:
                                self.assertEqual(old.read(part), new.read(part), part)
                        old_paragraphs = parse_part(old, SECTION).findall(HANGUL + "p")
                        new_paragraphs = parse_part(new, SECTION).findall(HANGUL + "p")
                        for index, updated in ((0, 0), (2, 3)):
                            self.assertEqual(etree.tostring(old_paragraphs[index]),
                                             etree.tostring(new_paragraphs[updated]))
                self.assertEqual(split["selected"], {"id": hwp_id(0, 2)})
                self.assertEqual(split["hangul_selection"], [0, 0])
                visible = {obj["id"]: obj for obj in split["objects"]}
                self.assertEqual(visible[hwp_id(0, 1)]["text"], body[:caret])
                self.assertEqual(visible[hwp_id(0, 2)]["text"], body[caret:])
                self.assertGreater(visible[hwp_id(0, 2)]["box"][1], visible[hwp_id(0, 1)]["box"][1])

                typed = canvas.page(number=1, text_edit={"target": {"id": hwp_id(0, 2)},
                                                         "text": "새 " + body[caret:], "hangul_caret": 2})
                self.assertEqual(typed["hangul_selection"], [2, 2])
                self.assertEqual(current("typed")[0], ["보호 R78", body[:caret], "새 " + body[caret:], "후속 S90"])
                canvas.page(number=1, operation="undo")
                undone = canvas.page(number=1, operation="undo")
                self.assertEqual(current("undo")[:3], (["보호 R78", body, "후속 S90"], 3, 0))
                with self.subTest(stage="undo caret"):
                    self.assertEqual(
                        (undone.get("selected"), undone.get("hangul_selection")),
                        ({"id": hwp_id(0, 1)}, [caret, caret]),
                    )
                redone = canvas.page(number=1, operation="redo")
                self.assertEqual(current("redo")[:3], (expected, 4, 0))
                with self.subTest(stage="redo caret"):
                    self.assertEqual(
                        (redone.get("selected"), redone.get("hangul_selection")),
                        ({"id": hwp_id(0, 2)}, [0, 0]),
                    )
                canvas.page(number=1, operation="redo")

                # Enter at a paragraph end leaves the caret in an empty paragraph.
                tail = next(obj for obj in canvas.page(number=1)["objects"] if obj["text"] == "후속 S90")
                ended = canvas.page(number=1, operation="hangul_text_break", target={"id": tail["id"]},
                                    value={"digest": canvas.working.current_key}, selection=[6, 6])
                blank = next(obj for obj in ended["objects"] if obj["id"] == ended["selected"]["id"])
                self.assertEqual((blank["text"], blank.get("blank_caret")), ("", True))
                final = ["보호 R78", body[:caret], "새 " + body[caret:], "후속 S90", ""]
                self.assertEqual(current("blank")[:3], (final, 5, 0))

                # The native Shift+Enter path submits an in-paragraph text edit.
                soft = body[:4] + "\n" + body[4:caret]
                canvas.page(number=1, text_edit={"target": {"id": hwp_id(0, 1)},
                                                 "text": soft, "hangul_caret": len(soft)})
                final[1] = soft
                self.assertEqual(current("soft-break")[:3], (final, 5, 1))

                version = canvas.save(f"Synthetic paragraph break {extension}", 1)
                saved = versions(doc, [version["id"]], text=True)[0]
                expected_text = "\n".join(line.strip() for line in "\n".join(final).splitlines() if line.strip())
                self.assertEqual(saved["extracted"], expected_text)
                self.assertEqual(content(doc, base), original)
                exported = folder / f"saved.{extension}"
                save_file(doc, version["id"], str(exported), extension, overwrite=False)
                self.assertEqual(structure(exported)[:3], (final, 5, 1))
                imported = register(str(exported), f"Reopened paragraph break {extension}")
                head = detail(imported, "main")["branch"]["head_id"]
                self.assertEqual(versions(imported, [head], text=True)[0]["extracted"], expected_text)
                reopened = canvas.open(imported, "main", head, 1)
                self.assertEqual(canvas.extension, extension)
                ids = {obj["text"]: obj["id"] for obj in reopened["objects"]}
                self.assertEqual((ids[soft], ids["새 " + body[caret:]]), (hwp_id(0, 1), hwp_id(0, 2)))
                self.assertEqual(source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
