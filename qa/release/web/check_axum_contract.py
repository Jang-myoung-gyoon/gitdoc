"""Replay the local web contract through both foreground server adapters."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from werkzeug.datastructures import Headers


def check_trace(send, log, prefix, fixture):
    (document, version, _), (pdf, pdf_base, pdf_target, _, _), _ = fixture
    detail = f"/documents/{document}"
    download = f"{detail}/versions/{version}/file"
    preview = f"/documents/{pdf}/versions/{pdf_base}/preview"

    def request(method, path):
        offset = log.stat().st_size
        reply = send(method, path, {}, None)
        return reply, log.read_bytes()[offset:].decode(errors="replace")

    for method, path, route, status in (
        ("GET", "/healthz", "Health", 200),
        ("GET", "/", "Index", 200),
        ("HEAD", detail, "Document", 200),
        ("GET", detail + "/compare?target=bad", "Comparison", 400),
        ("GET", download, "Download", 200),
        ("GET", f"{detail}/versions/{version}/workbook", "Workbook", 200),
        ("GET", preview, "Preview", 200),
        ("GET", preview + "/1.png", "PageImage", 200),
        ("GET", f"/documents/{pdf}/page-alignment?base={pdf_base}&target={pdf_target}", "PageAlignment", 200),
        ("GET", "/static/app.css", "Stylesheet", 200),
    ):
        response, trace = request(method, prefix + path)
        boundary = f"gitdoc-local-web read-boundary {route}"
        legacy = f"gitdoc-local-web legacy-engine {route} {status}"
        assert response.status == status, (method, path, response.status)
        assert boundary in trace and legacy in trace and trace.index(boundary) < trace.index(legacy), trace
        print(f"READ BOUNDARY {route} {method} {status}", flush=True)

    for method, path, status in (
        ("GET", download, 200),
        ("GET", prefix + detail + "/branches/compare?source=revision", 200),
        ("GET", prefix + preview + "/export.pdf", 200),
        ("GET", prefix + f"/documents/{pdf}/versions/{pdf_base}/notes/1", 200),
        ("OPTIONS", prefix + detail, 200),
        ("POST", prefix + "/settings/review", 400),
    ):
        response, trace = request(method, path)
        assert response.status == status, (method, path, response.status)
        assert "gitdoc-local-web read-boundary" not in trace, (method, path, trace)
        assert "gitdoc-local-web legacy-engine" not in trace, (method, path, trace)
        print(f"LEGACY ROUTE {method} {status} {path}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("axum_binary", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--port", type=int, default=48796)
    args = parser.parse_args()

    from check_local_contract import ROOT, foreground_viewer, replay, seed

    sys.path.insert(0, str(ROOT))
    with TemporaryDirectory(prefix="gitdoc-axum-contract-") as directory:
        scratch = Path(directory)
        database = scratch / "contract.sqlite3"
        snapshot = scratch / "seed.sqlite3"
        os.environ.update(DOCVERS_DB=str(database), DOCVERS_PORT=str(args.port))
        for variable in ("DOCVERS_AXUM_BIN", "DOCVERS_AXUM_TRACE", "GITDOC_VERSION_READER",
                         "GITDOC_VERSION_READER_BIN"):
            os.environ.pop(variable, None)

        from browser_viewer import STORE_ID, WORKSPACE_PREFIX, browser_port

        fixture = seed()
        with closing(sqlite3.connect(database)) as source, closing(sqlite3.connect(snapshot)) as dest:
            source.backup(dest)

        port = browser_port()
        for name in ("legacy", "axum"):
            adapter = scratch / name
            adapter.mkdir()
            if name == "axum":
                # The replay changes the review policy. Restore the seed while
                # keeping the database path, and therefore the workspace ID.
                with closing(sqlite3.connect(snapshot)) as source, closing(sqlite3.connect(database)) as dest:
                    source.backup(dest)
                os.environ.update(DOCVERS_AXUM_BIN=str(args.axum_binary), DOCVERS_AXUM_TRACE="1")
            print(f"ADAPTER {name}", flush=True)
            with foreground_viewer(adapter, port, STORE_ID) as (origin, send):
                def send_with_http_headers(method, path, headers, data):
                    reply = send(method, path, headers, data)
                    reply.headers = Headers(reply.headers.items())
                    return reply

                replay(send_with_http_headers, origin, WORKSPACE_PREFIX, fixture)
                if name == "axum":
                    check_trace(send, adapter / "viewer.log", WORKSPACE_PREFIX, fixture)


if __name__ == "__main__":
    main()
