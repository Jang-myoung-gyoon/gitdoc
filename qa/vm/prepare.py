"""Prepare synthetic PPT inputs for a disposable VM job.

Usage: python -B qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON
The guest app must use the same job-local DOCVERS_DB as this hook.
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[2]


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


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
    for suffix in ("-wal", "-shm", "-journal"):
        job_path(job, str(db_path) + suffix)
    manifest = job_path(job, "evidence/prepared-fixtures.json")
    receipt = {"candidate": candidate, "status": "prepared", "database": db_path.relative_to(job).as_posix()}
    cases = {}
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if any(previous.get(key) != value for key, value in receipt.items()) or not db_path.is_file():
            raise ValueError("The QA job already has a mismatched fixture manifest")
        cases.update(previous["cases"])

    # The store reads DOCVERS_DB at import time.
    os.environ["DOCVERS_DB"] = str(db_path)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    from ppt_cases import prepare_ppt

    prepare_ppt(job, cases)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=manifest.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(dict(receipt, cases=cases), output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.close()
            temporary.replace(manifest)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
