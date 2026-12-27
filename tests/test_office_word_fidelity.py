"""Same-environment Word canvas round trips using generated OOXML packages."""

import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import url2pathname
from xml.etree import ElementTree

from lxml import etree
from PIL import Image, ImageChops
from pypdfium2 import PDFIUM_INFO

import preview
import store
from qa.engine_contracts.document_repository import document_repository
from blank_documents import blank_bytes
from desktop import bridge
from desktop.document_objects import word_table
from desktop.docx_commands import apply_docx_command
from desktop.paged_editor import PagedEditor, docx_navigation_blocks, normalized
from editing import WORD_PART, editable_office_blocks, open_package, parse_part
from gitdoc.adapters.documents import external_tools
from page_text import bounds, embedded_text
from test_office_docm_editing import MAIN_RELS, VBA_RELS, W, fixture as macro_fixture, members, pack, xml


PROTECTED = "Protected heading"
FOLLOWING = "Following anchor"
GLYPH_SUFFIX = "Καλημέρα 한글"
FIGURE_COLOR = (22, 92, 164)
TARGET = "Edit target"
LONG = "Expanded content " * 9 + "ends here"
TYPES = "[Content_Types].xml"
MACRO_SETTINGS = {"MacroSecurityLevel": "3", "DisableMacrosExecution": "true", "DisableActiveContent": "true"}


@dataclass(frozen=True)
class Case:
    name: str
    before: str = TARGET
    after: str = LONG
    protected: tuple[str, ...] = (PROTECTED,)
    movement: str = "down"
    pages: tuple[int, int] = (1, 1)


CASES = (
    Case("paragraph"),
    Case("glyphs", "Edit Καλημέρα 한글", "Edited Καλημέρα 한글", movement="none"),
    Case("page-break", after=TARGET, movement="next-page", pages=(1, 2)),
    Case("table", protected=(PROTECTED, "Cell beside target")),
    Case("style-comment", protected=(PROTECTED, "Styled and annotated")),
    Case("tracked", after="Edit revised", movement="none"),
    Case("header-layout", protected=(PROTECTED, "Protected header"), movement="down"),
)
DOCM = Case("docm", "Before target after", "Before edited after",
            protected=("Header intact",), movement="none")


def paragraph(text, properties="", run_properties=""):
    return f"<w:p>{properties}<w:r>{run_properties}<w:t>{text}</w:t></w:r></w:p>"


def docx_fixture(case, folder):
    parts = members(blank_bytes("docx"))
    title = paragraph(PROTECTED, '<w:pPr><w:keepNext/></w:pPr>')
    target = paragraph(case.before)
    after = paragraph(FOLLOWING)
    section = ('<w:pgSz w:w="12240" w:h="15840"/>'
               '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
               'w:header="540" w:footer="540" w:gutter="0"/>')
    if case.name == "glyphs":
        fonts = '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="Apple SD Gothic Neo"/>'
        target = paragraph(case.before, run_properties=f"<w:rPr>{fonts}<w:sz w:val=\"28\"/></w:rPr>")
        title = paragraph(PROTECTED, run_properties='<w:rPr><w:rFonts w:ascii="Courier New" '
                          'w:hAnsi="Courier New"/><w:b/></w:rPr>')
    elif case.name == "table":
        table = word_table(2, 2)
        for cell, text in zip(table.iter(W + "p"),
                              (case.before, "Cell beside target", FOLLOWING, "Cell beside anchor")):
            etree.SubElement(etree.SubElement(cell, W + "r"), W + "t").text = text
        target, after = etree.tostring(table, encoding="unicode"), ""
    elif case.name == "style-comment":
        title += paragraph("Styled and annotated", '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>')
    elif case.name == "header-layout":
        rels = etree.fromstring(parts[MAIN_RELS])
        types = etree.fromstring(parts[TYPES])
        etree.SubElement(rels, f"{{{etree.QName(rels).namespace}}}Relationship", Id="qaHeader",
                         Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header",
                         Target="header1.xml")
        etree.SubElement(types, f"{{{etree.QName(types).namespace}}}Override",
                         PartName="/word/header1.xml",
                         ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml")
        parts.update({MAIN_RELS: etree.tostring(rels), TYPES: etree.tostring(types),
                      "word/header1.xml": xml("hdr", paragraph("Protected header"))})
        section = ('<w:headerReference xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                   'w:type="default" r:id="qaHeader"/>' + section + '<w:cols w:num="2" w:space="360"/>')
    parts[WORD_PART] = xml("document", f"<w:body>{title}{target}{after}<w:sectPr>{section}</w:sectPr></w:body>")
    data = pack(parts)
    if case.name == "style-comment":
        data = apply_docx_command(data, {"command": "comment", "value": "Synthetic QA note"}, 2, [0, 6], None)
    elif case.name == "header-layout":
        image = folder / "synthetic-layout.png"
        Image.new("RGB", (120, 40), FIGURE_COLOR).save(image)
        data = apply_docx_command(data, {"command": "image", "value": str(image)}, 1, [len(PROTECTED)] * 2, None)
    return data


def converter_options(args):
    profile_url = next(arg.split("=", 1)[1] for arg in args if arg.startswith("-env:UserInstallation="))
    profile = Path(url2pathname(urlsplit(profile_url).path))
    config = ElementTree.parse(profile / "user/registrymodifications.xcu")
    attr = "{http://openoffice.org/2001/registry}"
    section = next(item for item in config.getroot()
                   if item.attrib[attr + "path"] == "/org.openoffice.Office.Common/Security/Scripting")
    return {prop.attrib[attr + "name"]: prop.findtext("value") for prop in section}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def macro_manifest(data):
    with open_package(data) as package:
        types = parse_part(package, TYPES)
        return {
            "hashes": {part: digest(package.read(part)) for part in
                       ("word/vbaProject.bin", "word/vbaProjectSignature.bin")},
            "types": {node.get("PartName"): node.get("ContentType") for node in types
                      if node.get("PartName") in ("/" + WORD_PART, "/word/vbaProject.bin",
                                                  "/word/vbaProjectSignature.bin")},
            "relationships": {
                part: [dict(node.attrib) for node in parse_part(package, part)
                       if "vbaProject" in node.get("Type")]
                for part in (MAIN_RELS, VBA_RELS)
            },
        }


class WordFidelityTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        if output := os.environ.get("GITDOC_WORD_QA_ARTIFACTS"):
            root = Path(output).resolve()
            root.mkdir(parents=True, exist_ok=True)
            self.folder = Path(tempfile.mkdtemp(prefix="word-fidelity-", dir=root))
        else:
            self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="word-fidelity-")))
        self.enterContext(patch.object(store, "DATABASE", self.folder / "synthetic.sqlite3"))
        self.enterContext(patch.object(preview, "CACHE", self.folder / "previews"))
        self.enterContext(document_repository())
        store.set_desktop_review(False)
        self.canvas = bridge.CanvasSession()
        self.addCleanup(self.canvas.close)
        self.events = []
        self.artifacts = None
        self.visual = False
        self.environment = {"platform": platform.platform(), "renderer": "structural test double"}

    def require_renderer(self):
        if os.environ.get("GITDOC_WORD_QA_RENDER") != "1":
            self.skipTest("Enable actual LibreOffice rendering with GITDOC_WORD_QA_RENDER=1")
        try:
            command = preview.executable("soffice", "DOCVERS_SOFFICE", preview.BUNDLED_BIN / "soffice")
        except preview.PreviewError:
            self.skipTest("LibreOffice is required for Word fidelity")
        direct = sys.platform == "darwin" and os.environ.get("GITDOC_DOCX_TEST_DIRECT_RENDER") == "1"
        sandbox = "/usr/bin/sandbox-exec"
        if sys.platform == "darwin" and not direct and Path(sandbox).is_file():
            probe = subprocess.run([sandbox, "-p", "(version 1) (allow default) (deny network*)", "/usr/bin/true"],
                                   capture_output=True, timeout=10)
            if probe.returncode:
                self.skipTest("macOS cannot nest the converter sandbox; see docs/word-fidelity-qa.ko.md")
        version = subprocess.run([command, "--version"], check=True, capture_output=True, text=True, timeout=20)
        self.environment = {"platform": platform.platform(), "renderer": version.stdout.strip(),
                            "font_dirs": [str(path) for path in preview.font_directories()],
                            "pdfium": str(PDFIUM_INFO),
                            "vcl_plugin": os.environ.get("SAL_USE_VCLPLUGIN"),
                            "direct_test_adapter": direct}
        run = external_tools.run_converter

        def launch(args, cwd, env, timeout, macos_socket):
            if direct:
                return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, timeout=timeout).stdout
            return run(args, cwd, env, timeout=timeout, macos_socket=macos_socket)

        def observe(args, cwd, env=None, *, timeout=45, macos_socket=None):
            source = Path(args[-1])
            if source.suffix not in (".docx", ".docm") or "--convert-to" not in args:
                return launch(args, cwd, env, timeout, macos_socket)
            event = {"source": source.suffix, "sha256": digest(source.read_bytes()),
                     "headless": "--headless" in args, "profile": converter_options(args),
                     "vba_runtime": "unobserved"}
            self.events.append(event)
            if source.suffix == ".docm":
                self.assertTrue(event["headless"])
                self.assertEqual(event["profile"], MACRO_SETTINGS)
            output = launch(args, cwd, env, timeout, macos_socket)
            event["pdf_written"] = source.with_suffix(".pdf").is_file()
            return output

        self.enterContext(patch.object(external_tools, "run_converter", observe))
        self.visual = True
        self.addCleanup(self.clear_render_cache)

    def register(self, path):
        document = bridge.register(path, "Synthetic " + path.stem)
        head = bridge.detail(document, "main")["branch"]["head_id"]
        return document, head

    def begin_case(self, case):
        self.artifacts = self.folder / case.name
        self.artifacts.mkdir()
        self.events.clear()

    def snapshot(self, stage, case, count, extension):
        data = self.canvas.active().final_data()
        (self.artifacts / f"{stage}.{extension}").write_bytes(data)
        if not self.visual:
            return data, [], {}
        images, anchors, dimensions, texts = [], {}, [], []
        labels = (*case.protected, FOLLOWING)
        if case.name == "glyphs":
            labels += (GLYPH_SUFFIX,)
        elif case.name == "table":
            labels += ("Cell beside anchor",)
        pdf = preview.preview_path(extension, digest(data), lambda: data)
        for number in range(1, count + 1):
            page = self.canvas.page(number=number)
            self.assertEqual(page["page"], number)
            self.assertEqual(page["count"], count)
            with Image.open(page["image"]) as image:
                images.append(image.convert("RGB"))
                images[-1].save(self.artifacts / f"{stage}-{number}.png")
            width, height = page["width"], page["height"]
            dimensions.append([width, height])
            lines = []
            for line in embedded_text(pdf, number, tight=True, styled=True):
                text = "".join(char for char, *_ in line)
                lines.append(text)
                for anchor in labels:
                    start = text.find(anchor)
                    if start == -1:
                        continue
                    glyphs = line[start:start + len(anchor)]
                    box = [value * scale for value, scale in zip(bounds([item[:2] for item in glyphs]),
                                                                 (width, height, width, height))]
                    fonts = sorted({item[2][0] for item in glyphs})
                    anchors.setdefault(anchor, []).append([number, box, fonts])
            texts.append(lines)
        summary = {"sha256": digest(data), "dimensions_pt": dimensions, "anchors": anchors,
                   "raster_sizes_px": [image.size for image in images], "pdf_text_lines": texts}
        (self.artifacts / f"{stage}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return data, images, summary

    def assert_same_frame(self, before, after):
        self.assertEqual(before[0], after[0])
        self.assertEqual(before[2], after[2])
        for old, new in zip(before[1], after[1]):
            self.assertIsNone(ImageChops.difference(old, new).getbbox())

    def assert_layout(self, case, original, edited):
        _, old_images, old = original
        _, new_images, new = edited
        if case.name != "table":  # Word can interleave the two columns in PDF text order.
            expected = "revised" if case.name == "tracked" else case.after
            text = normalized("".join(line for page in new["pdf_text_lines"] for line in page))
            self.assertIn(normalized(expected), text)
        for name in case.protected:
            self.assertIn(name, old["anchors"])
            self.assertEqual(len(old["anchors"][name]), 1, name)
            self.assertEqual(old["anchors"][name], new["anchors"].get(name), name)
            number, box, _ = old["anchors"][name][0]
            width, height = old["dimensions_pt"][number - 1]
            old_image, new_image = old_images[number - 1], new_images[number - 1]
            self.assertEqual(old_image.size, new_image.size)
            left, top, right, bottom = box
            # Row expansion moves the border below this cell; protect its ink.
            pad = 0 if name == "Cell beside target" else 2
            crop = (int((left - pad) * old_image.width / width), int((top - pad) * old_image.height / height),
                    int((right + pad) * old_image.width / width) + 1,
                    int((bottom + pad) * old_image.height / height) + 1)
            old_crop = old_image.crop(crop)
            self.assertIsNotNone(ImageChops.difference(old_crop, Image.new("RGB", old_crop.size, "white")).getbbox())
            self.assertIsNone(ImageChops.difference(old_crop, new_image.crop(crop)).getbbox(), name)

        if case.name == "header-layout":
            def figure(image):
                red, green, blue = [
                    channel.point(lambda value, target=expected: 255 if value == target else 0)
                    for channel, expected in zip(image.split(), FIGURE_COLOR)
                ]
                return ImageChops.multiply(ImageChops.multiply(red, green), blue).getbbox()

            box = figure(old_images[0])
            self.assertIsNotNone(box, "synthetic blue figure must be rendered")
            self.assertEqual(box, figure(new_images[0]))
            self.assertIsNone(ImageChops.difference(old_images[0].crop(box), new_images[0].crop(box)).getbbox())

        if case.name == "glyphs":
            (old_page, old_box, old_fonts), = old["anchors"][GLYPH_SUFFIX]
            (new_page, new_box, new_fonts), = new["anchors"][GLYPH_SUFFIX]
            self.assertEqual((new_page, new_fonts), (old_page, old_fonts))
            self.assertAlmostEqual(new_box[1], old_box[1], delta=.25)
            self.assertGreater(new_box[0] - old_box[0], 4)
            self.assertLess(new_box[0] - old_box[0], 30)

        if case.name == "table":
            (_, old_box, _), = old["anchors"]["Cell beside anchor"]
            (_, new_box, _), = new["anchors"]["Cell beside anchor"]
            self.assertAlmostEqual(new_box[0], old_box[0], delta=.25)
            self.assertGreaterEqual(new_box[1] - old_box[1], 8)
            self.assertLessEqual(new_box[1] - old_box[1], 100)

        (old_page, old_box, _), = old["anchors"][FOLLOWING]
        (new_page, new_box, _), = new["anchors"][FOLLOWING]
        self.assertAlmostEqual(new_box[0], old_box[0], delta=.25)
        if case.movement == "next-page":
            self.assertEqual((old_page, new_page), (1, 2))
            self.assertAlmostEqual(new_box[1], 72, delta=6)
        else:
            self.assertEqual(new_page, old_page)
            if case.movement == "down":
                self.assertGreaterEqual(new_box[1] - old_box[1], 8)
                self.assertLessEqual(new_box[1] - old_box[1], 100)
            else:
                self.assertAlmostEqual(new_box[1], old_box[1], delta=.25)

    def assert_structure(self, case, original, edited):
        before, after = members(original), members(edited)
        self.assertEqual(before.keys(), after.keys())
        self.assertEqual([name for name in before if before[name] != after[name]], [WORD_PART])
        old, new = (etree.fromstring(parts[WORD_PART]) for parts in (before, after))
        old_body, new_body = (root.find(W + "body") for root in (old, new))
        old_p, = [p for p in old_body.iter(W + "p") if "".join(p.itertext()).strip() == case.before]
        path = old_body.getroottree().getelementpath(old_p)
        new_p = new.find(path)
        self.assertIsNotNone(new_p)
        text = "".join(node.text or "" for node in new_p.iter(W + "t"))
        self.assertEqual(text, case.after)
        if case.name == "page-break":
            br, = new_p.iter(W + "br")
            self.assertEqual(br.attrib, {W + "type": "page"})
            br.getparent().getparent().remove(br.getparent())
        elif case.name == "tracked":
            inserted, = new_p.iter(W + "ins")
            deleted, = new_p.iter(W + "del")
            self.assertEqual("".join(inserted.itertext()), "revised")
            self.assertEqual("".join(deleted.itertext()), "target")
            self.assertNotEqual(inserted.get(W + "id"), deleted.get(W + "id"))
            new_p.getparent().replace(new_p, old_p)
            old = etree.fromstring(before[WORD_PART])
        else:
            node, = new_p.iter(W + "t")
            node.text = case.before
        self.assertEqual(etree.tostring(new, method="c14n"), etree.tostring(old, method="c14n"))

    def round_trip(self, case, original, extension):
        source = self.artifacts / f"input.{extension}"
        source.write_bytes(original)
        document, base = self.register(source)
        completed = False
        try:
            page = self.canvas.open(document, "main", base, 1)
            target, = [item for item in page["objects"] if item["text"] == case.before]
            baseline = self.snapshot("open", case, case.pages[0], extension)

            # The canvas rejects a save without a revision. Same-format export is
            # the existing byte-preserving route for the no-edit round trip.
            with self.assertRaisesRegex(ValueError, "저장할 변경이 없습니다"):
                self.canvas.save("No edit", 1)
            copy = self.artifacts / f"no-edit-export.{extension}"
            bridge.save_file(document, base, copy, extension)
            self.clear_render_cache()
            copy_document, copy_version = self.register(copy)
            self.canvas.open(copy_document, "main", copy_version, 1)
            self.assert_same_frame(baseline, self.snapshot("no-edit-reopened", case, case.pages[0], extension))
            self.canvas.open(document, "main", base, 1)

            if case.name == "page-break":
                self.canvas.page(number=1, operation="docx_command", target=target,
                                 selection=[len(case.before)] * 2,
                                 value={"command": "page_break", "digest": digest(original)})
            else:
                if case.name == "tracked":
                    self.canvas.page(number=1, operation="track_changes", value=True)
                self.canvas.page(number=1, text_edit={"target": target, "text": case.after})
            edited = self.snapshot("edited", case, case.pages[1], extension)
            self.assert_structure(case, original, edited[0])
            if self.visual:
                self.assert_layout(case, baseline, edited)

            undone = self.canvas.page(number=1, operation="undo")
            self.assertFalse(undone["dirty"])
            self.assertTrue(undone["redo"])
            self.assert_same_frame(baseline, self.snapshot("undo", case, case.pages[0], extension))
            redone = self.canvas.page(number=1, operation="redo")
            self.assertTrue(redone["dirty"])
            self.assert_same_frame(edited, self.snapshot("redo", case, case.pages[1], extension))

            saved = self.canvas.save("Synthetic fidelity edit", 1)["id"]
            exported = self.artifacts / f"edited-export.{extension}"
            bridge.save_file(document, saved, exported, extension)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(bridge.content(document, base), original)
            self.assertEqual(exported.read_bytes(), edited[0])

            # Clear PDFs to force independent conversions when reopening the export.
            self.clear_render_cache()
            reopen_doc, reopen_head = self.register(exported)
            self.canvas.open(reopen_doc, "main", reopen_head, 1)
            self.assert_same_frame(edited, self.snapshot("edited-reopened", case, case.pages[1], extension))
            completed = True
            return exported.read_bytes()
        finally:
            self.canvas.close()
            evidence = {"environment": self.environment, "conversions": self.events,
                        "round_trip_passed": completed}
            (self.artifacts / "renderer.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")

    def clear_render_cache(self):
        if self.visual:
            for pdf in preview.CACHE.glob("*.pdf"):
                pdf.unlink()
            for cache in (preview.cached_png, preview.page_dimensions, preview.requires_poppler,
                          preview.unembedded_fonts):
                cache.cache_clear()

    def test_structure_and_persistence(self):
        def render(editor, data, number, **_):
            extension = editor.source_extension
            objects = (docx_navigation_blocks(data) if extension == "docx"
                       else editable_office_blocks(extension, data))
            editor.current_key = digest(data)
            editor.page_count = 1
            editor.current_page = 1
            editor.page_objects = objects
            editor.locations = [objects]
            return {"page": number, "objects": objects, "edit_digest": editor.current_key}

        self.enterContext(patch.object(PagedEditor, "render", render))
        for case in (*CASES, DOCM):
            with self.subTest(case=case.name):
                self.begin_case(case)
                if case == DOCM:
                    original = macro_fixture(extra_paragraphs=paragraph(FOLLOWING))
                    saved = self.round_trip(case, original, "docm")
                    self.assert_macro_parts(original, saved)
                else:
                    self.round_trip(case, docx_fixture(case, self.artifacts), "docx")

    def test_docx_fidelity_cases(self):
        self.require_renderer()
        for case in CASES:
            with self.subTest(case=case.name):
                self.begin_case(case)
                self.round_trip(case, docx_fixture(case, self.artifacts), "docx")

    def test_docm_converter_disables_active_content(self):
        self.begin_case(DOCM)
        source = self.artifacts / "profile-probe.docm"
        source.write_bytes(blank_bytes("docm"))
        # Read the actual profile at the launch boundary while it still exists.
        observed = []

        def inspect(args, *_, **__):
            observed.append(converter_options(args))
            return b""

        with patch.object(preview, "executable", return_value="synthetic-soffice"), patch.object(
                external_tools, "run_converter", side_effect=inspect
        ) as launch:
            preview.convert_once(source, source.with_suffix(".pdf"), "docm")
            args = launch.call_args.args[0]
            self.assertIn("--headless", args)
            self.assertEqual(Path(args[-1]), source)
            self.assertEqual(observed, [MACRO_SETTINGS])

    def test_docm_round_trip_and_converter_policy(self):
        self.require_renderer()
        self.begin_case(DOCM)
        # The preservation fixture contains opaque payloads which cannot be
        # relied on as a valid VBA project for external renderers.
        parts = members(macro_fixture(extra_paragraphs=paragraph(FOLLOWING)))
        for name in ("word/vbaProject.bin", "word/vbaProjectSignature.bin", VBA_RELS):
            del parts[name]
        for name, attribute in ((TYPES, "PartName"), (MAIN_RELS, "Target")):
            root = etree.fromstring(parts[name])
            for node in list(root):
                if "vbaProject" in node.get(attribute, ""):
                    root.remove(node)
            parts[name] = etree.tostring(root)
        original = pack(parts)
        saved = self.round_trip(DOCM, original, "docm")
        self.assertEqual([event["sha256"] for event in self.events],
                         [digest(original), digest(original), digest(saved), digest(saved)])
        self.assertTrue(all(event["pdf_written"] for event in self.events))

    def assert_macro_parts(self, original, saved):
        old, new = macro_manifest(original), macro_manifest(saved)
        self.assertEqual(len(old["types"]), 3)
        self.assertEqual([len(rels) for rels in old["relationships"].values()], [1, 1])
        self.assertEqual(old, new)
        (self.artifacts / "macro-parts.json").write_text(json.dumps({"before": old, "after": new}, indent=2),
                                                        encoding="utf-8")
