"""Replay the local web routes against a freshly seeded in-memory repository."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from email.message import Message
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[3]
OLD_CSV = b"id,value\r\na,old\r\nb,same\r\n"
NEW_CSV = b"id,value\r\nb,same\r\na,new\r\n"
CSV_FILENAME = "기준표.csv"
CSP = ("default-src 'self'; img-src 'self' blob:; style-src 'self'; form-action 'self'; "
       "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")


def make_pdf(rectangle_x, *, encrypted=False):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    pdf = PdfWriter()
    page = pdf.add_blank_page(200, 200)
    stream = DecodedStreamObject()
    stream.set_data(f"0 g {rectangle_x} 100 40 40 re f".encode("ascii"))
    page[NameObject("/Contents")] = pdf._add_object(stream)
    if encrypted:
        pdf.encrypt("synthetic-fixture")
    buffer = BytesIO()
    pdf.write(buffer)
    return buffer.getvalue()


def seed(repository):
    from gitdoc.application.use_cases.revisions import append, register_initial
    from uploads import prepare_upload

    original = make_pdf(20)
    revised = make_pdf(120)
    with repository.transaction(write=True) as repo:
        csv, csv_base = register_initial(repo, "Contract Table", prepare_upload(CSV_FILENAME, OLD_CSV))
        repo.insert_branch(csv, "revision", csv_base)
        csv_target = append(repo, repo.branch(csv, "revision"),
                            prepare_upload(CSV_FILENAME, NEW_CSV), "Change a and reorder rows")
        pdf, pdf_base = register_initial(repo, "Contract Pages", prepare_upload("contract.pdf", original))
        pdf_target = append(repo, repo.branch(pdf, "main"), prepare_upload("contract.pdf", revised), "Move rectangle")
        locked, locked_version = register_initial(
            repo, "Contract Locked", prepare_upload("locked.pdf", make_pdf(20, encrypted=True))
        )
    return (csv, csv_base, csv_target), (pdf, pdf_base, pdf_target, original, revised), (locked, locked_version)


def serve():
    from app import main
    from qa.engine_contracts.document_repository import document_repository

    with document_repository() as repository:
        seed(repository)
        main()


@dataclass
class Reply:
    status: int
    headers: dict
    body: bytes

    def json(self):
        return json.loads(self.body)


def over_http(port, method, path, headers, data=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request(method, path, body=data, headers=headers)
        with connection.getresponse() as response:
            return Reply(response.status, dict(response.headers), response.read())
    finally:
        connection.close()


@contextmanager
def foreground_viewer(scratch, port, store_id):
    log_path = scratch / "viewer.log"
    environment = dict(os.environ, FLASK_DEBUG="0", FLASK_SKIP_DOTENV="1")
    environment.pop("WERKZEUG_RUN_MAIN", None)
    with log_path.open("wb") as log:
        command = [sys.executable, "-B", "-m", "qa.release.web.check_local_contract", "--serve"]
        process = subprocess.Popen(command, cwd=ROOT,
                                   env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            origin = f"http://127.0.0.1:{port}"
            startup_line = f"Running on {origin}".encode()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process.poll() is None:
                if startup_line not in log_path.read_bytes():
                    time.sleep(0.05)
                    continue
                try:
                    ready = over_http(port, "GET", "/healthz", {})
                except OSError:
                    time.sleep(0.05)
                    continue
                # An unrelated listener must never receive fixture requests.
                if ready.status == 200 and ready.json().get("workspace_id") == store_id:
                    print(f"BOUND pid={process.pid} {origin}", flush=True)
                    yield origin, lambda method, path, headers, data: over_http(port, method, path, headers, data)
                    return
                time.sleep(0.05)
            raise RuntimeError(f"Foreground app could not start on port {port}:\n{log_path.read_text(errors='replace')}")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            print(f"STOPPED pid={process.pid} exit={process.returncode}", flush=True)


def replay(send, origin, prefix, fixture):
    from html import unescape

    from PIL import Image

    (csv, base, target), (pdf, pdf_base, pdf_target, original, revised), (locked, locked_version) = fixture
    d, p = f"/documents/{csv}", f"/documents/{pdf}"
    scoped = prefix + d
    v, u = f"{d}/versions/{base}", f"{d}/versions/{target}"
    a, b = f"{p}/versions/{pdf_base}", f"{p}/versions/{pdf_target}"
    locked_path = f"/documents/{locked}/versions/{locked_version}"
    pair = f"base={base}&target={target}"
    pdf_pair = f"base={pdf_base}&target={pdf_target}"

    def check(name, path, status=200, *, method="GET", mime="text/html", headers=None,
              location=None, workspace_miss=False, contains=(), absent=(), body=None, response_headers=None,
              data=None):
        response = send(method, path, headers or {}, data)
        context = f"{name}: {method} {path}"
        assert response.status == status, (context, response.status, status, response.body[:250] if status < 400 else "")
        assert response.headers.get("Location") == location, (context, response.headers.get("Location"), location)
        assert response.headers.get("Cache-Control") == "no-store", context
        assert response.headers.get("X-Content-Type-Options") == (None if workspace_miss else "nosniff"), context
        assert response.headers.get("Content-Security-Policy") == (None if workspace_miss else CSP), context
        if mime is None:
            assert "Content-Type" not in response.headers, context
        else:
            assert response.headers.get("Content-Type", "").split(";")[0] == mime, (context, response.headers)
        for header, expected in (response_headers or {}).items():
            assert response.headers.get(header) == expected, (context, header, response.headers.get(header), expected)
        for part in contains:
            assert part.encode() in response.body, (context, part)
        for part in absent:
            assert part.encode() not in response.body, (context, part)
        if body is not None:
            assert response.body == body, context
        redirect = f" -> {response.headers['Location']}" if location else ""
        print(f"{name:<25} {method:<7} {status} {mime or '-':<24} {path}{redirect}", flush=True)
        return response

    health = check("health-unprefixed", "/healthz", mime="application/json").json()
    assert health == {
        "workspace_id": prefix.rsplit("/", 1)[-1], "store": prefix.rsplit("/", 1)[-1],
        "workspace_name": "contract", "web_approval": True, "web_workbook_edit": True, "web_review_policy": True,
    }, health
    assert check("health-scoped", prefix + "/healthz", mime="application/json").json() == health
    library = check("workspace-root", prefix, contains=(f'href="{prefix}/static/app.css"', "Contract Table",
                                                        "수정안 검토 꺼짐"))
    check("workspace-search", prefix + "/?q=+Table+&q=Pages&unused=x",
          contains=("Contract Table", f'href="{scoped}"'), absent=("Contract Pages",))
    check("legacy-root", "/", contains=(f'href="{d}"', "Contract Pages"))
    check("foreign-workspace", "/workspace/unknown" + d + "?version=1", 404, mime="text/plain",
          workspace_miss=True, contains=("GitDoc 작업 공간을 찾을 수 없습니다.",))
    check("local-host", "/healthz", headers={"Host": "localhost"}, mime="application/json")
    check("foreign-host", "/healthz", 400, headers={"Host": "example.invalid"}, contains=("허용되지 않는 주소입니다.",))

    static = prefix + "/static/app.css"
    css = check("scoped-static", static, mime="text/css", contains=(".document-reader",))
    assert css.headers.get("Last-Modified"), "Static CSS Last-Modified"
    check("conditional-static", static, 304, mime=None, headers={"If-None-Match": css.headers["ETag"]}, body=b"")
    raw_query = f"branch=revision&version={target}&page=2&x=a%2Bb&x=c"
    check("normalized-path", prefix + d.replace("/documents/", "/documents//") + "?" + raw_query, 308,
          location=f"{origin}{scoped}?{raw_query}")
    check("trailing-slash", scoped + "/?" + raw_query, 404)
    check("head-document", scoped, method="HEAD", body=b"")
    allowed = check("options-document", scoped, method="OPTIONS", body=b"")
    wrong_method = check("post-to-reader", scoped, 405, method="POST")
    for reply in (allowed, wrong_method):
        assert set(reply.headers["Allow"].split(", ")) == {"GET", "HEAD", "OPTIONS"}

    check("legacy-reader", d, contains=(f'data-workbook="{v}/workbook"',))
    check("scoped-reader", scoped + f"?version={target}&branch=revision&sheet=%EB%8D%B0%EC%9D%B4%ED%84%B0&cell=B3",
          contains=(f'data-workbook="{prefix}{u}/workbook"',))
    check("invalid-version", scoped + "?version=bad", 400, contains=("문서 버전 ID를 확인하세요.",))
    check("missing-version", scoped + "?version=999999", 404)
    check("missing-branch", scoped + "?branch=absent", 404)
    check("missing-document", prefix + "/documents/999999", 404)
    check("invalid-document", prefix + "/documents/abc", 404)
    check("compare-branched", scoped + "/branches/compare?source=revision", contains=("main → revision",))
    check("compare-branches-error", scoped + "/branches/compare", 404)

    comparison = scoped + "/compare"
    for name, query in (
        ("compare-row-key", f"{pair}&branch=revision&row_key=id"),
        ("compare-default-base", f"base=bad&target={target}&row_key=id"),
    ):
        comparison_html = unescape(check(name, f"{comparison}?{query}").body.decode())
        assert """<span class="remove">-데이터!B2  'old'</span>""" in comparison_html, name
        assert """<span class="add">+데이터!B2  'new'</span>""" in comparison_html, name
    check("compare-target-error", comparison + "?target=bad", 400, contains=("비교할 버전을 선택하세요.",))
    check("compare-row-key-error", comparison + f"?{pair}&row_key=invalid", 400)
    check("compare-missing-base", comparison + f"?base=999999&target={target}", 404)

    workbook = prefix + u + "/workbook"
    table = check("workbook-raw", workbook, mime="application/json").json()["sheets"][0]
    assert (table["name"], table["row_count"], table["column_count"]) == ("데이터", 3, 2)
    assert {cell: value[0] for cell, value in table["cells"].items()} == {
        "A1": "id", "B1": "value", "A2": "b", "B2": "same", "A3": "a", "B3": "new",
    }, table
    table = check("workbook-aligned", workbook + f"?{pair}&row_key=id", mime="application/json").json()["sheets"][0]
    assert table["source_rows"] == [1, 3, 2] and table["cells"]["B2"][0] == "new", table
    check("workbook-without-pair", workbook + "?row_key=id", 400)
    check("workbook-invalid-key", workbook + f"?{pair}&row_key=invalid", 422, mime="application/json")
    check("workbook-non-table", prefix + a + "/workbook", 404)

    def file(name, path, payload, filename, *, mime="application/octet-stream", disposition="attachment"):
        result = check(name, path, mime=mime, body=payload, response_headers={"Content-Length": str(len(payload))})
        fields = Message()
        fields["Content-Disposition"] = result.headers["Content-Disposition"]
        assert fields.get_content_disposition() == disposition, fields
        # Werkzeug supplies both an ASCII fallback and an RFC 5987 name for Unicode.
        expected = f"filename*=UTF-8''{quote(filename)}" if not filename.isascii() else f"filename={filename}"
        assert expected in fields["Content-Disposition"], fields

    check("cross-document-file", prefix + f"{d}/versions/{pdf_base}/file", 404)
    check("download-old-range", prefix + v + "/file", 206, mime="application/octet-stream",
          headers={"Range": "bytes=0-1"}, body=OLD_CSV[:2],
          response_headers={"Content-Range": f"bytes 0-1/{len(OLD_CSV)}", "Accept-Ranges": "bytes", "Content-Length": "2"})
    check("download-bad-range", prefix + v + "/file", 416, headers={"Range": "bytes=9999-"},
          response_headers={"Content-Range": f"bytes */{len(OLD_CSV)}"})
    file("download-old", prefix + v + "/file", OLD_CSV, CSV_FILENAME)
    file("download-new", u + "/file?preview=1", NEW_CSV, CSV_FILENAME)
    file("download-pdf", prefix + a + "/file?preview=true", original, "contract.pdf")
    file("inline-pdf", prefix + a + "/file?preview=1", original, "contract.pdf",
         mime="application/pdf", disposition="inline")

    preview = prefix + a + "/preview"
    metadata = check("pdf-preview-metadata", preview, mime="application/json").json()
    assert metadata == {"pages": 1, "dimensions": [[200, 200]], "requires_poppler": False,
                        "sheet_widths": [], "pdf": preview + "/export.pdf"}, metadata
    file("pdf-preview-export", metadata["pdf"], original, "contract.pdf", mime="application/pdf", disposition="inline")
    file("pdf-revised-export", prefix + b + "/preview/export.pdf", revised, "contract.pdf",
         mime="application/pdf", disposition="inline")
    for label, path, rectangle, background in (
        ("pdf-png-original", preview, 40, 140),
        ("pdf-png-revision", prefix + b + "/preview", 140, 40),
    ):
        image = check(label, path + "/1.png", mime="image/png")
        with Image.open(BytesIO(image.body), formats=["PNG"]) as page:
            assert page.size == (1650, 1650), page.size
            pixels = page.convert("RGB")
            assert pixels.getpixel((int(rectangle * 8.25), 660)) == (0, 0, 0), label
            assert pixels.getpixel((int(background * 8.25), 660)) == (255, 255, 255), label
    check("pdf-page-missing", preview + "/2.png", 404)
    check("pdf-text-page-missing", preview + "/2/text", 404)
    locked_metadata = check("locked-pdf-metadata", prefix + locked_path + "/preview", 422, mime="application/json")
    assert "암호" in locked_metadata.json()["error"], locked_metadata.json()
    check("locked-pdf-export", prefix + locked_path + "/preview/export.pdf", 422, contains=("암호",))
    check("pdf-notes-empty", prefix + a + "/notes/1", mime="application/json", body=b'{"notes":[]}\n')
    check("pdf-notes-non-pdf", prefix + v + "/notes/1", 404)

    alignment = prefix + p + "/page-alignment"
    assert check("pdf-page-alignment", alignment + "?" + pdf_pair, mime="application/json").json()["pairs"] == [[1, 1]]
    check("pdf-alignment-bad-pair", alignment + "?base=bad", 400)
    changes = prefix + p + "/pdf-page-changes"
    regions = check("pdf-visual-changes", changes + f"?{pdf_pair}&left=1&right=1", mime="application/json").json()["regions"]
    assert len(regions) == 2, regions
    for x in (0.2, 0.7):
        assert any(left < x < right and top < 0.4 < bottom for left, top, right, bottom in regions), regions
    check("pdf-change-page-missing", changes + f"?{pdf_pair}&left=1&right=2", 404)
    check("review-setting-rejected", prefix + "/settings/review", 400, method="POST")
    check("approval-rejected", prefix + u + "/approve", 400, method="POST")
    check("paste-rejected", workbook + "/paste", 400, method="POST", mime="application/json")
    check("legacy-edit-absent", scoped + "/edit", 404, method="POST")
    token = re.search(rb'name="token" value="([0-9a-f]{64})"', library.body)
    assert token is not None, "Missing review setting token in the fixture library"
    form = urlencode({"enabled": "on", "token": token[1].decode("ascii")}).encode("ascii")
    check("review-setting-redirect", prefix + "/settings/review?return=reader&x=a%2Bb", 303, method="POST",
          data=form, headers={"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"},
          location=prefix + "/")
    check("review-setting-enabled", prefix + "/", contains=("수정안 검토 켜짐",))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", type=int, help="Set DOCVERS_PORT for the foreground server (default 8796)")
    mode.add_argument("--wsgi", action="store_true", help="Use Flask's WSGI client when sockets are unavailable")
    mode.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.serve:
        serve()
        return
    import gitdoc_src  # noqa: F401
    with TemporaryDirectory(prefix="gitdoc-local-web-contract-") as directory:
        scratch = Path(directory)
        os.environ["DOCVERS_DB"] = str(scratch / "contract.sqlite3")
        os.environ.pop("DOCVERS_PORT", None)
        if args.port is not None:
            os.environ["DOCVERS_PORT"] = str(args.port)
        from browser_viewer import STORE_ID, WORKSPACE_PREFIX, browser_port
        from qa.engine_contracts.document_repository import document_repository

        port = browser_port()
        with document_repository() as repository:
            fixture = seed(repository)
            if args.wsgi:
                from app import app

                origin = "http://127.0.0.1"
                with app.test_client() as client:
                    def send(method, path, headers, data):
                        with client.open(path, method=method, headers=headers, data=data, base_url=origin) as response:
                            return Reply(response.status_code, dict(response.headers), response.get_data())
                    replay(send, origin, WORKSPACE_PREFIX, fixture)
            else:
                with foreground_viewer(scratch, port, STORE_ID) as (origin, send):
                    replay(send, origin, WORKSPACE_PREFIX, fixture)


if __name__ == "__main__":
    main()
