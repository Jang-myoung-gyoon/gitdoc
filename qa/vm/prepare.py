"""Prepare synthetic PPT, DOCX, DOC, ODT and web print inputs for a disposable VM job.

Usage: python -B qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON
The guest app must use the same job-local DOCVERS_DB as this hook. A request
without a case list selects the PPT, DOCX and browser print fixture groups.
DOC body comparison cases are selected by case ID or group.
Browser print subcases prepare their required inputs. Use web.viewer.print for the full set.
The PPT comparison and fallback output guard are selected by case ID.
ODT body preview cases are selected by case ID.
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
from odt_body_cases import CASES as ODT_CASES, prepare_cases as prepare_odt_cases
from print_evidence import HANDOFF as PRINT_HANDOFF, prepare_handoff as prepare_print_handoff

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
PRINT_PDF = "pdf-output"
PRINT_HWP = "hwp-output"
PRINT_XLSX = "xlsx-output"
PRINT_COMPARE = "compare-version"
PRINT_CONTROLS = "controls-and-cancel"
PRINT_ERRORS = "errors"
PRINT_DOWNLOAD_FAILURE_SCRIPT = "inputs/print-original-size-failure.js"
PRINT_OUTPUTS = {PRINT_PDF, PRINT_HWP, PRINT_XLSX, PRINT_COMPARE, PRINT_CONTROLS, PRINT_ERRORS}
ALL_PRINT_CASES = {HWP_PAGE_COUNT, *(f"{PRINT_CASE}.{key}" for key in PRINT_OUTPUTS)}
PRINT_ACCEPTANCE_RETRY = (
    "Complete the actual behaviors still unverified in this candidate's acceptance plan. "
    "Use existing passing evidence and the recorded local error to determine the remaining scope."
)
SYSTEM_PRINT_PAPER = (
    "Check the system PDF's page dimensions against the paper and orientation recorded in Safari's print dialog. "
    "Allow rounding to whole points. Check the page range, body proportions and clipping at the selected scale. "
    "The body may rotate or move to fit the selected paper."
)
ORIGINAL_SIZE_PAPER = (
    "Compare each downloaded page's size, orientation, margins and body positions with the source print layout."
)


def print_paper_expectations(**original_geometry):
    return {
        "system_print": {"expected": SYSTEM_PRINT_PAPER},
        "original_size_pdf": {"expected": ORIGINAL_SIZE_PAPER, **original_geometry},
    }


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
        "included_by_page": markers,
        "previous_safari_result": {"candidate": "3b6f08f9a00c52959411ddbc5cd9f141d5a00a5f",
                                   "pages": 4, "paper": "US Letter portrait", "scale_percent": 100},
        "paper_expectations": print_paper_expectations(paper="A4 portrait"),
        "steps": [
            "Run this case first in guest Safari. Confirm the selected main v1.0.0 renders two pages.",
            "Use 더보기 → 원본 용지 크기로 PDF 저장 without opening print preview. "
            f"{ORIGINAL_SIZE_PAPER} Check the two original A4 portrait pages.",
            "Click the toolbar Print button and capture the system preview at the previous Safari settings.",
            f"Save from the system preview. {SYSTEM_PRINT_PAPER} Check both pages for unclipped Korean text "
            "and table values. Record a result for each output.",
            "Check font embedding and extract the Korean text and table values from both saved files. Inspect "
            "both pages in Preview and PDFium, including the glyphs and table line breaks.",
        ],
    }


def prepare_narrow_print_hwp(job):
    from browser_scroll_fixtures import generate_pair, make_hwp, seed_pair
    from store import initialize

    title = ("아주 긴 한글 문서 제목에서 확정 버전과 파일 이름 표시를 확인 " * 2).strip()
    inputs = job_path(job, "inputs/web-viewer-print/narrow-hwp")
    inputs.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=inputs) as staging:
        a, b, pages = generate_pair(Path(staging), "hwp", make_hwp, title)
        paths = [source.replace(inputs / source.name) for source in (a, b)]
    initialize()
    base, compare, target = seed_pair(*paths, title)
    return {
        "a": base, "compare": compare, "b": target,
        "title": title, "filenames": [path.name for path in paths],
        "files": [path.relative_to(job).as_posix() for path in paths],
        "pages": pages, "viewport": {"width": 640, "height": 420},
        "steps": [
            "Open the HWP comparison at 640 × 420 CSS px. Check that the fixed toolbar fits on one row, "
            "the title and revised filename are visible in it, and 더보기 is reachable by keyboard.",
            "With 더보기 focused, press Enter to open it. Compare the complete title and revised filename "
            "shown there with title and filenames[1] in this receipt. Record the current reading position.",
            "From 더보기 press Tab and confirm focus is on 인쇄. Press Enter and verify 인쇄할 버전 선택 opens "
            "with 기준본 and 수정본. Press Escape and verify the chooser closes, focus returns to 인쇄 in "
            "더보기, and the reading position is unchanged.",
        ],
    }


def prepare_print(job, pending, previous):
    from browser_scroll_fixtures import PRINT_FRAME_INSET_PT, generate_pair, make_hwp, make_pdf, make_print_sheet, seed_pair
    from store import database, initialize

    inputs = job_path(job, "inputs/web-viewer-print")
    inputs.mkdir(parents=True, exist_ok=True)
    required = set(pending)
    if pending & {PRINT_COMPARE, PRINT_CONTROLS, PRINT_ERRORS}:
        required.add(PRINT_PDF)
    if PRINT_COMPARE in pending:
        required.add(PRINT_HWP)
    specs = (
        (PRINT_PDF, "pdf", "Print QA PDF", lambda *args: make_pdf(*args, for_print=True),
         {"pages": 8, "markers": "PDF {A|B} PAGE {1..8} {START|END}",
          "paper_expectations": print_paper_expectations(
              default_size_pt=[480, 700], page_6_size_pt=[700, 480], frame_inset_pt=PRINT_FRAME_INSET_PT,
          )}),
        (PRINT_HWP, "hwp", "Print QA HWP", make_hwp,
         {"pages": 8, "markers": "HWP {A|B} PAGE {1..8} {START|END}",
          "paper_expectations": print_paper_expectations(paper="A4 portrait")}),
        (PRINT_XLSX, "xlsx", "Print QA workbook", make_print_sheet,
         {"pages": 2, "range": "A1:H40", "fit_to_width": 1, "break_after_row": 20,
          "included_by_page": [["B PRINT START"], ["B PRINT NEXT", "B END"]], "excluded": "B EXCLUDED",
          "paper_expectations": print_paper_expectations(paper="A4 landscape", margin_mm=15)}),
        (PRINT_ERRORS, "pdf", "Print QA unsupported", lambda *args: make_pdf(*args, for_print=True), {}),
    )
    evidence = dict(previous)
    with TemporaryDirectory(dir=inputs) as staging:
        # Finish all external conversions before changing the guest's workspace.
        generated = []
        for key, suffix, title, make, expected in specs:
            if key in required and key not in evidence:
                try:
                    a, b, _ = generate_pair(Path(staging), suffix, make, title)
                except Exception as error:
                    raise RuntimeError(f"Could not generate {title}: {error}") from error
                generated.append((key, title, a, b, expected))
        initialize()
        for key, title, a, b, expected in generated:
            paths = [source.replace(inputs / source.name) for source in (a, b)]
            base, compare, target = seed_pair(*paths, title)
            if key == PRINT_ERRORS:
                version = int(base.rsplit("=", 1)[1])
                with database(write=True) as db:
                    db.execute("UPDATE versions SET extension = 'unsupported' WHERE id = ?", (version,))
                pdf_b = evidence[PRINT_PDF]["b"]
                page, version = pdf_b.split("?version=")
                evidence[key] = {"unsupported": base, "render_failure": pdf_b,
                                 "request": f"{page}/versions/{version}/preview/6.png?print=1",
                                 "http_status": 422, "safari_console_action": "inputs/print-page-six-failure.js",
                                 "safari_restore_action": "restoreGitDocPrintPageSix()"}
            else:
                evidence[key] = {"a": base, "compare": compare, "b": target,
                                 "files": [path.relative_to(job).as_posix() for path in paths], **expected}

    if PRINT_COMPARE in pending and PRINT_COMPARE not in evidence:
        evidence[PRINT_COMPARE] = {
            "pdf": evidence[PRINT_PDF]["compare"], "hwp": evidence[PRINT_HWP]["compare"],
            "paper_expectations": print_paper_expectations(),
        }
    if PRINT_CONTROLS in pending and PRINT_CONTROLS not in evidence:
        evidence[PRINT_CONTROLS] = {"route": evidence[PRINT_PDF]["b"],
                                   "viewport_widths": [1280, 375, 390], "start_page": 4}
    return evidence


SAVE_ORIGINAL = (
    "Use 원본 용지 크기로 PDF 저장. Confirm the action downloads only the chosen version without opening print preview. "
    f"{ORIGINAL_SIZE_PAPER} Check page order, bookmarks, "
    "embedded fonts, Unicode mapping and text extraction. Inspect each page in Preview and PDFium and verify that "
    "viewer UI is absent."
)
SYSTEM_PRINT = (
    "Capture Safari's paper, orientation, scale and page range before saving. "
    f"{SYSTEM_PRINT_PAPER} Letter portrait is valid when selected, including as the default. "
    "Inspect every page in Preview and PDFium for clipped content, distorted proportions and viewer UI. "
    "Record a separate result for the system PDF and the original-size PDF."
)
PRINT_STEPS = {
    PRINT_PDF: [
        f"Open PDF B and use 더보기. {SAVE_ORIGINAL} Check 480 × 700 pt on pages 1–5 and 7–8 and 700 × 480 pt "
        "on page 6. Measure the 12 pt inset of the frame on each original-size page.",
        f"From page 4, click toolbar Print. {SYSTEM_PRINT} Check all eight B pages and all four sides of each frame, "
        "including page 6 when Safari turns the landscape content for portrait paper. Repeat with A4 landscape.",
    ],
    PRINT_HWP: [
        f"Open HWP B and use 더보기. {SAVE_ORIGINAL} Verify eight A4 portrait pages.",
        f"From page 4, print HWP B at the system defaults. {SYSTEM_PRINT} Verify all eight pages, the unclipped "
        "Korean body and the B start and end markers in order, including pages 1 and 8. Check font embedding and "
        "Korean text extraction from the system output.",
    ],
    PRINT_COMPARE: [
        "Open each PDF and HWP comparison, click toolbar 인쇄 and capture the two button groups. Use the 인쇄 button "
        "inside 기준본 · main · v1.0.0 for A and inside 수정본 · main · v1.1.0 for B. Save each output separately.",
        f"{SYSTEM_PRINT} Verify all eight pages and both markers on each page, with the other version's markers and "
        "the comparison UI absent. Check for clipping on all four sides of the PDF frame, "
        "including on mixed-orientation page 6.",
        f"Reopen the version chooser and use the save button inside each version's group. {SAVE_ORIGINAL} "
        "Check the eight A or B pages against that same version's PDF or HWP original-size layout.",
    ],
    PRINT_XLSX: [
        f"Open XLSX B and use 더보기. {SAVE_ORIGINAL} Check A4 landscape and the 15 mm margins against the Calc "
        "print layout. Record the A1 and A21 glyph positions, which include the cell text inset. Check both pages, "
        "the A1:H40 print area, the markers on each page and the break before row 21.",
        f"Print at system defaults and again with A4 landscape at 100%. {SYSTEM_PRINT} "
        "Check both pages for clipped content, the listed markers, the row break and the absence of B EXCLUDED.",
        "For the A4 landscape system copy, measure the left edges of A1 and A21 and the width of the A1 marker. "
        "Check that the left edges align and are closer to the sheet edge than the prior 114.00 pt, "
        "and that A1 is wider than the prior 37.76 pt. Then print page 2 only and verify the selection.",
    ],
    PRINT_CONTROLS: [
        "If the PDF width checks already passed, use only the narrow_hwp steps below for the remaining HWP check.",
        "Open PDF A and switch to B. Confirm the system preview stays closed until Print is activated. "
        "On PDF B, scroll to page 4. Open More and check that the help describes the system paper settings and "
        "the option to preserve source paper dimensions, orientation and margins. At 1280px use toolbar Print. "
        "At 375px and 390px measure document coverage and scroll ownership, then open More and activate Print by "
        "keyboard. Cancel each system preview and check the selected version, body marker position and trigger focus.",
        "On comparison page 4, leave More open at 1280px and use toolbar Print to choose the base version. At "
        "375px and 390px, open the print dialog from More by keyboard and choose the revised version. In each "
        "case measure the same body marker relative to the document viewport immediately before opening Print "
        "and after cancelling the system preview. Record the marker and viewport coordinates and active page. "
        "Check focus returns to toolbar Print at 1280px and to More at 375px and 390px. Then scroll manually "
        "and confirm the document moves normally.",
        "Use narrow_hwp for the 640 × 420 comparison, including the expected full title and filenames.",
    ],
    PRINT_ERRORS: [
        "On the unsupported-format fixture, click Print and check the reason, enabled controls and absence of a system preview.",
        "On PDF B, run the generated Safari console action. Click Print and check the page-six error, enabled controls, "
        "unchanged reading position and absence of a system preview. Restore the action and retry from the same view. "
        "Check that all eight pages reach the system preview.",
        f"On PDF B, run {PRINT_DOWNLOAD_FAILURE_SCRIPT} in the Safari console. Use 원본 용지 크기로 PDF 저장 and "
        "check that the generation error is shown, there is no download or system preview, and reading position is "
        "unchanged. Run restoreGitDocOriginalSizePDF() and retry the same download.",
    ],
}


def prepare_print_cases(job, cases, selected):
    if HWP_PAGE_COUNT in selected and HWP_PAGE_COUNT not in cases:
        cases[HWP_PAGE_COUNT] = prepare_hwp_page_count(job)

    outputs = {key for key in PRINT_OUTPUTS if f"{PRINT_CASE}.{key}" in selected}
    if not outputs:
        return

    evidence = cases.get(PRINT_CASE, {})
    if outputs.difference(evidence):
        evidence = prepare_print(job, outputs, evidence)
    if PRINT_CONTROLS in outputs and "narrow_hwp" not in evidence[PRINT_CONTROLS]:
        evidence[PRINT_CONTROLS]["narrow_hwp"] = prepare_narrow_print_hwp(job)
    cases[PRINT_CASE] = evidence
    if PRINT_ERRORS in outputs:
        failure = evidence[PRINT_ERRORS]
        script = job_path(job, failure["safari_console_action"])
        script.parent.mkdir(parents=True, exist_ok=True)
        template = Path(__file__).with_name("print-page-six-failure.js").read_text(encoding="utf-8")
        script.write_text(template.replace("PRINT_PAGE_REQUEST", json.dumps(failure["request"])), encoding="utf-8")
        script = job_path(job, PRINT_DOWNLOAD_FAILURE_SCRIPT)
        template = Path(__file__).with_name(script.name).read_text(encoding="utf-8")
        export_request = failure["request"].removesuffix("/6.png?print=1") + "/export.pdf?print=1&download=1"
        script.write_text(template.replace("PRINT_DOWNLOAD_REQUEST", json.dumps(export_request)), encoding="utf-8")

    shared = {**evidence, **cases.get(PENDING_CONTROLS, {})}
    for key in sorted(outputs):
        action = dict(evidence[key], steps=PRINT_STEPS[key])
        case_id = f"{PRINT_CASE}.{key}"
        if key == PRINT_CONTROLS:
            action.update(minimum_document_viewport_ratio=0.9, scroll_owners=1)
            # Refresh receipts that already have the PDF controls evidence.
            cases.setdefault(case_id, {}).update(action)
        if key == PRINT_ERRORS:
            action.update(safari_failure="image decode", expected_message="인쇄할 수 없습니다. 6쪽을 렌더링할 수 없습니다.")
        shared[key] = cases.setdefault(case_id, action)
    shared["steps"] = [step for key, steps in PRINT_STEPS.items() if f"{PRINT_CASE}.{key}" in cases for step in steps]
    cases[PENDING_CONTROLS] = shared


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
            # Retry lists may include a reason or a case evidence summary after the ID.
            case_id = re.split(r":|\s+[—|]\s+", entry, maxsplit=1)[0].strip()
            if case_id:
                ids.add(case_id)
                continue
        raise ValueError("Expected a case ID for each requested case")
    return ids


def select_cases(requested):
    """Return the selected PPT, DOCX, DOC, ODT and web print recipes in that order."""
    if requested is None:
        return set(PPT_CASES), {NATIVE: NATIVE, BROWSER: BROWSER}, [], [], ALL_PRINT_CASES
    ppt = requested.intersection(PPT_VM_CASES)
    docx = {case: recipe for case, recipe in DOCX_CASES.items() if case in requested}
    doc = [case for case in DOC_CASES if case in requested]
    if not doc and DOC_GROUPS.intersection(requested):
        doc = list(DOC_CASES)
    odt = [case for case in ODT_CASES if case in requested]
    printing = ALL_PRINT_CASES if {PRINT_CASE, PENDING_CONTROLS} & requested else ALL_PRINT_CASES & requested
    # The print card's VM retry can carry the acceptance handoff in place of case IDs.
    if requested == {PRINT_ACCEPTANCE_RETRY}:
        printing = ALL_PRINT_CASES
    if not (ppt or docx or doc or odt or printing):
        raise ValueError("The QA request contains no supported PPT, DOCX, DOC, ODT or web print VM cases")
    return ppt, docx, doc, odt, printing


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
    ppt, docx, doc, odt, printing = select_cases(requested_cases(request))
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
    pending_odt = [case for case in odt if receipt["cases"].get(case, {}).get("status") != "passed"]
    pending_print = printing.difference(receipt["cases"])
    controls_case = f"{PRINT_CASE}.{PRINT_CONTROLS}"
    if controls_case in printing and "narrow_hwp" not in receipt["cases"].get(controls_case, {}):
        pending_print.add(controls_case)
    error_case = f"{PRINT_CASE}.{PRINT_ERRORS}"
    if error_case in printing and error_case not in pending_print:
        script = receipt["cases"][error_case]["safari_console_action"]
        if any(not job_path(job, path).is_file() for path in (script, PRINT_DOWNLOAD_FAILURE_SCRIPT)):
            pending_print.add(error_case)
    if not (ppt or pending or doc or pending_odt or printing):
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
    if pending_odt:
        store.initialize()
        receipt["cases"].update(prepare_odt_cases(job, job_path, pending_odt))
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        write_receipt(manifest, receipt)
    if pending:
        prepare_docx(job, receipt, pending)
        update_workspace(receipt, database)
        write_receipt(manifest, receipt)
    if printing:
        try:
            if pending_print:
                prepare_print_cases(job, receipt["cases"], pending_print)
                update_workspace(receipt, database)
            actions = prepare_print_handoff(job, receipt["cases"], printing, job_path)
            before = receipt.get(PRINT_HANDOFF, {})
            after = {**before, **actions}
            if pending_print or before != after:
                if after:
                    receipt[PRINT_HANDOFF] = after
                write_receipt(manifest, receipt)
        except Exception as error:
            print(f"VM print fixture preparation failed: {error} (cases: {', '.join(sorted(printing))})",
                  file=sys.stderr, flush=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    prepare(args.job_dir.resolve(strict=True), *read_request(args.request))


if __name__ == "__main__":
    main()
