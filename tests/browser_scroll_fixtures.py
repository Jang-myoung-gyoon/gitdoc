"""Serve synthetic PDF, workbook and Hangul preview observations through the reader."""

import json
import sys
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from unittest.mock import patch
from pathlib import Path

from office_oxide import XlsxWriter
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from werkzeug.serving import WSGIRequestHandler, make_server

from app import app
from gitdoc import bootstrap
from gitdoc.domain.layout import LayoutFallback, fallback
from gitdoc.entrypoints import formats
from preview import pdfium_png
from qa.engine_contracts.document_repository import document_repository
from uploads import load_local_file
from workflow import save_proposal
from browser_viewer import WORKSPACE_PREFIX
from test_pdf_visual_changes import make_pdf as make_reflow_pdf


def make_pdf(path, changed):
    pdf = PdfWriter()
    font = pdf._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for index in range(11):
        page = pdf.add_blank_page(480, 700)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        content = DecodedStreamObject()
        marker = "changed" if changed and index == 4 else "fixture"
        content.set_data(f"BT /F1 20 Tf 38 610 Td (Page {index + 1} {marker}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = pdf._add_object(content)
    pdf.write(path)


def make_sheet(path, changed):
    book = XlsxWriter()
    for name in ("Entries", "Summary"):
        sheet = book.add_sheet(name)
        for row in range(1, 101):
            for column in range(1, 19):
                value = "updated" if changed and (row, column) == (26, 4) else f"{row}:{column}"
                book.set_cell(sheet, row - 1, column - 1, value)
    path.write_bytes(book.to_bytes())


def hangul_upload(path, changed, previews):
    text = "수정한 문장" if changed else "합성 페이지의 스크롤을 검증합니다."
    content = text.encode("utf-8")
    digest = sha256(content).hexdigest()
    pdf = path.with_suffix(".pdf")
    make_pdf(pdf, changed)
    previews[digest] = pdf
    return path.name, "hwp", len(content), digest, "", text, content


class QuietRequests(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


def browser_fixture(folder):
    routes = {}
    previews = {}
    hwp = {}
    for suffix, create in (("pdf", make_pdf), ("xlsx", make_sheet), ("hwp", None)):
        long_name = "아주 긴 한글 파일 이름과 버전 변경 내용을 확인하는 테스트 문서 " * 2
        original, modified = (folder / f"{long_name}{name}.{suffix}" for name in ("원본", "수정본"))
        title = ("아주 긴 한글 문서 제목에서 확정 버전과 파일 이름 표시를 확인 " * 2).strip()
        if create is None:
            before, after = (hangul_upload(path, changed, previews)
                             for path, changed in ((original, False), (modified, True)))
            hwp = {"pages": 11, "title": title, "filenames": [original.name, modified.name]}
        else:
            create(original, False)
            create(modified, True)
            before, after = load_local_file(str(original)), load_local_file(str(modified))
        doc, base = bootstrap.register_document(title, before)
        target = save_proposal(doc, "main", base, after, "Fixture difference")
        base_path = f"{WORKSPACE_PREFIX}/documents/{doc}"
        routes[suffix] = [f"{base_path}?version={base}",
                          f"{base_path}/compare?base={base}&target={target}"]
    before, after = (folder / f"reflow-{side}.pdf" for side in ("before", "after"))
    black = "0 0 0"
    make_reflow_pdf(before, [("HEAD", 710, black), ("KEEP", 640, black), ("TAIL", 60, black)])
    make_reflow_pdf(after, [("HEAD", 710, black), ("ADD1", 675, black), ("KEEP", 640, black),
                            ("ADD2", 60, black)], following_pages=[[("TAIL", 710, black)]])
    doc, base = bootstrap.register_document("Text reflow comparison", load_local_file(str(before)))
    target = save_proposal(doc, "main", base, load_local_file(str(after)), "Inserted text")
    routes["reflow"] = f"{WORKSPACE_PREFIX}/documents/{doc}/compare?base={base}&target={target}"
    return previews, routes, hwp


@contextmanager
def reader_fixture(folder):
    with ExitStack() as stack:
        stack.enter_context(document_repository())
        stack.enter_context(patch("preview.CACHE", folder / "previews"))
        previews, routes, hwp = browser_fixture(folder)
        render = formats.preview_path

        def render_fixture(extension, digest, load):
            if extension == "hwp":
                assert sha256(load()).hexdigest() == digest
                return previews[digest]
            return render(extension, digest, load)

        layout = fallback(LayoutFallback.ENGINE_UNAVAILABLE)
        stack.enter_context(patch.object(formats, "preview_path", render_fixture))
        stack.enter_context(patch.object(bootstrap, "saved_hangul_preview_pdf", return_value=(None, layout)))
        stack.enter_context(patch("app.render_saved_hangul_page", return_value=layout))
        stack.enter_context(patch("app.preview_png", lambda path, number, **_: pdfium_png(path, number)))
        yield routes, hwp


def main():
    folder = Path(sys.argv[1])
    with reader_fixture(folder) as (routes, hwp), make_server(
        "127.0.0.1", 0, app, threaded=True, request_handler=QuietRequests,
    ) as server:
        print(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", "routes": routes, "hwp": hwp}),
              flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
