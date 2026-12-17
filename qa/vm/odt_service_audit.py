"""Record the installed GitDoc loopback service in one disposable ODT QA lease."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from threading import Thread

from odt_cases import AUDIT_CASE, CONVERTER_AUDIT, SERVICE_CONTROL
from prepare import ROOT, job_path, write_receipt

MAX_RECORDS = 32
MAX_PDF = 2 * 1024 * 1024  # The one-page synthetic control should fit well below this bound.


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ServiceRecorder:
    def __init__(self, app, export_paths, trace):
        self.app = app
        self.export_paths = export_paths
        self.trace = trace
        self.records = []
        self.requests = 0
        self.health_requests = 0

    def __call__(self, environ, start_response):
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        health = method == "GET" and path == "/healthz"
        self.health_requests += int(health)
        self.requests += int(not health)
        version = self.export_paths.get(path)
        kind = "health" if health else "odt-pdf-export" if version is not None else "other"
        record = {"utc": utc_now(), "kind": kind, "method": method if method == "GET" else "other"}
        if len(self.records) < MAX_RECORDS:
            self.records.append(record)

        def record_status(status, headers, exc_info=None):
            record["http_status"] = int(status.split()[0])
            return start_response(status, headers, exc_info)

        if kind == "odt-pdf-export":
            with self.trace.request("odt_service_audit_request"):
                record["version_id"] = version
                record["trace_request"] = self.trace.current_request()
                return self.app(environ, record_status)
        return self.app(environ, record_status)


def get(port, path, limit):
    connection = HTTPConnection("127.0.0.1", port, timeout=55)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("The ODT QA HTTP response exceeded the evidence limit")
        return response.status, response.headers.get_content_type(), data
    finally:
        connection.close()


def check_health(port, workspace_id):
    status, _, body = get(port, "/healthz", 4096)
    if status != 200 or json.loads(body).get("workspace_id") != workspace_id:
        raise ValueError("The ODT QA recorder did not reach the prepared workspace")


def positive_receipt(job, case, port, export_path, recorder):
    from pypdf import PdfReader

    status, content_type, body = get(port, export_path, MAX_PDF)
    exports = [entry for entry in recorder.records if entry.get("version_id") == case["saved_version_id"]]
    result = {"request": case["http_request"], "http_status": status}
    if status != 200 or content_type != "application/pdf" or not body.startswith(b"%PDF-"):
        return {**result, "status": "unverified", "reason": "Expected the saved version's PDF"}
    pages = len(PdfReader(BytesIO(body)).pages)
    request_id = exports[0].get("trace_request") if len(exports) == 1 else None
    conversions = [event for event in recorder.trace.events() if request_id and event["request"] == request_id
                   and event["name"] == "convert"]
    observed = (recorder.requests == 1 and request_id and exports[0].get("http_status") == status
                and pages == case["expected"]["pages"] and any(
                    event.get("ok") is True and event.get("converter") == "soffice" and event.get("extension") == "odt"
                    for event in conversions
                ))
    with job_path(job, case["output"]).open("xb") as stream:
        stream.write(body)
    return {**result, "status": "observed" if observed else "unverified", "pages": pages,
            "pdf": case["output"], "bytes": len(body), "sha256": sha256(body).hexdigest(), "conversions": conversions}


def run(job):
    prepared = json.loads(job_path(job, "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))
    (case_id, scenarios), = prepared["cases"].items()
    (name, case), = scenarios.items()
    if prepared["status"] != "prepared" or (case_id, name) not in (
        (AUDIT_CASE, CONVERTER_AUDIT), (f"{AUDIT_CASE}/{SERVICE_CONTROL}", SERVICE_CONTROL),
    ):
        raise ValueError("The recorder requires a prepared, dedicated ODT service case")
    report = job_path(job, case["service_recipe"]["receipt"])
    if report.exists():
        raise ValueError("The ODT QA service receipt already exists")
    database = job_path(job, prepared["database"]).resolve(strict=True)
    os.environ["DOCVERS_DB"] = str(database)
    os.environ["GITDOC_RENDER_TRACE"] = str(job_path(job, prepared["render_trace"]))
    sys.path.insert(0, str(ROOT))

    from app import app
    from browser_viewer import HOST, WORKSPACE_PREFIX, browser_port
    from gitdoc.bootstrap import read_original
    import render_trace
    from werkzeug.serving import WSGIRequestHandler, make_server

    class PrivateRequestHandler(WSGIRequestHandler):
        timeout = 60

        def log(self, type, message, *args):
            # The bounded receipt keeps categories and status codes, without raw URLs or headers.
            pass

    doc, base, saved = case["document_id"], case["base_version_id"], case["saved_version_id"]
    fixture, = case["fixtures"]
    digests = {base: fixture["sha256"], saved: case["saved_version_sha256"]}
    for version, digest in digests.items():
        data = read_original(doc, version)
        if data is None or sha256(data).hexdigest() != digest:
            raise ValueError(f"Prepared ODT version {version} no longer matches its SHA-256")
    # Own the product's actual viewer port, so GitDoc reuses this recorded workspace service.
    port = browser_port()
    export_paths = {f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{version}/preview/export.pdf": version
                    for version in digests}
    recorder = ServiceRecorder(app, export_paths, render_trace)
    positive = None
    with make_server(HOST, port, recorder, request_handler=PrivateRequestHandler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            started = utc_now()
            workspace_id = prepared["workspace"]["workspace_id"]
            check_health(port, workspace_id)
            print(json.dumps({"status": "ready", "case_id": case_id, "port": port}), flush=True)
            if name == SERVICE_CONTROL:
                export_path = WORKSPACE_PREFIX + case["http_request"]["path"]
                positive = positive_receipt(job, case, port, export_path, recorder)
            else:
                input("After the prepared ODT open/reopen actions and app shutdown, press Enter.\n")
            check_health(port, workspace_id)
        finally:
            server.shutdown()
            thread.join()
    truncated = recorder.requests + recorder.health_requests > len(recorder.records)
    evidence = {
        "candidate": prepared["candidate"], "job": job.name, "case_id": case_id,
        "recorder_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "status": "incomplete" if truncated else "complete", "truncated": truncated,
        "utc_bounds": [started, utc_now()], "host": HOST, "port": port, "workspace_id": workspace_id,
        "document_id": doc, "original": {"version_id": base, "sha256": digests[base]},
        "saved": {"version_id": saved, "sha256": digests[saved]},
        "service_requests": recorder.requests, "health_requests": recorder.health_requests,
        "access": recorder.records, "positive_control": positive,
    }
    if name == CONVERTER_AUDIT:
        evidence["required_positive_control_case"] = case["service_positive_control_required"]
    write_receipt(report, evidence)
    print(json.dumps(evidence), flush=True)
    return int(truncated or (positive is not None and positive["status"] != "observed"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    args = parser.parse_args()
    raise SystemExit(run(args.job_dir.resolve(strict=True)))
