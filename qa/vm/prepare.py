"""Prepare synthetic PPT, DOCX, DOC and browser print inputs for a disposable VM job.

Usage: python -B qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON
The guest app must use the same job-local DOCVERS_DB as this hook. A request
without a case list selects the PPT, DOCX and browser print fixture groups.
DOC body comparison cases are selected by case ID or group.
The PPT comparison and fallback output guard are selected by case ID.
PPT fallback roundtrip and ambiguous mapping need the guest's LibreOffice or DOCVERS_SOFFICE.
DOCX cases need the staged candidate gitdoc-pdf helper.
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True

from doc_compare_cases import CASES as DOC_CASES, prepare_cases as prepare_doc_cases
from docx_reflow import BROWSER, NATIVE, prepare_cases as prepare_docx_cases

DOCX_CASES = {
    NATIVE: NATIVE,
    BROWSER: BROWSER,
    "docx.compare.insert-reflow.native-gui": NATIVE,
    "docx.compare.insert-reflow.browser-gui": BROWSER,
}
# ppt_cases imports the product store, so its case IDs are needed before that import.
PPT_CASES = (
    "editor.slides.binary-ppt-text",
    "editor.slides.binary-ppt-fallback-roundtrip",
    "editor.slides.binary-ppt-fallback-ambiguous",
)
PPT_COMPARE = "compare.legacy-slides"
PPT_OUTPUT_GUARD = "editor.slides.binary-ppt-fallback-output-guard"
PPT_VM_CASES = (*PPT_CASES, PPT_COMPARE, PPT_OUTPUT_GUARD)
DOC_GROUPS = {"compare.doc-body", "compare.doc-body.native", "compare.doc-body.macos.native-display"}
PRINT_CASE = "web.viewer.print"
HWP_PAGE_COUNT = f"{PRINT_CASE}.hwp-page-count"
PENDING_CONTROLS = f"{PRINT_CASE}.pending-controls"
PRINT_RECEIPT_CASES = {PRINT_CASE, HWP_PAGE_COUNT, PENDING_CONTROLS}
HWP_PAGE_SIZE_PT = [595.28, 841.88]


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


def scratch_database(job, path):
    database = job_path(job, path)
    for suffix in ("-wal", "-shm", "-journal"):
        job_path(job, str(database) + suffix)
    return database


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
            "Use 더보기 → 원본 용지 크기로 PDF 저장 without opening print preview. Check the two original A4 portrait pages.",
            "Click the toolbar Print button and capture the system preview at the previous Safari settings.",
            "Save from the system preview. Check that the paper matches the dialog setting. Record its size, "
            "orientation and scale and check both pages for unclipped Korean text and table values.",
            "Check font embedding and extract the Korean text and table values from both saved files. Inspect "
            "both pages in Preview and PDFium, including the glyphs and table line breaks.",
        ],
    }


def prepare_print(job):
    from browser_scroll_fixtures import PRINT_FRAME_INSET_PT, generate_pair, make_hwp, make_pdf, make_print_sheet, seed_pair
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
                       "frame_inset_pt": PRINT_FRAME_INSET_PT, "markers": "PDF {A|B} PAGE {1..8} {START|END}"},
        "hwp-output": {**hwp, "pages": 8, "markers": "HWP {A|B} PAGE {1..8} {START|END}"},
        "xlsx-output": {**sheet, "pages": 2, "range": "A1:H40", "paper": "A4 landscape", "margin_mm": 15,
                        "fit_to_width": 1, "break_after_row": 20,
                        "included_by_page": [["B PRINT START"], ["B PRINT NEXT", "B END"]],
                        "excluded": "B EXCLUDED"},
        "compare-version": {"pdf": pdf["compare"], "hwp": hwp["compare"]},
        "controls-and-cancel": {"route": pdf["b"], "viewport_widths": [1280, 375, 390], "start_page": 4},
        "errors": {"unsupported": unsupported, "render_failure": pdf["b"], "request": failure_request,
                   "http_status": 422, "safari_console_action": "inputs/print-page-six-failure.js",
                   "safari_restore_action": "restoreGitDocPrintPageSix()"},
    }


def pending_controls(evidence):
    controls = evidence["controls-and-cancel"]
    return {
        **evidence,
        "hwp-output": {**evidence["hwp-output"], "page_size_pt": HWP_PAGE_SIZE_PT},
        "controls-and-cancel": {**controls, "viewport_widths": [1280, 375, 390],
                                "minimum_document_viewport_ratio": 0.9, "scroll_owners": 1},
        "errors": {**evidence["errors"], "safari_failure": "image decode",
                   "expected_message": "인쇄할 수 없습니다. 6쪽을 렌더링할 수 없습니다."},
        "steps": [
            "Before printing, use 더보기 → 원본 용지 크기로 PDF 저장 in the single viewer and the matching "
            "원본 용지 크기로 PDF 저장 button for each version in the comparison's 인쇄 dialog. Confirm each "
            "download contains only the chosen version and that the save action never opens print preview. "
            "Measure the mixed PDF page boxes, HWP A4 portrait and XLSX A4 landscape with 15 mm margins. "
            "Check page order, bookmarks, font embedding and Korean text extraction, render the saved PDFs "
            "in Preview and PDFium, and check that viewer UI is absent.",
            "Open the PDF and HWP comparisons in Safari and print the 기준본 and 수정본 separately at system defaults. "
            "Check that each system output has eight pages on the paper and orientation shown in the dialog. "
            "Record the scale, verify the version markers on every page, and check margins and all four sides of "
            "the PDF fixture's frame for clipping, including mixed-orientation page 6. Safari may rotate content "
            "on the chosen paper. Measure the original page sizes and mixed orientation in the separate PDF download.",
            "Print XLSX B at system defaults and again with A4 landscape selected in the system dialog. Verify two "
            "unclipped pages on the chosen paper, the listed markers and row break, and the absence of B EXCLUDED. Then select "
            "page 2 only and check that only that page prints.",
            "On PDF B, scroll to page 4. At 1280px use toolbar Print. At 375px and 390px measure document coverage "
            "and scroll ownership, then open More and activate Print by keyboard. Cancel each system preview "
            "and check the chosen version, body marker position and trigger focus.",
            "On the unsupported-format fixture, click Print and check the reason, enabled controls and absence "
            "of a system preview.",
            "On PDF B, run the generated Safari console action. Click Print and check the page-six error, "
            "enabled controls, unchanged reading position and absence of a system preview. Restore the action "
            "and retry from the same view. Check that all eight pages reach the system preview.",
        ],
    }


def prepare_print_cases(job, cases):
    pagination = cases.get(HWP_PAGE_COUNT) or prepare_hwp_page_count(job)
    evidence = cases.get(PRINT_CASE) or prepare_print(job)
    pending = cases.get(PENDING_CONTROLS) or pending_controls(evidence)
    script = job_path(job, pending["errors"]["safari_console_action"])
    template = Path(__file__).with_name("print-page-six-failure.js").read_text(encoding="utf-8")
    script.write_text(template.replace("PRINT_PAGE_REQUEST", json.dumps(pending["errors"]["request"])),
                      encoding="utf-8")
    return {HWP_PAGE_COUNT: pagination, PENDING_CONTROLS: pending, PRINT_CASE: evidence, **cases}


def requested_cases(request):
    """Return the requested case IDs, or None when the request has no case list."""
    entries = request.get("case_ids", request.get("cases"))
    if entries is None:
        return None
    if not isinstance(entries, list):
        raise ValueError("The QA request must list its case IDs")
    ids = set()
    for entry in entries:
        if isinstance(entry, dict):
            entry = entry.get("id", entry.get("case_id"))
        if isinstance(entry, str):
            # Retry lists may append a reason after a colon or a spaced em dash.
            case_id = re.split(r":|\s+—\s+", entry, maxsplit=1)[0].strip()
            if case_id:
                ids.add(case_id)
                continue
        raise ValueError("Expected a case ID for each requested case")
    return ids


def select_cases(requested):
    """Return the PPT, DOCX, DOC and shared browser print fixture selections."""
    if requested is None:
        return set(PPT_CASES), {NATIVE: NATIVE, BROWSER: BROWSER}, [], True
    ppt = requested.intersection(PPT_VM_CASES)
    docx = {case: recipe for case, recipe in DOCX_CASES.items() if case in requested}
    doc = [case for case in DOC_CASES if case in requested]
    if not doc and DOC_GROUPS.intersection(requested):
        doc = list(DOC_CASES)
    printing = any(case == PRINT_CASE or case.startswith(f"{PRINT_CASE}.") for case in requested)
    if not (ppt or docx or doc or printing):
        raise ValueError("The QA request contains no supported PPT, DOCX, DOC or web print VM cases")
    return ppt, docx, doc, printing


def read_request(path):
    request = json.loads(path.read_text(encoding="utf-8"))
    candidate = request.get("candidate") or request.get("candidate_sha")
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")
    return request, candidate


def write_receipt(path, receipt):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(receipt, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def guest_executable(job, name, *overrides):
    for key in overrides:
        if configured := os.environ.get(key):
            path = Path(configured).resolve(strict=True)
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"{key} must name an executable candidate helper")
            return str(path)
    for directory in ("GitDoc VM QA.app/Contents/MacOS", "artifacts"):
        path = job_path(job, Path(directory) / name)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def prepare_docx(job, receipt, pending):
    helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
    if not helper:
        raise ValueError("The DOCX fixtures require the staged candidate gitdoc-pdf helper")
    launch_environment = dict(receipt.get("launch_environment", {}))
    launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
    launch_environment["DOCVERS_DOCX_LAYOUT"] = helper
    if BROWSER in pending.values():
        web = guest_executable(job, "gitdoc-local-web", "DOCVERS_AXUM_BIN")
        if web:
            launch_environment["DOCVERS_AXUM_BIN"] = web

    trace = job_path(job, "evidence/docx-reflow-preparation.jsonl")
    os.environ.update(DOCVERS_DOCX_LAYOUT=helper, GITDOC_RENDER_TRACE=str(trace))

    import store

    fixtures = job_path(job, "inputs/docx-insert-reflow")
    fixtures.mkdir(parents=True, exist_ok=True)
    store.initialize()
    prepared = prepare_docx_cases(job, fixtures, pending.values())
    receipt["cases"].update({case: prepared[recipe] for case, recipe in pending.items()})
    receipt["launch_environment"] = launch_environment


def update_workspace(receipt, database):
    from browser_viewer import workspace_info

    workspace = dict(receipt.get("workspace", {}), **workspace_info())
    workspace["desktop_label"] = f"{workspace['workspace_name']} · {workspace['workspace_id'][:8]}"
    launch_environment = dict(receipt.get("launch_environment", {}), DOCVERS_DB=str(database))
    receipt.update(launch_environment=launch_environment, workspace=workspace)


def prepare(job, request, candidate):
    ppt, docx, doc, printing = select_cases(requested_cases(request))
    manifest = job_path(job, "evidence/prepared-fixtures.json")
    database = scratch_database(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    identity = {"candidate": candidate, "status": "prepared", "database": database.relative_to(job).as_posix()}
    receipt = dict(identity, launch_env={}, cases={})
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        previous.setdefault("database", identity["database"])
        if any(previous.get(key) != value for key, value in identity.items()) or not database.is_file():
            raise ValueError("The QA job already has a mismatched fixture receipt")
        receipt.update(previous)
        if isinstance(receipt["cases"], list):
            # Older guest receipts listed completed fixtures by title.
            receipt["cases"] = {case.get("case_id") or case["title"]: case for case in receipt["cases"]}
    pending = {case: recipe for case, recipe in docx.items() if case not in receipt["cases"]}
    pending_print = printing and not PRINT_RECEIPT_CASES.issubset(receipt["cases"])
    if not (ppt or pending or doc or pending_print):
        return

    database.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    # The store reads its database configuration at import time.
    os.environ["DOCVERS_DB"] = str(database)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    import store

    if store.DATABASE != database:
        raise ValueError("The product store must use the disposable QA job database")

    # Keep evidence for each completed format when a later preparation fails.
    if ppt:
        from ppt_cases import prepare_ppt

        launch_env = prepare_ppt(job, receipt["cases"], ppt)
        receipt["launch_env"] = dict(receipt["launch_env"], **launch_env)
        write_receipt(manifest, receipt)
    if doc:
        receipt["cases"].update(prepare_doc_cases(store, job, job_path, doc))
        update_workspace(receipt, database)
        write_receipt(manifest, receipt)
    if pending:
        prepare_docx(job, receipt, pending)
        update_workspace(receipt, database)
        write_receipt(manifest, receipt)
    if pending_print:
        receipt["cases"] = prepare_print_cases(job, receipt["cases"])
        update_workspace(receipt, database)
        write_receipt(manifest, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    prepare(args.job_dir.resolve(strict=True), *read_request(args.request))


if __name__ == "__main__":
    main()
