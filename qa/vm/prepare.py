"""Prepare synthetic DOCX inputs after candidate installation and before workspace launch."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

from docx_reflow import BROWSER, NATIVE, prepare_cases

ROOT = Path(__file__).resolve().parents[2]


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
    selected = [case for case in (NATIVE, BROWSER) if case in ids]
    if not selected:
        raise ValueError("The product QA request contains no DOCX insert-reflow VM cases")
    return selected


def write_receipt(path, receipt):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
    database = job_path(job, "artifacts/workspace.sqlite")
    sidecars = [job_path(job, str(database) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    fixtures = job_path(job, "inputs/docx-insert-reflow")
    trace = job_path(job, "evidence/docx-reflow-preparation.jsonl")
    if any(path.exists() for path in [manifest, database, *sidecars, fixtures, trace]):
        raise ValueError("DOCX preparation requires a fresh scratch database and fixture paths")

    launch_environment = {"DOCVERS_DB": str(database)}
    helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
    if helper:
        launch_environment["DOCVERS_DOCX_LAYOUT"] = helper
    if BROWSER in selected:
        if not helper:
            raise ValueError("The DOCX browser fixture requires the staged candidate gitdoc-pdf helper")
        web = guest_executable(job, "gitdoc-local-web", "DOCVERS_AXUM_BIN")
        if web:
            launch_environment["DOCVERS_AXUM_BIN"] = web

    manifest.parent.mkdir(parents=True, exist_ok=True)
    database.parent.mkdir(parents=True, exist_ok=True)
    fixtures.mkdir(parents=True)

    # The store and render trace read their configuration at import time.
    os.environ.update(launch_environment, GITDOC_RENDER_TRACE=str(trace))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    import store
    from browser_viewer import workspace_info

    if store.DATABASE != database:
        raise ValueError("The product store must use the disposable QA database")
    store.initialize()
    store.set_desktop_review(False)
    cases = prepare_cases(job, fixtures, selected)
    write_receipt(manifest, {
        "candidate": candidate,
        "status": "prepared",
        "database": database.relative_to(job).as_posix(),
        "launch_environment": launch_environment,
        "workspace": workspace_info(),
        "cases": cases,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    prepare(job, json.loads(args.request.read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
