"""Guest-only hook: python -B qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True

from doc_compare_cases import CASES as DOC_CASES, prepare_cases as prepare_doc_cases
from docx_reflow import BROWSER, NATIVE, prepare_cases as prepare_docx_cases

CASE_IDS = {
    NATIVE: NATIVE,
    BROWSER: BROWSER,
    "docx.compare.insert-reflow.native-gui": NATIVE,
    "docx.compare.insert-reflow.browser-gui": BROWSER,
    **{case: case for case in DOC_CASES},
}
DOC_GROUPS = {"compare.doc-body", "compare.doc-body.native", "compare.doc-body.macos.native-display"}


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Expected a path inside the disposable QA job: {path}")
    return resolved


def requested_cases(request):
    entries = request.get("case_ids", request.get("cases", [NATIVE, BROWSER]))
    if not isinstance(entries, list):
        raise ValueError("The product QA request must list its case IDs")
    ids = [entry.get("id", entry.get("case_id")) if isinstance(entry, dict) else entry for entry in entries]
    if any(not isinstance(case, str) or not case.strip() for case in ids):
        raise ValueError("Expected a case ID for each requested case")
    case_ids = [re.split(r":|\s+—\s+", case, maxsplit=1)[0].strip() for case in ids]
    selected = {case: CASE_IDS[case] for case in case_ids if case in CASE_IDS}
    if DOC_GROUPS.intersection(case_ids) and not DOC_CASES.keys() & selected.keys():
        selected.update({case: case for case in DOC_CASES})
    if not selected:
        raise ValueError("The product QA request contains no supported DOCX reflow or DOC body comparison VM cases")
    return selected


def write_receipt(path, receipt):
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


def prepare(job, request):
    candidate = request.get("candidate") or request.get("candidate_sha")
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the product QA request")
    selected = requested_cases(request)
    manifest = job_path(job, "evidence/prepared-fixtures.json")
    database = job_path(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    for suffix in ("-wal", "-shm", "-journal"):
        job_path(job, str(database) + suffix)
    identity = {"candidate": candidate, "status": "prepared", "database": database.relative_to(job).as_posix()}
    previous = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    if previous:
        previous.setdefault("database", identity["database"])
        if any(previous.get(key) != value for key, value in identity.items()) or not database.is_file():
            raise ValueError("The QA job already has a mismatched fixture receipt")
    cases = previous.get("cases", {})
    if isinstance(cases, list):
        # Older guest receipts listed completed fixtures by title.
        cases = {case.get("case_id") or case["title"]: case for case in cases}
    doc_selected = [case for case in DOC_CASES if case in selected]
    docx_pending = {case: recipe for case, recipe in selected.items()
                    if recipe in (NATIVE, BROWSER) and case not in cases}
    if not doc_selected and not docx_pending:
        return

    launch_environment = dict(previous.get("launch_environment", {}), DOCVERS_DB=str(database))
    # The store and render trace read their configuration at import time.
    os.environ["DOCVERS_DB"] = str(database)
    if docx_pending:
        fixtures = job_path(job, "inputs/docx-insert-reflow")
        trace = job_path(job, "evidence/docx-reflow-preparation.jsonl")
        launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
        if not helper:
            raise ValueError("The DOCX fixtures require the staged candidate gitdoc-pdf helper")
        launch_environment["DOCVERS_DOCX_LAYOUT"] = helper
        if BROWSER in docx_pending.values():
            web = guest_executable(job, "gitdoc-local-web", "DOCVERS_AXUM_BIN")
            if web:
                launch_environment["DOCVERS_AXUM_BIN"] = web
        os.environ.update(DOCVERS_DOCX_LAYOUT=helper, GITDOC_RENDER_TRACE=str(trace))

    manifest.parent.mkdir(parents=True, exist_ok=True)
    database.parent.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT))
    import store
    from browser_viewer import workspace_info

    if store.DATABASE != database:
        raise ValueError("The product store must use the disposable QA database")
    if docx_pending:
        fixtures.mkdir(parents=True, exist_ok=True)
        store.initialize()
        prepared = prepare_docx_cases(job, fixtures, docx_pending.values())
        cases.update({case: prepared[recipe] for case, recipe in docx_pending.items()})
    if doc_selected:
        cases.update(prepare_doc_cases(store, job, job_path, doc_selected))
    workspace = dict(previous.get("workspace", {}), **workspace_info())
    workspace["desktop_label"] = f"{workspace['workspace_name']} · {workspace['workspace_id'][:8]}"
    write_receipt(manifest, dict(previous, **identity, launch_environment=launch_environment,
                                 launch_env=previous.get("launch_env", {}), workspace=workspace, cases=cases))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    prepare(job, json.loads(args.request.read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
