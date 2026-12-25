import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lxml import etree

import store
from qa.engine_contracts.document_repository import document_repository
from blank_documents import blank_bytes
from desktop.bridge import CanvasSession, save_file
from desktop.document_objects import HANGUL
from desktop.exporting import convert_format
from desktop.hangul_format import (
    HEADER, HH, TOGGLES, declared_character_readers, declared_font_names, format_paragraph, text_with_breaks,
)
from desktop.paged_editor import checkpoint_hwp_marks, rhwp
from editing import open_package, parse_part, rewrite_package
from font_policy import editor_font_families
from mcp_server import get_preview_info, register_document, render_document_page
from preview import PreviewError, rhwp_command
from workflow import review_revision


def record_state(content, extension):
    if extension == "hwp":
        content = convert_format("hwp", "hwpx", content)
    with open_package(content) as archive:
        header = parse_part(archive, HEADER)
        section = parse_part(archive, "Contents/section0.xml")
    state = {}
    for paragraph in section.findall(HANGUL+"p"):
        run = next((run for run in paragraph.findall(HANGUL+"run")
                    if (text := run.find(HANGUL+"t")) is not None and (text.text or "").strip()), None)
        if run is None:
            continue
        char = next(node for node in header.iter(HH+"charPr") if node.get("id") == run.get("charPrIDRef"))
        para = next(node for node in header.iter(HH+"paraPr") if node.get("id") == paragraph.get("paraPrIDRef"))
        state[run.find(HANGUL+"t").text] = {
            "bold": char.find(HH+"bold") is not None,
            "italic": char.find(HH+"italic") is not None,
            "underline": char.find(HH+"underline").get("type"),
            "color": char.get("textColor"), "height": char.get("height"),
            "align": para.find(HH+"align").get("horizontal"),
            "spacing": {item.get("value") for item in para.iter(HH+"lineSpacing")},
        }
    return state


def character_font_refs(data):
    with open_package(data) as archive:
        header = parse_part(archive, HEADER)
        section = parse_part(archive, "Contents/section0.xml")
    refs = {node.get("id"): node.find(HH + "fontRef").attrib for node in header.iter(HH + "charPr")}
    return [[dict(refs[run.get("charPrIDRef")])
             for run in paragraph.findall(HANGUL + "run")
             for node in run.findall(HANGUL + "t")
             for _ in text_with_breaks(node)]
            for paragraph in section.findall(HANGUL + "p")]


def page_pixels(page):
    """Rendered page bytes from the PDF preview or the native rhwp frame."""
    if "image" in page:
        image = Path(page["image"]).read_bytes()
        assert image.startswith(b"\x89PNG"), "canvas did not render a PNG preview"
        return image
    return Path(page["native_frame"]["path"]).read_bytes()


class HangulFormattingTests(unittest.TestCase):
    def test_explicit_hangul_toggles_only_change_the_target_mark(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        text = "가A나B다"
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "blank.hwp").write_bytes(blank_bytes("hwp"))
            rhwp(["edit", "insert-text", "blank.hwp", "--text", "앞 문단", "-o", "before.hwp"], folder)
            rhwp(["edit", "split-paragraph", "before.hwp", "--offset", "4", "-o", "split.hwp"], folder)
            rhwp(["edit", "insert-text", "split.hwp", "--para", "1", "--text", text, "-o", "text.hwp"], folder)
            original = convert_format("hwp", "hwpx", (folder / "text.hwp").read_bytes())
            original = format_paragraph(original, 0, 1, "size", None, original=text,
                                        character_marks=[(1, 3, 15, 15)])
            binary = convert_format("hwpx", "hwp", original)

            def marks(data):
                return declared_character_readers(data)[3](2, text)

            self.assertEqual(marks(original), [(0, 0), (1, 15), (3, 0)])
            for bit, operation in enumerate(TOGGLES):
                for enabled, selection, expected in [
                    (False, (1, 2), [(0, 0), (1, 15 ^ (1 << bit)), (2, 15), (3, 0)]),
                    (True, (2, 4), [(0, 0), (1, 15), (3, 1 << bit), (4, 0)]),
                ]:
                    with self.subTest(operation=operation, enabled=enabled):
                        planned = format_paragraph(original, 0, 1, operation, enabled,
                                                   original=text, selection=selection)
                        self.assertEqual(marks(planned), expected)
                        reopened = convert_format("hwp", "hwpx", binary)
                        native_plan = format_paragraph(reopened, 0, 1, operation, enabled,
                                                       original=text, selection=selection)
                        updated = checkpoint_hwp_marks(binary, reopened, native_plan, 0)
                        self.assertEqual(marks(convert_format("hwp", "hwpx", updated)), expected)

    def test_language_font_round_trip_keeps_other_slots_and_adjacent_content(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "blank.hwp").write_bytes(blank_bytes("hwp"))
            rhwp(["edit", "insert-text", "blank.hwp", "--text", "이전 문단", "-o", "before.hwp"], folder)
            rhwp(["edit", "split-paragraph", "before.hwp", "--offset", "5", "-o", "split.hwp"], folder)
            text = "앞A한B글C뒤"
            rhwp(["edit", "insert-text", "split.hwp", "--para", "1", "--text", text, "-o", "plain.hwp"], folder)
            hwpx = convert_format("hwp", "hwpx", (folder / "plain.hwp").read_bytes())
            with open_package(hwpx) as archive:
                header = parse_part(archive, HEADER)
                group = next(item for item in header.iter(HH + "fontface") if item.get("lang") == "LATIN")
                group.set("fontCnt", "2")
                etree.SubElement(group, HH + "font", id="1", face="Arial", type="TTF", isEmbedded="0")
                hwpx = rewrite_package(archive, {HEADER: header})
            hwpx = format_paragraph(hwpx, 0, 1, "bold", None, selection=[0, 4], original=text)
            with patch.object(store, "DATABASE", folder / "language-font.sqlite3"), document_repository():
                store.set_desktop_review(True)
                for extension, data in {"hwp": convert_format("hwpx", "hwp", hwpx), "hwpx": hwpx}.items():
                    with self.subTest(extension=extension):
                        self.check_language_font(folder, extension, data, text)

    def check_language_font(self, folder, extension, data, text):
        source = folder / f"language-font.{extension}"
        source.write_bytes(data)
        entry = register_document(str(source), extension)["version"]
        doc, base = entry["document_id"], entry["id"]
        canvas = CanvasSession()
        self.addCleanup(canvas.close)
        initial = canvas.open(doc, "main", base, 1)
        original_image = page_pixels(initial)
        self.assertIn("Arial", initial["hangul_language_fonts"]["latin"])
        self.assertNotIn("Arial", initial["hangul_language_fonts"]["hangul"])
        target = next({"id": item["id"]} for item in initial["objects"] if item["text"] == text)
        selection = [2, 5]
        value = {"language": "latin", "face": "Arial"}
        for bad, bounds in [(value, None), (dict(value, language="hangul"), selection),
                            (dict(value, language=[]), selection), (dict(value, face=[]), selection)]:
            with self.assertRaises(ValueError):
                canvas.page(number=1, operation="font_language", target=target, selection=bounds, value=bad)
        self.assertEqual(canvas.working.data, data)
        result = canvas.page(number=1, operation="font_language", target=target, selection=selection, value=value)
        self.assertEqual(result["hangul_selection"], selection)
        modified = canvas.working.data
        canvas.page(number=1, operation="font_language", target=target, selection=selection, value=value)
        self.assertEqual(canvas.working.data, modified)
        canvas.page(number=1, operation="undo")
        self.assertEqual(canvas.working.data, data)
        canvas.page(number=1, operation="redo")
        self.assertEqual(canvas.working.data, modified)
        proposal = canvas.save("Change the Latin slot of selected characters", 1)
        with store.database(readonly=True) as db:
            self.assertEqual(store.find_version(db, doc, base, "content")["content"], data)
            saved = store.find_version(db, doc, proposal["id"], "content, extension")
        self.assertEqual((saved["extension"], saved["content"]), (extension, modified))
        self.assertEqual(character_styles(modified, extension), character_styles(data, extension))
        review_revision(doc, proposal["id"], "approve", base)
        exported = folder / f"reopened.{extension}"
        save_file(doc, proposal["id"], str(exported), extension)
        self.assertEqual(exported.read_bytes(), modified)
        imported = register_document(str(exported), f"Reopened {extension}")["version"]
        reopened = canvas.open(imported["document_id"], "main", imported["id"], 1)
        self.assertIn("이전 문단", [item["text"] for item in reopened["objects"]])
        before, after = (convert_format("hwp", "hwpx", content) if extension == "hwp" else content
                         for content in (data, exported.read_bytes()))
        original_faces = declared_font_names(before, target["id"], text)
        self.assertEqual(len(original_faces), len(text))
        self.assertEqual(declared_font_names(after, target["id"], text),
                         original_faces[:3] + ["Arial"] + original_faces[4:])
        expected_refs = character_font_refs(before)
        for index in range(*selection):
            expected_refs[1][index]["latin"] = "1"
        self.assertEqual(character_font_refs(after), expected_refs)
        reopened_image = page_pixels(reopened)
        self.assertTrue(reopened_image)
        if "Arial" in editor_font_families():
            self.assertNotEqual(reopened_image, original_image)

    def test_hwpx_formats_pending_multiline_text_and_preserves_layout_after_reopen(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory, patch.object(store, "DATABASE", Path(directory)/"format.sqlite"):
            path = Path(directory) / "rich.hwpx"
            self.enterContext(document_repository())
            store.set_desktop_review(True)
            original = blank_bytes("hwpx")
            path.write_bytes(original)
            record = register_document(str(path), "HWPX formatting fixture")["version"]
            doc, base = record["document_id"], record["id"]
            canvas = CanvasSession()
            self.addCleanup(canvas.close)
            before = canvas.open(doc, "main", base, 1)
            target = {"id": before["objects"][0]["id"]}
            text = "첫 줄\n두 번째 줄"
            selection = [4, len(text)]
            draft_text = {"target": target, "text": text}
            bold = canvas.page(number=1, operation="bold", target=target, value=None,
                               selection=selection, text_edit=draft_text)
            self.assertEqual(bold["objects"][0]["text"], text)
            self.assertEqual(bold["hangul_selection"], selection)
            self.assertEqual(canvas.page(number=1, operation="undo")["objects"][0]["text"], "")
            self.assertEqual(canvas.page(number=1, operation="redo")["objects"][0]["text"], text)
            for operation, value in [
                ("italic", None), ("underline", None), ("strike", None), ("size", 16),
                ("width", 110), ("tracking", -5), ("color", "345ABC"),
            ]:
                canvas.page(number=1, operation=operation, target=target, value=value, selection=selection)
            for operation, value in [
                ("align", "distribute"), ("spacing", {"mode": "fixed", "points": 14}),
                ("spacing", {"mode": "minimum", "points": 18}),
                ("indent", -6), ("space_before", 6), ("space_after", 12),
            ]:
                edited = canvas.page(number=1, operation=operation, target=target, value=value,
                                     selection=selection)
                self.assertEqual(edited["hangul_selection"], selection)
            draft = canvas.save("Verify HWPX character and paragraph formatting", 1)
            with store.database(readonly=True) as db:
                self.assertEqual(store.find_version(db, doc, base, "content")["content"], original)
                saved = store.find_version(db, doc, draft["id"], "content")["content"]
            with open_package(saved) as archive:
                header = parse_part(archive, HEADER)
                section = parse_part(archive, "Contents/section0.xml")
            paragraph = section.find(HANGUL + "p")
            runs = {text_with_breaks(child): run.get("charPrIDRef") for run in paragraph.findall(HANGUL + "run")
                    for child in run.findall(HANGUL + "t")}
            self.assertEqual("".join(runs), text)
            chars = {item.get("id"): item for item in header.iter(HH + "charPr")}
            selected = chars[runs["두 번째 줄"]]
            self.assertIsNone(chars[runs["첫 줄\n"]].find(HH + "bold"))
            self.assertIsNotNone(selected.find(HH + "bold"))
            self.assertIsNotNone(selected.find(HH + "italic"))
            for tag, attr, expected in (
                ("underline", "type", "BOTTOM"), ("strikeout", "shape", "SOLID"),
                ("ratio", "hangul", "110"), ("spacing", "hangul", "-5"),
            ):
                self.assertEqual(selected.find(HH + tag).get(attr), expected)
            self.assertEqual((selected.get("height"), selected.get("textColor")), ("1600", "#345ABC"))
            layout = next(item for item in header.iter(HH + "paraPr")
                          if item.get("id") == paragraph.get("paraPrIDRef"))
            self.assertEqual(layout.find(HH + "align").get("horizontal"), "DISTRIBUTE")
            self.assertEqual({(item.get("type"), item.get("value")) for item in layout.iter(HH + "lineSpacing")},
                             {("AT_LEAST", "900"), ("AT_LEAST", "1800")})
            margins = {name: {item.get("value") for margin in layout.iter(HH + "margin")
                              for item in margin if item.tag.endswith("}" + name)}
                       for name in ("intent", "prev", "next")}
            self.assertEqual(margins, {"intent": {"-300", "-600"}, "prev": {"300", "600"},
                                       "next": {"600", "1200"}})
            review_revision(doc, draft["id"], "approve", base)
            reopened = canvas.open(doc, "main", draft["id"], 1)
            self.assertEqual(reopened["objects"][0]["text"], text)
            self.assertTrue(reopened["objects"][0]["hangul_format"])

    def test_applies_a_new_font_to_pending_text_across_a_line_break(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory, patch.object(store, "DATABASE", Path(directory)/"font.sqlite3"):
            root = Path(directory)
            self.enterContext(document_repository())
            store.set_desktop_review(True)
            for extension in ("hwp", "hwpx"):
                with self.subTest(extension=extension):
                    file = root / f"sample.{extension}"
                    original = blank_bytes(extension)
                    file.write_bytes(original)
                    version = register_document(str(file), f"Font {extension}")["version"]
                    doc, base = version["document_id"], version["id"]
                    canvas = CanvasSession()
                    self.addCleanup(canvas.close)
                    result = canvas.open(doc, "main", base, 1)
                    self.assertIn("NanumMyeongjo", result["font_families"])
                    self.assertNotIn("NanumMyeongjo", result["hangul_fonts"])
                    target = {"id": result["objects"][0]["id"]}
                    value = "첫 줄\n다음 줄"
                    edited = canvas.page(number=1, operation="font", target=target, value="NanumMyeongjo",
                                         text_edit={"target": target, "text": value}, selection=[4, len(value)])
                    self.assertEqual(edited["objects"][0]["text"], value)
                    self.assertEqual(edited["hangul_selection"], [4, len(value)])
                    draft = canvas.save("Set font for second line", 1)
                    with store.database(readonly=True) as db:
                        self.assertEqual(store.find_version(db, doc, base, "content")["content"], original)
                        saved = store.find_version(db, doc, draft["id"], "content")["content"]
                    if extension == "hwp":
                        saved = convert_format("hwp", "hwpx", saved)
                    with open_package(saved) as archive:
                        header = parse_part(archive, HEADER)
                        section = parse_part(archive, "Contents/section0.xml")
                    faces = next(group for group in header.iter(HH + "fontface") if group.get("lang") == "HANGUL")
                    names = {f.get("id"): f.get("face") for f in faces.findall(HH + "font")}
                    chars = {p.get("id"): p.find(HH + "fontRef").get("hangul") for p in header.iter(HH + "charPr")}
                    runs = [(text_with_breaks(run.find(HANGUL + "t")), names[chars[run.get("charPrIDRef")]])
                            for run in section.find(HANGUL + "p").findall(HANGUL + "run")
                            if run.find(HANGUL + "t") is not None]
                    self.assertEqual("".join(text for text, _ in runs), value)
                    self.assertEqual({name for text, name in runs if "다음" in text}, {"NanumMyeongjo"})
                    self.assertTrue(all(name != "NanumMyeongjo" for text, name in runs if "첫" in text))
                    review_revision(doc, draft["id"], "approve", base)
                    reopened = canvas.open(doc, "main", draft["id"], 1)
                    self.assertEqual(reopened["objects"][0]["text"], value)
                    self.assertIn("NanumMyeongjo", reopened["hangul_fonts"])

    def test_line_break_keeps_the_drawn_font_size_and_remains_editable_after_reopen(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory, patch.object(store, "DATABASE", Path(directory)/"line-break.sqlite3"):
            folder = Path(directory)
            self.enterContext(document_repository())
            store.set_desktop_review(True)
            for extension in ("hwp", "hwpx"):
                with self.subTest(extension=extension):
                    path = folder/f"source.{extension}"
                    path.write_bytes(blank_bytes(extension))
                    record = register_document(str(path), f"Line break QA {extension}")["version"]
                    doc, base = record["document_id"], record["id"]
                    canvas = CanvasSession()
                    self.addCleanup(canvas.close)
                    initial, = canvas.open(doc, "main", base, 1)["objects"]
                    target = {"id": initial["id"]}
                    value = "첫 줄\n둘째 줄"
                    rendered, = canvas.page(number=1, text_edit={"target": target, "text": value})["objects"]
                    self.assertEqual(rendered["text"], value)
                    self.assertAlmostEqual(rendered["fonts"][0][2], initial["size"], delta=0.1)
                    proposal = canvas.save("Preserve a line break", 1)
                    review_revision(doc, proposal["id"], "approve", base)
                    reopened, = canvas.open(doc, "main", proposal["id"], 1)["objects"]
                    self.assertEqual(reopened["text"], value)
                    updated, = canvas.page(number=1, text_edit={
                        "target": {"id": reopened["id"]}, "text": value + " 뒤",
                    })["objects"]
                    self.assertEqual(updated["text"], value + " 뒤")
                    self.assertEqual(updated["fonts"][0][2], rendered["fonts"][0][2])

    def test_typing_after_separate_line_breaks_preserves_font_runs_after_save(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory, patch.object(store, "DATABASE", Path(directory)/"font.sqlite3"):
            folder = Path(directory)
            self.enterContext(document_repository())
            store.set_desktop_review(True)
            for extension in ("hwp", "hwpx"):
                with self.subTest(extension=extension):
                    original = "가나 다라 마바"
                    value = "가나\n첫 다라\n둘 마바"
                    path = folder/f"mixed.{extension}"
                    path.write_bytes(blank_bytes(extension))
                    record = register_document(str(path), "Mixed font line breaks")["version"]
                    doc, base = record["document_id"], record["id"]
                    canvas = CanvasSession()
                    self.addCleanup(canvas.close)
                    initial, = canvas.open(doc, "main", base, 1)["objects"]
                    target = {"id": initial["id"]}
                    canvas.page(number=1, text_edit={"target": target, "text": original})
                    canvas.page(number=1, operation="font", target=target, selection=[3, 5], value="NanumMyeongjo")
                    canvas.page(number=1, text_edit={"target": target, "text": value})
                    saved = canvas.save("Keep the original runs across Enter", 1)["id"]
                    review_revision(doc, saved, "approve", base)
                    reopened, = canvas.open(doc, "main", saved, 1)["objects"]
                    self.assertEqual(reopened["text"], value)
                    data = canvas.working.data
                    if extension == "hwp":
                        data = convert_format("hwp", "hwpx", data)
                    names = declared_font_names(data, target["id"], value)
                    self.assertEqual({i for i, name in enumerate(names) if name == "NanumMyeongjo"}, {5, 6, 7, 8})

    def test_hwp_and_hwpx_apply_selected_paragraph_format_after_save_and_reopen(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as folder, patch.object(store, "DATABASE", Path(folder)/"style.sqlite3"):
            folder = Path(folder)
            self.enterContext(document_repository())
            store.set_desktop_review(True)
            rhwp(["gen-table"], folder)
            rhwp(["edit", "delete-table", "output/gen_table.hwp", "--table", "0", "-o", "blank.hwp"], folder)
            rhwp(["edit", "insert-text", "blank.hwp", "--text", "첫 번째 문단", "-o", "first.hwp"], folder)
            rhwp(["edit", "insert-text", "first.hwp", "--para", "1", "--text", "둘째 문단", "-o", "source.hwp"], folder)
            (folder/"source.hwpx").write_bytes(convert_format("hwp", "hwpx", (folder/"source.hwp").read_bytes()))
            for extension in ("hwp", "hwpx"):
                with self.subTest(extension=extension):
                    path = folder/f"source.{extension}"
                    original = path.read_bytes()
                    base_state = record_state(original, extension)
                    entry = register_document(str(path), f"Style QA {extension}")["version"]
                    doc, base = entry["document_id"], entry["id"]
                    canvas = CanvasSession()
                    self.addCleanup(canvas.close)
                    first = canvas.open(doc, "main", base, 1)
                    target = next({"id": i["id"]} for i in first["objects"]
                                  if i["text"]=="둘째 문단" and i["hangul_format"])
                    for op, value in [("bold", None), ("italic", None), ("underline", None), ("size", 14),
                                      ("color", "1852A3"), ("align", "center"), ("spacing", 180)]:
                        selection = [0, len("둘째 문단")] if op == "color" else None
                        canvas.page(number=1, operation=op, target=target, value=value, selection=selection)
                    before_undo = canvas.working.data
                    canvas.page(number=1, operation="undo")
                    self.assertNotEqual(canvas.working.data, before_undo)
                    canvas.page(number=1, operation="redo")
                    self.assertEqual(canvas.working.data, before_undo)
                    proposal = canvas.save("Apply styles to one Hangul paragraph", 1)
                    self.assertEqual(proposal["status"], "pending")
                    with store.database(readonly=True) as db:
                        unchanged = store.find_version(db, doc, base, "content")
                        saved = store.find_version(db, doc, proposal["id"], "content, extension")
                    self.assertEqual(unchanged["content"], original)
                    self.assertEqual(saved["extension"], extension)
                    state = record_state(saved["content"], extension)
                    self.assertEqual(state["첫 번째 문단"], base_state["첫 번째 문단"])
                    updated = state["둘째 문단"]
                    self.assertTrue(updated["bold"] and updated["italic"])
                    self.assertEqual((updated["underline"], updated["height"], updated["color"], updated["align"]),
                                     ("BOTTOM", "1400", "#1852A3", "CENTER"))
                    self.assertEqual(updated["spacing"], {"180"})
                    review_revision(doc, proposal["id"], "approve", base)
                    self.assertIn("둘째 문단", [i["text"] for i in canvas.open(doc, "main", proposal["id"], 1)["objects"]])
                    self.assertEqual(get_preview_info(doc, proposal["id"], base)["page_counts"], [1,1])
                    _, image = render_document_page(doc, proposal["id"])
                    self.assertEqual(image.to_image_content().mimeType, "image/png")

    def test_hwp_and_hwpx_style_only_selected_characters_across_existing_runs(self):
        try:
            rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            rhwp(["gen-table"], folder)
            rhwp(["edit", "delete-table", "output/gen_table.hwp", "--table", "0", "-o", "blank.hwp"], folder)
            rhwp(["edit", "insert-text", "blank.hwp", "--text", "앞문단", "-o", "previous.hwp"], folder)
            text = "한글 가나다 끝말"
            rhwp(["edit", "insert-text", "previous.hwp", "--para", "1", "--text", text,
                  "-o", "plain.hwp"], folder)
            rhwp(["export-hwpx", "plain.hwp", "plain.hwpx"], folder)
            mixed = format_paragraph((folder/"plain.hwpx").read_bytes(), 0, 1, "color", "1852A3",
                                     selection=[0, 5], original=text)
            paths = {"hwp": convert_format("hwpx", "hwp", mixed), "hwpx": mixed}

            with patch.object(store, "DATABASE", folder/"ranges.sqlite3"), document_repository():
                store.set_desktop_review(True)
                for extension, data in paths.items():
                    with self.subTest(extension=extension):
                        self.check_character_range(folder, extension, data, text)

    def check_character_range(self, folder, extension, data, text):
        source = folder/f"mixed.{extension}"
        source.write_bytes(data)
        entry = register_document(str(source), f"Selected text {extension}")["version"]
        doc, base = entry["document_id"], entry["id"]
        canvas = CanvasSession()
        self.addCleanup(canvas.close)
        initial = canvas.open(doc, "main", base, 1)
        target = next({"id": item["id"]} for item in initial["objects"] if item["text"] == text)
        for selection in ([True, 3], [-1, 3], [3, 1], [2, len(text)+1]):
            with self.assertRaises(ValueError):
                canvas.page(number=1, operation="bold", target=target, selection=selection)
        for empty in (None, [2, 2]):
            with self.assertRaisesRegex(ValueError, "글자 색"):
                canvas.page(number=1, operation="color", target=target, value="00796F", selection=empty)
        self.assertEqual(canvas.working.data, data)
        selection = [1, 7]
        canvas.page(number=1, operation="color", target=target, value="00796F", selection=selection)
        result = canvas.page(number=1, operation="bold", target=target, selection=selection)
        self.assertEqual(result["hangul_selection"], selection)
        canvas.page(number=1, operation="size", target=target, selection=selection, value=16)
        expected = character_styles(data, extension)
        for i in range(*selection):
            char, _, _, _ = expected[1][i]
            expected[1][i] = (char, "#00796F", True, "1600")
        self.assertTrue(canvas.page(number=1, operation="undo")["redo"])
        self.assertTrue(canvas.page(number=1, operation="redo")["dirty"])
        proposal = canvas.save("Format selected characters", 1)
        with store.database(readonly=True) as db:
            unchanged = store.find_version(db, doc, base, "content")
            saved = store.find_version(db, doc, proposal["id"], "content, extension")
        self.assertEqual(unchanged["content"], data)
        self.assertEqual(saved["extension"], extension)
        self.assertEqual(character_styles(saved["content"], extension), expected)
        review_revision(doc, proposal["id"], "approve", base)
        self.assertIn(text, [item["text"] for item in canvas.open(doc, "main", proposal["id"], 1)["objects"]])
        _, image = render_document_page(doc, proposal["id"])
        self.assertTrue(image.data.startswith(b"\x89PNG"))


def character_styles(data, extension):
    if extension == "hwp":
        data = convert_format("hwp", "hwpx", data)
    with open_package(data) as archive:
        header = parse_part(archive, HEADER)
        section = parse_part(archive, "Contents/section0.xml")
    styles = {node.get("id"): (node.get("textColor"), node.find(HH+"bold") is not None, node.get("height"))
              for node in header.iter(HH+"charPr")}
    return [[(char, *styles[run.get("charPrIDRef")])
             for run in paragraph.findall(HANGUL+"run") for text in run.findall(HANGUL+"t")
             for char in text.text or ""] for paragraph in section.findall(HANGUL+"p")]
