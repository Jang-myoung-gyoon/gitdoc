"""Prepare synthetic ODT cases in the disposable GitDoc VM guest."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

sys.dont_write_bytecode = True
from odt_cases import AUDIT_CASE, CONVERTER_AUDIT, SERVICE_CONTROL, prepare_cases, requested_cases

ROOT = Path(__file__).resolve().parents[2]


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Expected a path inside the disposable QA job: {path}")
    return resolved


def write_receipt(path, receipt):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare(job, request):
    candidate = request.get("candidate") or request.get("candidate_sha")
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the product QA request")
    selected = requested_cases(request)
    database = job_path(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    for suffix in ("-wal", "-shm", "-journal"):
        job_path(job, str(database) + suffix)
    manifest = job_path(job, "evidence/prepared-fixtures.json")
    fixture = job_path(job, "inputs/styled-linked-image.odt")
    trace = job_path(job, "evidence/render.jsonl")
    if manifest.exists() or fixture.exists():
        raise ValueError("ODT preparation requires fresh fixture and receipt paths")

    # Import the product store only after setting the job-local database.
    os.environ["DOCVERS_DB"] = str(database)
    sys.path.insert(0, str(ROOT))
    import store
    from browser_viewer import workspace_info
    from desktop import bridge
    from odt_edit import NATIVE_TEXT_QA_FIXTURE

    if store.DATABASE != database:
        raise ValueError("The product store must use the disposable QA database")
    store.initialize()
    store.set_desktop_review(False)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    fixture.parent.mkdir(parents=True, exist_ok=True)
    digest, cases = prepare_cases(job, fixture, selected, bridge)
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
    workspace = workspace_info()
    workspace["desktop_label"] = f"{workspace['workspace_name']} · {workspace['workspace_id'][:8]}"
    write_receipt(manifest, {
        "candidate": candidate,
        "status": "prepared",
        "database": database.relative_to(job).as_posix(),
        "render_trace": trace.relative_to(job).as_posix(),
        "launch_env": {NATIVE_TEXT_QA_FIXTURE: digest},
        "workspace": workspace,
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
