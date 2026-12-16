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

from docx_reflow import BROWSER, NATIVE, prepare_cases as prepare_docx
from hangul_paragraph_break import (
    CASE_IDS as HANGUL_CASE_IDS, add_resume_actions, prepare_cases as prepare_hangul,
)

CASE_IDS = {
    NATIVE: NATIVE,
    BROWSER: BROWSER,
    "docx.compare.insert-reflow.native-gui": NATIVE,
    "docx.compare.insert-reflow.browser-gui": BROWSER,
    **{case: case for case in HANGUL_CASE_IDS},
}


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
    if any(not isinstance(case, str) or not case for case in ids):
        raise ValueError("Expected a case ID for each requested case")
    # Verification handoffs can append instructions to the ID with a colon or em dash.
    case_ids = (re.split(r":|\s+—\s+", case, maxsplit=1)[0].strip() for case in ids)
    selected = {case: CASE_IDS[case] for case in case_ids if case in CASE_IDS}
    if not selected:
        raise ValueError("The product QA request contains no supported fixture cases")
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
    if previous and (any(previous.get(key) != value for key, value in identity.items())
                     or not database.is_file()):
        raise ValueError("The QA job already has a mismatched fixture receipt")
    cases = previous.get("cases", {})
    selected_hangul = set(selected) & HANGUL_CASE_IDS
    pending = {case: recipe for case, recipe in selected.items() if case not in cases}
    if not pending:
        if add_resume_actions(job, cases, selected_hangul):
            write_receipt(manifest, previous)
        return

    recipes = set(pending.values())
    docx = recipes & {NATIVE, BROWSER}
    hangul = recipes & HANGUL_CASE_IDS
    preparation_env = {"DOCVERS_DB": str(database)}
    launch_environment = dict(previous.get("launch_environment", {}))
    launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
    if docx:
        helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
        if not helper:
            raise ValueError("The DOCX fixtures require the staged candidate gitdoc-pdf helper")
        preparation_env["DOCVERS_DOCX_LAYOUT"] = helper
    if BROWSER in docx:
        web = guest_executable(job, "gitdoc-local-web", "DOCVERS_AXUM_BIN")
        if web:
            launch_environment["DOCVERS_AXUM_BIN"] = web
    if hangul:
        converter = guest_executable(job, "rhwp", "DOCVERS_RHWP")
        if not converter:
            raise ValueError("The Hangul fixtures require the staged candidate rhwp helper")
        preparation_env["DOCVERS_RHWP"] = converter
    launch_environment.update(preparation_env)

    manifest.parent.mkdir(parents=True, exist_ok=True)
    database.parent.mkdir(parents=True, exist_ok=True)

    # The store and render trace read their configuration at import time.
    trace_name = "docx-reflow-preparation.jsonl" if docx else "hangul-paragraph-break-preparation.jsonl"
    os.environ.update(preparation_env, GITDOC_RENDER_TRACE=str(job_path(job, Path("evidence") / trace_name)))
    sys.path.insert(0, str(ROOT))
    import store
    from browser_viewer import workspace_info

    if store.DATABASE != database:
        raise ValueError("The product store must use the disposable QA database")
    store.initialize()
    prepared = {}
    if docx:
        fixtures = job_path(job, "inputs/docx-insert-reflow")
        fixtures.mkdir(parents=True, exist_ok=True)
        prepared.update(prepare_docx(job, fixtures, docx))
    if hangul:
        fixtures = job_path(job, "inputs/hangul-paragraph-break")
        fixtures.mkdir(parents=True, exist_ok=True)
        prepared.update(prepare_hangul(job, fixtures, hangul))
    cases.update({case: prepared[recipe] for case, recipe in pending.items()})
    add_resume_actions(job, cases, selected_hangul)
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
