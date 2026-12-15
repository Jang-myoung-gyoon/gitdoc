"""Prepare the outstanding browser print cases in a disposable GitDoc VM job.

Run with the guest Python as prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON.
The viewer must use the same DOCVERS_DB (default: artifacts/workspace.sqlite).
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]
CASE = "web.viewer.print"
HWP_PAGE_COUNT = f"{CASE}.hwp-page-count"
PENDING_CONTROLS = f"{CASE}.pending-controls"
HWP_PAGE_SIZE_PT = [595.28, 841.88]


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


def make_hwp_pagination_fixture(path, markers):
    from lxml import etree

    from extract import matches_format
    from preview import rhwp_command, run_converter

    spec, draft, paged = (path.with_name(name) for name in ("spec.json", "draft.hwpx", "paged.hwpx"))
    blocks = []
    for start, cell, end in markers:
        blocks.extend([
            {"type": "paragraph", "text": start},
            {"type": "table", "rows": [["인쇄 검수", cell]]},
            {"type": "paragraph", "text": end},
        ])
    spec.write_text(json.dumps({"version": "1", "blocks": blocks}, ensure_ascii=False), encoding="utf-8")
    command = rhwp_command()
    env = dict(os.environ, RHWP_WEBFONT_OFFLINE="1")
    run_converter([command, "scaffold", str(spec), "-o", str(draft)], path.parent, env)

    ns = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
    with ZipFile(draft) as source, ZipFile(paged, "w") as destination:
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "Contents/section0.xml":
                section = etree.fromstring(data)
                second_page, = section.xpath("./hp:p[hp:run/hp:t = $start]", namespaces=ns, start=markers[1][0])
                second_page.set("pageBreak", "1")
                data = etree.tostring(section, encoding="UTF-8", xml_declaration=True)
            destination.writestr(entry, data)
    run_converter([command, "convert", str(paged), str(path), "--verify", "--verify-pages"], path.parent, env)
    info = json.loads(run_converter([command, "info", str(path), "--json"], path.parent, env))
    if not matches_format("hwp", path.read_bytes()) or info["format"] != "hwp5" or info["pageCount"] != 2:
        raise RuntimeError("Expected a two-page native HWP 5 pagination fixture")


def prepare_hwp_page_count(job):
    from browser_viewer import WORKSPACE_PREFIX
    from store import create_document, database, initialize
    from uploads import load_local_file
    from versioning import INITIAL_VERSION

    path = job_path(job, "inputs/web-viewer-print/qa-table.hwp")
    markers = [[f"인쇄 검수 {page}쪽 시작", f"표 {page}쪽 값 {page * 123}", f"인쇄 검수 {page}쪽 끝"]
               for page in (1, 2)]
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        with TemporaryDirectory(dir=path.parent) as staging:
            staged = Path(staging) / path.name
            make_hwp_pagination_fixture(staged, markers)
            staged.replace(path)

    upload = load_local_file(str(path))
    initialize()
    with database(write=True) as db:
        # Reuse an already registered fixture if the job was interrupted before writing the receipt.
        row = db.execute("""
            SELECT d.id, v.id FROM documents d JOIN versions v ON v.id = d.current_id
            JOIN branches b ON b.id = v.branch_id
            WHERE d.title = ? AND v.filename = ? AND v.sha256 = ? AND v.extension = 'hwp'
              AND v.version_label = ? AND v.status = 'approved' AND b.name = 'main'
        """, (path.name, upload[0], upload[3], INITIAL_VERSION)).fetchone()
        if row is None:
            document = create_document(db, path.name, upload)
            version = db.execute("SELECT current_id FROM documents WHERE id = ?", (document,)).fetchone()[0]
        else:
            document, version = row

    return {
        "file": path.relative_to(job).as_posix(),
        "route": f"{WORKSPACE_PREFIX}/documents/{document}?version={version}",
        "branch": "main",
        "version_label": INITIAL_VERSION,
        "sha256": upload[3],
        "pages": 2,
        "paper": "A4 portrait",
        "page_size_pt": HWP_PAGE_SIZE_PT,
        "included_by_page": markers,
        "previous_safari_result": {"candidate": "3b6f08f9a00c52959411ddbc5cd9f141d5a00a5f",
                                   "pages": 4, "paper": "US Letter portrait", "scale_percent": 100},
        "steps": [
            "Run this case first in guest Safari. Confirm the selected main v1.0.0 renders two pages.",
            "Click the toolbar Print button and capture the system preview at the previous Safari settings.",
            "Check the preview page count and both pages for the expected text and table. Record paper and scale.",
            "Report a pagination failure for this candidate only if the system preview reproduces it.",
        ],
    }


def prepare_print(job):
    from browser_scroll_fixtures import generate_pair, make_hwp, make_pdf, make_print_sheet, seed_pair
    from store import database, initialize

    inputs = job_path(job, "inputs/web-viewer-print")
    inputs.mkdir(parents=True, exist_ok=True)
    specs = (
        ("pdf", "Print QA PDF", lambda *args: make_pdf(*args, for_print=True)),
        ("hwp", "Print QA HWP", make_hwp),
        ("xlsx", "Print QA workbook", make_print_sheet),
        ("pdf", "Print QA unsupported", lambda *args: make_pdf(*args, for_print=True)),
    )
    documents = {}
    with TemporaryDirectory(dir=inputs) as staging:
        # Finish all external conversions before changing the guest's workspace.
        generated = [generate_pair(Path(staging), suffix, make, title) for suffix, title, make in specs]
        initialize()
        for (_, title, _), (a, b, _) in zip(specs, generated, strict=True):
            paths = a, b
            for source in paths:
                source.replace(inputs / source.name)
            base, compare, target = seed_pair(*(inputs / source.name for source in paths), title)
            documents[title] = {"a": base, "compare": compare, "b": target,
                                "files": [str((inputs / source.name).relative_to(job)) for source in paths]}

    unsupported = documents.pop("Print QA unsupported")["a"]
    version = int(unsupported.rsplit("=", 1)[1])
    with database(write=True) as db:
        db.execute("UPDATE versions SET extension = 'unsupported' WHERE id = ?", (version,))

    pdf = documents["Print QA PDF"]
    hwp = documents["Print QA HWP"]
    sheet = documents["Print QA workbook"]
    page, version = pdf["b"].split("?version=")
    failure_request = f"{page}/versions/{version}/preview/6.png?print=1"
    return {
        "pdf-output": {**pdf, "pages": 8, "default_size_pt": [480, 700], "page_6_size_pt": [700, 480],
                       "markers": "PDF {A|B} PAGE {1..8} {START|END}"},
        "hwp-output": {**hwp, "pages": 8, "markers": "HWP {A|B} PAGE {1..8} {START|END}"},
        "xlsx-output": {**sheet, "pages": 2, "range": "A1:H40", "paper": "A4 landscape", "margin_mm": 15,
                        "fit_to_width": 1, "break_after_row": 20,
                        "included_by_page": [["B PRINT START"], ["B PRINT NEXT", "B END"]],
                        "excluded": "B EXCLUDED"},
        "compare-version": {"pdf": pdf["compare"], "hwp": hwp["compare"]},
        "controls-and-cancel": {"route": pdf["b"], "viewport_widths": [1280, 390], "start_page": 4},
        "errors": {"unsupported": unsupported, "render_failure": pdf["b"], "request": failure_request,
                   "http_status": 422, "safari_console_action": "inputs/print-page-six-failure.js",
                   "safari_restore_action": "restoreGitDocPrintPageSix()"},
    }


def pending_controls(evidence):
    controls = evidence["controls-and-cancel"]
    return {
        **evidence,
        "hwp-output": {**evidence["hwp-output"], "page_size_pt": HWP_PAGE_SIZE_PT},
        "controls-and-cancel": {**controls, "viewport_widths": [1280, 390],
                                "minimum_document_viewport_ratio": 0.9, "scroll_owners": 1},
        "errors": {**evidence["errors"], "safari_failure": "image decode",
                   "expected_message": "인쇄할 수 없습니다. 6쪽을 렌더링할 수 없습니다."},
        "steps": [
            "Reuse the recorded HTTP protocol checks. Open the PDF and HWP comparisons and print the 기준본 "
            "and 수정본 separately. Compare printed page order, markers and dimensions with the chosen version.",
            "Print XLSX B and check its saved print area, paper, margins and row break. Check that print output "
            "excludes the toolbar, menu, version badges, comparison marks and scrollbars.",
            "On PDF B, scroll to page 4. At 1280px use toolbar Print. At 390px measure document coverage and "
            "scroll ownership, then open More and activate Print by keyboard. Cancel each system preview "
            "and check the chosen version, scroll position and trigger focus.",
            "On PDF B, run the generated Safari console action. Click Print and check the page-six error, "
            "enabled controls, unchanged reading position and absence of a system preview. Restore the action "
            "and retry from the same view. Check that all eight pages reach the system preview.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    candidate = json.loads(args.request.read_text(encoding="utf-8"))["candidate"]
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")

    db_path = job_path(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    manifest = job_path(job, "evidence/prepared-fixtures.json")
    receipt = {}
    if manifest.exists():
        receipt = json.loads(manifest.read_text(encoding="utf-8"))
        if (receipt["candidate"], receipt["database"], receipt["status"]) != (
            candidate, db_path.relative_to(job).as_posix(), "prepared"
        ) or not db_path.is_file():
            raise ValueError("The QA job already has a mismatched fixture manifest")

    cases = receipt.get("cases", {})
    if HWP_PAGE_COUNT in cases and PENDING_CONTROLS in cases:
        return

    # The browser QA fixture helpers import the store, which reads DOCVERS_DB at import time.
    os.environ["DOCVERS_DB"] = str(db_path)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    pagination = cases.get(HWP_PAGE_COUNT) or prepare_hwp_page_count(job)
    evidence = cases.get(CASE) or prepare_print(job)
    pending = cases.get(PENDING_CONTROLS) or pending_controls(evidence)
    script = job_path(job, pending["errors"]["safari_console_action"])
    request = pending["errors"]["request"]
    script.write_text(Path(__file__).with_name("print-page-six-failure.js").read_text(encoding="utf-8")
                      .replace("PRINT_PAGE_REQUEST", json.dumps(request)), encoding="utf-8")
    # Retain the shared case entry and other recorded evidence when resuming an older preparation.
    receipt.update(candidate=candidate, status="prepared", database=db_path.relative_to(job).as_posix(),
                   cases={HWP_PAGE_COUNT: pagination, PENDING_CONTROLS: pending, CASE: evidence, **cases})
    manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = job_path(job, "evidence/prepared-fixtures.json.tmp")
    temporary.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(manifest)


if __name__ == "__main__":
    main()
