import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_STORED, ZipFile

from lxml import etree

from editing import open_package, parse_part, rewrite_package
from formats import ODF_MIMETYPES
from odt_edit import CONTENT, MANIFEST, NS, NATIVE_TEXT_EDIT, NATIVE_TEXT_QA_FIXTURE, STYLES, blank_odt, element, q
from tests.test_office_odt import png


IMAGE = "Pictures/synthetic.png"
BOOKMARK = "title"
BRIDGE_WITH_AUDIT = """
import json
import sys
import threading
from desktop.bridge import main

calls = []

def audit(event, _args):
    if event in ("subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "socket.connect"):
        calls.append(event)
        raise RuntimeError("Unexpected external process or service")

def profile(frame, event, _arg):
    # Pillow also has a convert method. Only count GitDoc's converter entry points.
    module = frame.f_globals.get("__name__", "")
    if event == "call" and module.startswith("gitdoc.adapters.documents.") and frame.f_code.co_name in {
        "convert", "convert_once", "convert_format", "convert_for_edit",
        "run_converter", "run_office_converter",
    }:
        calls.append(f"{module}.{frame.f_code.co_name}")

sys.addaudithook(audit)
sys.setprofile(profile)
threading.setprofile(profile)
try:
    main()
finally:
    threading.setprofile(None)
    sys.setprofile(None)
    print(json.dumps(calls), file=sys.stderr)
"""


def styled_linked_image():
    with open_package(blank_odt()) as package:
        content, styles, manifest = (parse_part(package, part) for part in (CONTENT, STYLES, MANIFEST))
        named = styles.find(q("office:styles"))
        for name, size in (("TitleStyle", "18pt"), ("QuantityStyle", "12pt"), ("EndStyle", "10pt")):
            style = element("style:style", named, style_name=name, style_family="paragraph")
            element("style:text-properties", style, fo_font_size=size)
        style = element("style:style", named, style_name="NumberStyle", style_family="text")
        element("style:text-properties", style, fo_font_weight="bold")
        body = content.find("office:body/office:text", NS)
        body.remove(body[0])
        title = element("text:h", body, text_style_name="TitleStyle", text_outline_level="1")
        element("text:bookmark", title, text_name=BOOKMARK).tail = "합성 문서 제목"
        body_text = element("text:p", body, text_style_name="QuantityStyle")
        body_text.text = "수량 "
        number = element("text:span", body_text, text_style_name="NumberStyle")
        number.text, number.tail = "12", "개"
        end = element("text:p", body, text_style_name="EndStyle")
        end.text = "끝 문단 "
        element("text:a", end, xlink_href="#" + BOOKMARK, xlink_type="simple").text = "제목으로 이동"
        frame = element("draw:frame", end, text_anchor_type="as-char", svg_width="12mm", svg_height="10mm")
        element("draw:image", frame, xlink_href=IMAGE, xlink_type="simple")
        element("manifest:file-entry", manifest, manifest_full_path=IMAGE, manifest_media_type="image/png")
        content.addprevious(etree.Comment("Keep this package comment"))
        parts = {CONTENT: etree.tostring(content.getroottree()), STYLES: styles, MANIFEST: manifest}
        return rewrite_package(package, parts, additions={IMAGE: base64.b64decode(png())})


class OdtNativeTextTests(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(workspace)
        self.source = styled_linked_image()
        self.digest = hashlib.sha256(self.source).hexdigest()
        self.original = self.folder / "styled-linked-image.odt"
        self.original.write_bytes(self.source)

    def bridge(self, authorized_digest=""):
        env = dict(os.environ, DOCVERS_DB=str(self.folder / "odt.sqlite3"), GITDOC_VERSION_READER="python")
        env[NATIVE_TEXT_QA_FIXTURE] = authorized_digest
        child = self.enterContext(subprocess.Popen(
            [sys.executable, "-B", "-c", BRIDGE_WITH_AUDIT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        ))

        def request(op, **params):
            child.stdin.write(json.dumps({"op": op, "params": params}) + "\n")
            child.stdin.flush()
            line = child.stdout.readline()
            self.assertTrue(line, "Desktop bridge closed before replying")
            return json.loads(line)

        def close():
            child.stdin.close()
            self.assertEqual(child.wait(timeout=10), 0)
            self.assertEqual(json.loads(child.stderr.read()), [])

        self.addCleanup(close)
        return request

    def result(self, request, op, **params):
        reply = request(op, **params)
        self.assertIn("result", reply)
        return reply["result"]

    def baseline(self, request):
        doc = self.result(request, "register", file=str(self.original), title="Synthetic Writer")
        detail = self.result(request, "detail", doc=doc)
        base = detail["branch"]["head_id"]
        self.assertEqual(detail["versions"][0]["sha256"], self.digest)
        blocks = self.result(request, "edit_contents", doc=doc, version=base)
        self.assertEqual([block["text"] for block in blocks],
                         ["합성 문서 제목", "수량 12개", "끝 문단 ", "제목으로 이동"])
        self.check_package(self.source, "12")
        return doc, base, blocks

    def check_package(self, payload, number):
        with ZipFile(io.BytesIO(self.source)) as original, ZipFile(io.BytesIO(payload)) as saved:
            mime = saved.infolist()[0]
            self.assertEqual((mime.filename, mime.compress_type, mime.extra), ("mimetype", ZIP_STORED, b""))
            self.assertEqual(saved.read(mime), ODF_MIMETYPES["odt"])
            self.assertEqual(saved.namelist(), original.namelist())
            for name in saved.namelist():
                if name != CONTENT:
                    self.assertEqual(saved.read(name), original.read(name), name)
            content = parse_part(saved, CONTENT)
            title, body, end = content.find("office:body/office:text", NS)
            manifest = parse_part(saved, MANIFEST)
            image = end.find("draw:frame/draw:image", NS).get(q("xlink:href"))
            self.assertEqual(image, IMAGE)
            self.assertEqual(saved.read(image), base64.b64decode(png()))
            self.assertIn(image, [node.get(q("manifest:full-path")) for node in manifest])
            self.assertEqual(end.find(q("text:a")).get(q("xlink:href")),
                             "#" + title.find(q("text:bookmark")).get(q("text:name")))
            span, = body.findall(q("text:span"))
            self.assertEqual(span.text, number)
            styles = {node.get(q("style:name")): node for node in parse_part(saved, STYLES).iter(q("style:style"))}
            self.assertEqual([styles[node.get(q("text:style-name"))].get(q("style:family"))
                              for node in (title, body, end, span)], ["paragraph", "paragraph", "paragraph", "text"])
            self.assertEqual(styles[span.get(q("text:style-name"))].find(q("style:text-properties"))
                             .get(q("fo:font-weight")), "bold")
            span.text = "12"
            self.assertEqual(etree.tostring(content.getroottree()),
                             etree.tostring(parse_part(original, CONTENT).getroottree()))

    def test_odt_edit_save_reopen_and_package_preservation(self):
        request = self.bridge(self.digest)
        doc, base, blocks = self.baseline(request)
        fields = {"operation": NATIVE_TEXT_EDIT, "changes": [{"id": blocks[1]["id"], "text": "수량 18개"}]}
        version = self.result(request, "edit", doc=doc, branch="main", base=base, fields=fields, reason="수량 수정")
        self.assertEqual(version["status"], "approved")
        current = version["id"]
        self.assertNotEqual(base, current)
        detail = self.result(request, "detail", doc=doc)
        saved = next(row for row in detail["versions"] if row["id"] == current)
        self.assertEqual((saved["base_id"], saved["extension"], saved["filename"]), (base, "odt", self.original.name))
        reopened = self.result(request, "edit_contents", doc=doc, version=current)
        self.assertEqual(reopened, [blocks[0], dict(blocks[1], text="수량 18개"), *blocks[2:]])
        self.assertEqual(self.result(request, "edit_contents", doc=doc, version=base), blocks)
        for revision, filename in ((base, "previous.odt"), (current, "new.odt")):
            target = self.folder / filename
            self.assertEqual(self.result(request, "save", doc=doc, version=revision, path=str(target), format="odt"),
                             "odt")
            if revision == base:
                self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), self.digest)
            else:
                self.check_package(target.read_bytes(), "18")

    def test_odt_native_save_gate(self):
        for digest in ("", "0" * 64, self.digest):
            with self.subTest(digest=digest):
                request = self.bridge(digest)
                doc, base, blocks = self.baseline(request)
                edits = (
                    [{"id": blocks[1]["id"], "text": "수량 18개"}, {"id": blocks[2]["id"], "text": "새 문단 "}],
                    [{"id": blocks[1]["id"], "text": "수량 18건"}],
                ) if digest == self.digest else ([{"id": blocks[1]["id"], "text": "수량 18개"}],)
                negative = [{"changes": changes} for changes in edits]
                if digest == self.digest:
                    negative += [{"find": "12개끝", "replacement": "18"}, {"find": "12개", "replacement": "18건"}]
                for fields in negative:
                    reply = request("edit", doc=doc, branch="main", base=base, reason="차단 검증",
                                    fields=dict(fields, operation=NATIVE_TEXT_EDIT))
                    self.assertIn("error", reply)
                    self.assertIn("서식 구간" if digest == self.digest else "검증된", reply["error"])
                detail = self.result(request, "detail", doc=doc)
                self.assertEqual([(row["id"], row["sha256"]) for row in detail["versions"]], [(base, self.digest)])
                target = self.folder / f"unchanged-{doc}.odt"
                self.result(request, "save", doc=doc, version=base, path=str(target), format="odt")
                self.assertEqual(target.read_bytes(), self.source)
