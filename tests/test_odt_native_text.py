import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree

from editing import open_package, parse_part, rewrite_package
from formats import ODF_MIMETYPES
from odt_edit import (
    CONTENT, MANIFEST, NS, NATIVE_TEXT_EDIT, NATIVE_TEXT_QA_FIXTURE, STYLES, blank_odt, edit_odt, element, q,
)
from qa.vm.odt_cases import BOOKMARK, COLOR, IMAGE, IMAGE_DATA, fixture_data


BRIDGE_WITH_AUDIT = """
from contextlib import nullcontext
import json
import sys
import threading
from desktop.bridge import main

repository = nullcontext()
if sys.argv[1:] == ["--memory-repository"]:
    from qa.engine_contracts.document_repository import document_repository
    repository = document_repository(desktop_only=True)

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
    with repository:
        main()
finally:
    threading.setprofile(None)
    sys.setprofile(None)
    print(json.dumps(calls), file=sys.stderr)
"""


def memory_bridge_command():
    return [sys.executable, "-B", "-c", BRIDGE_WITH_AUDIT, "--memory-repository"]


class OdtNativeTextTests(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(workspace)
        self.source = fixture_data()
        self.digest = hashlib.sha256(self.source).hexdigest()
        self.original = self.folder / "styled-linked-image.odt"
        self.original.write_bytes(self.source)

    def bridge(self, qa_digest=None):
        env = dict(os.environ, DOCVERS_DB=str(self.folder / "odt.sqlite3"), GITDOC_VERSION_READER="python")
        env.pop(NATIVE_TEXT_QA_FIXTURE, None)
        if qa_digest is not None:
            env[NATIVE_TEXT_QA_FIXTURE] = qa_digest
        child = self.enterContext(subprocess.Popen(
            memory_bridge_command(),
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
            self.assertEqual(saved.read(image), IMAGE_DATA)
            image_entry, = (node for node in manifest if node.get(q("manifest:full-path")) == image)
            self.assertEqual(image_entry.get(q("manifest:media-type")), "image/png")
            self.assertEqual(title.find(q("text:bookmark")).get(q("text:name")), BOOKMARK)
            self.assertEqual(end.find(q("text:a")).get(q("xlink:href")), f"#{BOOKMARK}")
            span, = body.findall(q("text:span"))
            self.assertEqual(span.text, number)
            styles = {node.get(q("style:name")): node for node in parse_part(saved, STYLES).iter(q("style:style"))}
            self.assertEqual([styles[node.get(q("text:style-name"))].get(q("style:family"))
                              for node in (title, body, end, span)], ["paragraph", "paragraph", "paragraph", "text"])
            properties = styles[span.get(q("text:style-name"))].find(q("style:text-properties"))
            self.assertEqual(properties.get(q("fo:font-weight")), "bold")
            self.assertEqual(properties.get(q("fo:color")), COLOR)
            span.text = "12"
            self.assertEqual(etree.tostring(content.getroottree()),
                             etree.tostring(parse_part(original, CONTENT).getroottree()))

    def test_odt_edit_save_reopen_and_package_preservation(self):
        request = self.bridge()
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

    def test_unsafe_requests_leave_the_document_unchanged(self):
        request = self.bridge()
        doc, base, blocks = self.baseline(request)
        quantity = {"id": blocks[1]["id"], "text": "수량 18개"}
        for fields in (
            {"changes": [quantity, {"id": blocks[2]["id"], "text": "새 문단 "}]},
            {"changes": [dict(quantity, text="수량 18건")]},
            {"changes": [dict(quantity, text=blocks[1]["text"])]},
            {"changes": [dict(quantity, style={"bold": True})]},
            {"changes": [quantity], "commands": [
                {"operation": "insert_table", "block": blocks[1]["id"], "rows": 2, "columns": 2}]},
            {"find": "12개끝", "replacement": "18"},
            {"find": "12개", "replacement": "18건"},
            {"find": "제목", "replacement": "표제"},
        ):
            with self.subTest(fields=fields):
                reply = request("edit", doc=doc, branch="main", base=base, reason="차단 검증",
                                fields=dict(fields, operation=NATIVE_TEXT_EDIT))
                self.assertIn("서식 구간", reply.get("error", ""))
        detail = self.result(request, "detail", doc=doc)
        self.assertEqual([(row["id"], row["sha256"]) for row in detail["versions"]], [(base, self.digest)])
        target = self.folder / "unchanged.odt"
        self.result(request, "save", doc=doc, version=base, path=str(target), format="odt")
        self.assertEqual(target.read_bytes(), self.source)

    def test_saving_ignores_the_qa_digest_variable(self):
        for digest in (None, "", "0" * 64, self.digest):
            with self.subTest(digest=digest):
                request = self.bridge(digest)
                doc, base, _ = self.baseline(request)
                fields = {"operation": NATIVE_TEXT_EDIT, "find": "12", "replacement": "🙂345"}
                current = self.result(request, "edit", doc=doc, branch="main", base=base, fields=fields,
                                      reason="수량 수정")["id"]
                target = self.folder / f"saved-{doc}.odt"
                self.result(request, "save", doc=doc, version=current, path=str(target), format="odt")
                self.check_package(target.read_bytes(), "🙂345")

    def test_ambiguous_body_is_rejected_without_saving_a_version(self):
        request = self.bridge()
        for variant in ("duplicate-body", "duplicate-text", "mixed-body"):
            with self.subTest(variant=variant), open_package(document("<text:p>수량 12개</text:p>")) as package:
                content = parse_part(package, CONTENT)
                body = content.find(q("office:body"))
                if variant == "duplicate-body":
                    body = element("office:body", content)
                if variant == "mixed-body":
                    element("office:spreadsheet", body)
                else:
                    element("text:p", element("office:text", body)).text = "다른 본문"
                source = rewrite_package(package, {CONTENT: content})
                path = self.folder / f"{variant}.odt"
                path.write_bytes(source)
                doc = self.result(request, "register", file=str(path), title=variant)
                before = self.result(request, "detail", doc=doc)
                base = before["branch"]["head_id"]
                fields = {"operation": NATIVE_TEXT_EDIT, "find": "12", "replacement": "18"}
                reply = request("edit", doc=doc, branch="main", base=base, fields=fields, reason="차단 검증")
                self.assertIn("하나의 텍스트 본문", reply.get("error", ""))
                after = self.result(request, "detail", doc=doc)
                self.assertEqual((after["branch"]["head_id"], after["versions"]), (base, before["versions"]))
                export = self.folder / f"{variant}-unchanged.odt"
                self.result(request, "save", doc=doc, version=base, path=str(export), format="odt")
                self.assertEqual((path.read_bytes(), export.read_bytes()), (source, source))

    def test_a_different_source_digest_still_allows_a_valid_edit(self):
        source = io.BytesIO(self.source)
        with ZipFile(source, "a") as archive:
            archive.comment = b"Different source package"
        self.source = source.getvalue()
        self.digest = hashlib.sha256(self.source).hexdigest()
        self.original.write_bytes(self.source)
        request = self.bridge(self.digest)
        doc, base, _ = self.baseline(request)
        fields = {"operation": NATIVE_TEXT_EDIT, "find": "12", "replacement": "18"}
        current = self.result(request, "edit", doc=doc, branch="main", base=base, fields=fields,
                              reason="수량 수정")["id"]
        self.assertNotEqual(current, base)
        target = self.folder / "different-source-edited.odt"
        self.result(request, "save", doc=doc, version=current, path=str(target), format="odt")
        self.check_package(target.read_bytes(), "18")
        with ZipFile(target) as archive:
            self.assertEqual(archive.comment, b"Different source package")

    def test_ordinary_documents_save_a_version_and_reopen(self):
        link = '<text:a xlink:type="simple" xlink:href="https://example.com/">링크</text:a>'
        general = (
            '<text:h text:outline-level="1">보고서</text:h>'
            '<text:p>앞 글 ' + link + ' 수량 {}개<draw:frame text:anchor-type="as-char" '
            'svg:width="12mm" svg:height="10mm">'
            f'<draw:image xlink:type="simple" xlink:href="{IMAGE}"/></draw:frame></text:p>'
            '<text:list><text:list-item><text:p>항목</text:p></text:list-item></text:list>'
            '<table:table><table:table-column/><table:table-row><table:table-cell office:value-type="string">'
            '<text:p>표 셀</text:p></table:table-cell></table:table-row></table:table>'
        )
        settings = (f'<office:document-settings xmlns:office="{NS["office"]}" office:version="1.3">'
                    '<office:settings/></office:document-settings>').encode()
        members = {IMAGE: ("image/png", IMAGE_DATA), "settings.xml": ("text/xml", settings)}
        request = self.bridge()
        for name, body, extra, diff_line in (
            ("minimal", "<text:p>수량 {}개</text:p>", {}, "수량 {}개"),
            ("general", general, members, "앞 글 링크 수량 {}개"),
        ):
            with self.subTest(name=name):
                source = document(body.format(12), extra)
                path = self.folder / f"{name}.odt"
                path.write_bytes(source)
                doc = self.result(request, "register", file=str(path), title=name)
                base = self.result(request, "detail", doc=doc)["branch"]["head_id"]
                blocks = self.result(request, "edit_contents", doc=doc, version=base)
                target, = (block for block in blocks if "수량 12개" in block["text"])
                after = dict(target, text=target["text"].replace("12", "18"))
                fields = {"operation": NATIVE_TEXT_EDIT, "changes": [{"id": after["id"], "text": after["text"]}]}
                current = self.result(request, "edit", doc=doc, branch="main", base=base, fields=fields,
                                      reason="수량 수정")["id"]
                self.assertNotEqual(current, base)
                self.assertEqual(self.result(request, "edit_contents", doc=doc, version=base), blocks)
                self.assertEqual(self.result(request, "edit_contents", doc=doc, version=current),
                                 [after if block == target else block for block in blocks])
                comparison = self.result(request, "view", doc=doc, ids=[base, current])
                self.assertEqual((comparison["pages"], comparison["diff_faults"]), (0, []))
                changed = [line for line in comparison["diff"].splitlines() if line.startswith(("-", "+"))]
                self.assertEqual(changed, ["-" + diff_line.format(12), "+" + diff_line.format(18)])
                if name == "minimal":
                    for revision, quantity in ((base, 12), (current, 18)):
                        view = self.result(request, "view", doc=doc, ids=[revision])
                        self.assertEqual((view["pages"], view["odt_body"]), (0, [f"수량 {quantity}개"]))
                exports = []
                for version in (base, current):
                    export = self.folder / f"{name}-{version}.odt"
                    self.result(request, "save", doc=doc, version=version, path=str(export), format="odt")
                    exports.append(export.read_bytes())
                self.assertEqual(exports[0], source)
                self.assertEqual(path.read_bytes(), source)
                self.check_only_body_changed(source, exports[1], body.format(18))

    def check_only_body_changed(self, source, saved, body):
        with ZipFile(io.BytesIO(source)) as before, ZipFile(io.BytesIO(saved)) as after:
            self.assertEqual(after.namelist(), before.namelist())
            mime = after.infolist()[0]
            self.assertEqual((mime.filename, mime.compress_type), ("mimetype", ZIP_STORED))
            self.assertEqual(after.read(mime), ODF_MIMETYPES["odt"])
            for name in before.namelist():
                if name != CONTENT:
                    self.assertEqual(after.read(name), before.read(name), name)
            with ZipFile(io.BytesIO(document(body))) as expected:
                self.assertEqual(shape(parse_part(after, CONTENT)), shape(parse_part(expected, CONTENT)))


def document(body, members=None):
    """Build an ordinary ODT around the given office:text children."""
    names = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in NS.items())
    content = (f'<office:document-content {names} office:version="1.3"><office:body><office:text>{body}'
               '</office:text></office:body></office:document-content>').encode()
    with open_package(blank_odt()) as package:
        parts = {CONTENT: content}
        additions = {}
        if members:
            manifest = parse_part(package, MANIFEST)
            for name, (media, data) in members.items():
                element("manifest:file-entry", manifest, manifest_full_path=name, manifest_media_type=media)
                additions[name] = data
            parts[MANIFEST] = manifest
        return rewrite_package(package, parts, additions=additions)


def shape(node):
    return node.tag, dict(node.attrib), node.text or "", node.tail or "", [shape(child) for child in node]


def edit_text(data, **fields):
    return edit_odt(data, dict(fields, operation=NATIVE_TEXT_EDIT), open_package, parse_part, rewrite_package,
                    100 * 1024 * 1024)


class OdtTextStructureTests(unittest.TestCase):
    def test_edits_keep_the_surrounding_structure(self):
        paragraph = "<text:p>{}</text:p>".format
        bold = '<text:span text:style-name="Bold">12</text:span>'
        link = '<text:a xlink:type="simple" xlink:href="#title">링크</text:a>'
        two_spaces = '<text:s text:c="2"/>'
        for name, before, number, text, after in (
            ("insert in heading", '<text:h text:outline-level="1">제목 하나</text:h>', 1, "새 제목 하나",
             '<text:h text:outline-level="1">새 제목 하나</text:h>'),
            ("fill empty paragraph", "<text:p/>", 1, "첫 줄\n둘째 줄", paragraph("첫 줄<text:line-break/>둘째 줄")),
            ("clear paragraph", paragraph("지움"), 1, "", "<text:p/>"),
            ("list item", "<text:list><text:list-item><text:p>항목 하나</text:p></text:list-item></text:list>", 1,
             "항목 둘", "<text:list><text:list-item><text:p>항목 둘</text:p></text:list-item></text:list>"),
            ("append after a style", paragraph(f"수량 {bold}개"), 1, "수량 12개입", paragraph(f"수량 {bold}개입")),
            ("joined spaces", paragraph("가 나 다"), 1, "가  다", paragraph("가 <text:s/>다")),
            ("trailing space", paragraph("가 나"), 1, "가 ", paragraph("가<text:s/>")),
            ("leading space", paragraph("가 나"), 1, " 나", paragraph("<text:s/>나")),
            ("after explicit spaces", paragraph("가" + two_spaces), 1, "가  나", paragraph(f"가{two_spaces}나")),
            ("before explicit spaces", paragraph(two_spaces + "가"), 1, "나  가", paragraph(f"나{two_spaces}가")),
            ("beside a link", paragraph(f"앞 {link} 뒤 글"), 3, " 뒤 새 글", paragraph(f"앞 {link} 뒤 새 글")),
            ("indented source", paragraph("\n  수량 12개\n"), 1, "\n  수량 18개\n", paragraph("\n  수량 18개\n")),
        ):
            with self.subTest(name):
                saved = edit_text(document(before), changes=[{"id": number, "text": text}])
                with open_package(saved) as result, open_package(document(after)) as expected:
                    self.assertEqual(shape(parse_part(result, CONTENT)), shape(parse_part(expected, CONTENT)))

    def test_structures_that_could_lose_content_are_rejected(self):
        plain = "<text:p>수량 12개</text:p>"
        table = ('<table:table><table:table-column/><table:table-row><table:table-cell>' + plain +
                 '</table:table-cell></table:table-row></table:table>')
        note = ('<text:p>본문<text:note text:note-class="footnote"><text:note-citation>1</text:note-citation>'
                '<text:note-body>' + plain + '</text:note-body></text:note></text:p>')
        tracked = '<text:tracked-changes text:track-changes="true"/>' + plain
        for name, body in (
            ("table cell", table), ("footnote", note), ("tracked changes", tracked),
            ("protected section", f'<text:section text:name="S" text:protected="true">{plain}</text:section>'),
            ("several matches", plain + plain),
            ("style boundary", '<text:p>수량 <text:span>1</text:span>2개</text:p>'),
            ("space loss before a style", '<text:p>12<text:span> 개</text:span></text:p>'),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                edit_text(document(body), find="12", replacement="" if name.startswith("space") else "18")
        with self.subTest("explicit break"), self.assertRaises(ValueError):
            edit_text(document("<text:p>가<text:line-break/>나</text:p>"), changes=[{"id": 1, "text": "가나"}])
        with self.subTest("space in indented source"), self.assertRaises(ValueError):
            edit_text(document("<text:p>\n 12개\n</text:p>"), changes=[{"id": 1, "text": "\n 1 2개\n"}])

    def test_unsafe_packages_are_rejected(self):
        source = document("<text:p>수량 12개</text:p>")
        with open_package(source) as package:
            manifest = parse_part(package, MANIFEST)
            etree.SubElement(manifest[-1], q("manifest:encryption-data"))
            encrypted = rewrite_package(package, {MANIFEST: manifest})
            signed = rewrite_package(package, {}, additions={"META-INF/documentsignatures.xml": b"<signatures/>"})
            compressed = io.BytesIO()
            with ZipFile(compressed, "w", ZIP_DEFLATED) as output:
                for entry in package.infolist():
                    output.writestr(entry.filename, package.read(entry))
        for name, data in (("encrypted", encrypted), ("signed", signed), ("mimetype", compressed.getvalue())):
            with self.subTest(name), self.assertRaises(ValueError):
                edit_text(data, find="12", replacement="18")
