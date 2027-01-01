"""Prepare synthetic document inputs for a disposable VM job.

Usage: python -B qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON
The guest app must use the same job-local DOCVERS_DB as this hook. A request
without a case list selects the PPT and DOCX cases. DOC body comparison and
native save cases are selected by case ID or group.
ODT body preview and styled save, native DOC reader, PPT comparison and PPT fallback
output guard are selected by case ID. The DOC reader cases need neither the DOCX
helper nor a converter.
ODT converter audit inputs can be prepared in a batch. Each audit runs in its own VM lease.
HWP and HWPX paragraph-break cases are selected by case ID and use guest rhwp
to reconstruct their inputs when needed. The HWP CLI case stages its conversion
input so export and extraction run during case execution.
PPT fallback roundtrip and ambiguous mapping need the guest's LibreOffice or DOCVERS_SOFFICE.
The DOCX browser preflight needs the staged candidate gitdoc-pdf helper.
The native DOCX recipe also uses that helper when it is available.
Hangul Enter case IDs select paired HWP/HWPX inputs and need the candidate rhwp helper.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True

import office_readers
from doc_compare_cases import CASES as DOC_CASES, prepare_cases as prepare_doc_cases
from doc_body_save_cases import CASES as DOC_SAVE_CASES, ENV as DOC_SAVE_ENV, GROUP as DOC_SAVE_GROUP
from doc_body_save_cases import EXCLUDED as DOC_SAVE_EXCLUDED, EXCLUDED_RUNNER, excluded_actions
from doc_body_save_cases import prepare_cases as prepare_doc_save_cases
from docx_reflow import BROWSER, NATIVE, prepare_cases as prepare_docx_cases
from hangul_paragraph_break import (
    CASE_IDS as HANGUL_BREAK_CASES, add_resume_actions, prepare_cases as prepare_hangul_break_cases,
)
from hangul_paragraph_cases import CASES as HANGUL_CASES, prepare_case as prepare_hangul_case
from odt_body_cases import CASES as ODT_CASES, prepare_cases as prepare_odt_cases
from odt_cases import AUDIT_CASE, AUDIT_CASE_IDS, CONVERTER_AUDIT, SERVICE_CONTROL
from odt_cases import prepare_cases as prepare_styled_odt_cases, select_cases as select_styled_odt_cases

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


def requested_cases(request):
    """Return the requested case IDs, or None when the request has no case list."""
    entries = request.get("case_ids", request.get("cases", request.get("missing_cases")))
    if entries is None:
        return None
    if not isinstance(entries, list):
        raise ValueError("The QA request must list its case IDs")
    ids = set()
    for entry in entries:
        if isinstance(entry, dict):
            entry = entry.get("id", entry.get("case_id"))
        if isinstance(entry, str):
            # Retry lists may group case IDs and append a failure report after a colon,
            # a middle dot, a spaced em dash or a spaced bar.
            prefix = re.split(r"[:·]|\s+[—|]\s+", entry, maxsplit=1)[0].strip()
            group = [item.strip() for item in prefix.split(",")]
            if all(group):
                ids.update(group)
                continue
        raise ValueError("Expected a case ID for each requested case")
    return ids


def reader_cases(requested):
    """Return the requested native DOC reader cases; they need no DOCX helper or converter."""
    return [] if requested is None else [case for case in office_readers.CASE_IDS if case in requested]


def select_cases(requested):
    """Return the selected PPT, DOCX, DOC, ODT body, Hangul Shift+Return, styled ODT and Hangul Enter recipes."""
    if requested is None:
        return set(PPT_CASES), {NATIVE: NATIVE, BROWSER: BROWSER}, [], [], [], {}, set()
    ppt = requested.intersection(PPT_VM_CASES)
    docx = {case: recipe for case, recipe in DOCX_CASES.items() if case in requested}
    doc = [case for case in DOC_CASES if case in requested]
    if not doc and DOC_GROUPS.intersection(requested):
        doc = list(DOC_CASES)
    doc_save = [case for case in DOC_SAVE_CASES if case in requested]
    if not doc_save and DOC_SAVE_GROUP in requested:
        doc_save = list(DOC_SAVE_CASES)
    doc.extend(doc_save)
    odt = [case for case in ODT_CASES if case in requested]
    hangul = [case for case in HANGUL_CASES if case in requested]
    styled_odt = select_styled_odt_cases(requested)
    hangul_break = requested.intersection(HANGUL_BREAK_CASES)
    if not (ppt or docx or doc or odt or hangul or styled_odt or hangul_break or reader_cases(requested)):
        raise ValueError("The QA request contains no supported VM cases")
    return ppt, docx, doc, odt, hangul, styled_odt, hangul_break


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
    browser = BROWSER in pending.values()
    helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
    launch_environment = dict(receipt.get("launch_environment", {}))
    launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
    layout_helper = None
    if helper:
        layout_helper = {"path": helper, "sha256": sha256(Path(helper).read_bytes()).hexdigest()}
        launch_environment["DOCVERS_DOCX_LAYOUT"] = helper
    if browser:
        if not helper:
            raise ValueError("The DOCX browser preflight requires the staged candidate gitdoc-pdf helper")
        web = guest_executable(job, "gitdoc-local-web", "DOCVERS_AXUM_BIN")
        if web:
            launch_environment["DOCVERS_AXUM_BIN"] = web
        trace = job_path(job, "evidence/docx-reflow-preparation.jsonl")
        os.environ.update(DOCVERS_DOCX_LAYOUT=helper, GITDOC_RENDER_TRACE=str(trace))

    import store

    store.initialize()
    prepared = prepare_docx_cases(job, job_path, pending.values())
    receipt["cases"].update({case: dict(prepared[recipe], case_id=case, status="prepared",
                                        docx_layout_helper=layout_helper)
                             for case, recipe in pending.items()})
    receipt["launch_environment"] = launch_environment


def configure_rhwp(job):
    helper = guest_executable(job, "rhwp", "DOCVERS_RHWP")
    if helper:
        os.environ["DOCVERS_RHWP"] = helper
    return helper


def prepare_hangul_break(job, receipt, pending):
    converter = configure_rhwp(job)
    if not converter:
        raise ValueError("The Hangul fixtures require the staged candidate rhwp helper")
    launch_environment = dict(receipt.get("launch_environment", {}), DOCVERS_RHWP=converter)
    launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
    trace = job_path(job, "evidence/hangul-paragraph-break-preparation.jsonl")
    os.environ["GITDOC_RENDER_TRACE"] = str(trace)

    import store

    fixtures = job_path(job, "inputs/hangul-paragraph-break")
    fixtures.mkdir(parents=True, exist_ok=True)
    store.initialize()
    receipt["cases"].update(prepare_hangul_break_cases(job, fixtures, pending))
    receipt["launch_environment"] = launch_environment


def update_workspace(receipt, database):
    from browser_viewer import workspace_info

    workspace = dict(receipt.get("workspace", {}), **workspace_info())
    workspace["desktop_label"] = f"{workspace['workspace_name']} · {workspace['workspace_id'][:8]}"
    launch_environment = dict(receipt.get("launch_environment", {}), DOCVERS_DB=str(database))
    receipt.update(launch_environment=launch_environment, workspace=workspace)


def prepare_styled_odt(job, receipt, selected):
    from desktop import bridge
    from odt_edit import NATIVE_TEXT_QA_FIXTURE

    fixture = job_path(job, "inputs/styled-linked-image.odt")
    trace = job_path(job, "evidence/render.jsonl")
    fixture.parent.mkdir(parents=True, exist_ok=True)
    digest, cases = prepare_styled_odt_cases(job, fixture, selected, bridge)
    for case_id, name, output in (
        (AUDIT_CASE, CONVERTER_AUDIT, "odt-service-access.json"),
        (f"{AUDIT_CASE}/{SERVICE_CONTROL}", SERVICE_CONTROL, "odt-service-positive-control.json"),
    ):
        if case_id in cases:
            script = Path(__file__).with_name("odt_service_audit.py").resolve(strict=True)
            recipe = {
                "argv": [sys.executable, "-B", str(script), str(job)],
                "receipt": f"evidence/{output}",
            }
            if name == CONVERTER_AUDIT:
                verifier = script.with_name("odt_service_evidence.py").resolve(strict=True)
                recipe["verify_argv"] = [sys.executable, "-B", str(verifier), str(job)]
            cases[case_id][name]["service_recipe"] = recipe
    receipt["cases"].update(cases)
    receipt["render_trace"] = trace.relative_to(job).as_posix()
    receipt["launch_environment"]["GITDOC_RENDER_TRACE"] = str(trace)
    if any(name != "unqualified" for names in selected.values() for name in names):
        receipt["launch_env"][NATIVE_TEXT_QA_FIXTURE] = digest
        receipt["launch_environment"][NATIVE_TEXT_QA_FIXTURE] = digest


def prepare(job, request, candidate):
    requested = requested_cases(request)
    ppt, docx, doc, odt, hangul, styled_odt, hangul_break = select_cases(requested)
    readers = reader_cases(requested)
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
    cases = receipt["cases"]
    all_cases = set(cases).union(ppt, docx, doc, odt, hangul, styled_odt, hangul_break, readers)
    if len(all_cases) > 1 and all_cases.intersection(AUDIT_CASE_IDS):
        # The guest OS audit covers the whole lease. Hand off fresh requests
        # even though the synthetic audit inputs can be seeded together.
        receipt["dedicated_lease_requests"] = [
            {"candidate": candidate, "case_ids": [case_id]}
            for case_id in AUDIT_CASE_IDS if case_id in all_cases
        ]
    pending = {case: recipe for case, recipe in docx.items() if case not in cases}
    doc_save = []
    for case in doc:
        if case in DOC_SAVE_CASES:
            previous_case = receipt["cases"].get(case, {})
            if (previous_case.get("status") != "prepared"
                    or (case == DOC_SAVE_EXCLUDED and previous_case.get("runner") != EXCLUDED_RUNNER)):
                doc_save.append(case)
            elif case == DOC_SAVE_EXCLUDED:
                actions = excluded_actions(job)
                if any(previous_case.get(key) != value for key, value in actions.items()):
                    previous_case.update(actions)
                    write_receipt(manifest, receipt)
    doc = [case for case in doc if case in DOC_CASES]
    odt = [case for case in odt if receipt["cases"].get(case, {}).get("status") != "passed"]
    hangul = [case for case in hangul if receipt["cases"].get(case, {}).get("status") not in {"prepared", "passed"}]
    styled_odt = {case: names for case, names in styled_odt.items() if case not in cases}
    pending_break = hangul_break.difference(cases)
    readers = [case for case in readers if case not in cases]
    if not (ppt or pending or doc or doc_save or odt or hangul or styled_odt or pending_break or readers):
        if add_resume_actions(job, cases, hangul_break):
            write_receipt(manifest, receipt)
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
    if doc_save:
        os.environ["GITDOC_RENDER_TRACE"] = str(job_path(job, "evidence/doc-body-save-preparation.jsonl"))
        receipt["cases"].update(prepare_doc_save_cases(store, job, job_path, doc_save))
        update_workspace(receipt, database)
        launch_environment = receipt["launch_environment"]
        launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        launch_environment[DOC_SAVE_ENV] = "1"
        receipt["launch_env"][DOC_SAVE_ENV] = "1"
        write_receipt(manifest, receipt)
    if odt:
        store.initialize()
        receipt["cases"].update(prepare_odt_cases(job, job_path, odt))
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        write_receipt(manifest, receipt)
    native_docx = {case: recipe for case, recipe in pending.items() if recipe == NATIVE}
    if native_docx:
        prepare_docx(job, receipt, native_docx)
        update_workspace(receipt, database)
        write_receipt(manifest, receipt)
    if hangul:
        store.initialize()
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        for case in hangul:
            receipt["cases"][case] = prepare_hangul_case(store, job, job_path, case, lambda: configure_rhwp(job))
            write_receipt(manifest, receipt)
    if styled_odt:
        store.initialize()
        update_workspace(receipt, database)
        prepare_styled_odt(job, receipt, styled_odt)
        write_receipt(manifest, receipt)
    if readers:
        # The native DOC reader cases register their own files in the guest app; only the schema is needed here.
        store.initialize()
        fixtures = job_path(job, "inputs/office-readers")
        fixtures.mkdir(parents=True, exist_ok=True)
        receipt["cases"].update(office_readers.prepare_cases(job, fixtures, set(readers)))
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        write_receipt(manifest, receipt)
    browser_docx = {case: recipe for case, recipe in pending.items() if recipe == BROWSER}
    if browser_docx:
        prepare_docx(job, receipt, browser_docx)
        update_workspace(receipt, database)
        write_receipt(manifest, receipt)
    if pending_break:
        prepare_hangul_break(job, receipt, pending_break)
        update_workspace(receipt, database)
    if add_resume_actions(job, cases, hangul_break) or pending_break:
        write_receipt(manifest, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    prepare(args.job_dir.resolve(strict=True), *read_request(args.request))


if __name__ == "__main__":
    main()
