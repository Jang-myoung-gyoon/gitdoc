"""Verify that the current guest job can hand off its ODT audit evidence."""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from odt_cases import AUDIT_CASE, CONVERTER_AUDIT, dedicated_audit_case
from prepare import job_path


def evidence_file(job, relative):
    path = job_path(job, relative)
    if (job / relative).is_symlink() or not path.is_file() or not path.stat().st_size:
        raise ValueError(f"Missing or unreadable current-job evidence: {relative}")
    return path


def verify(job):
    prepared = json.loads(evidence_file(job, "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))
    _, _, case = dedicated_audit_case(prepared, (AUDIT_CASE, CONVERTER_AUDIT))
    recipe = case["service_recipe"]
    receipt = json.loads(evidence_file(job, recipe["receipt"]).read_text(encoding="utf-8"))
    recorder = Path(__file__).with_name("odt_service_audit.py")
    fixture, = case["fixtures"]
    expected = {
        "candidate": prepared["candidate"],
        "job": job.name,
        "case_id": AUDIT_CASE,
        "workspace_id": prepared["workspace"]["workspace_id"],
        "document_id": case["document_id"],
        "original": {"version_id": case["base_version_id"], "sha256": fixture["sha256"]},
        "saved": {"version_id": case["saved_version_id"], "sha256": case["saved_version_sha256"]},
        "recorder_sha256": sha256(recorder.read_bytes()).hexdigest(),
        "status": "complete",
        "truncated": False,
    }
    for field, value in expected.items():
        if receipt.get(field) != value:
            raise ValueError(f"Current-job ODT service receipt mismatch: {field}")

    start, end = (datetime.fromisoformat(bound).timestamp() * 1000 for bound in receipt["utc_bounds"])
    trace = evidence_file(job, prepared["render_trace"])
    # Receipt bounds are rounded to milliseconds while trace events carry fractional milliseconds.
    with trace.open(encoding="utf-8") as stream:
        events = (json.loads(line) for line in stream if line.strip())
        if not any(start <= event["end_wall_ms"] < end + 1 for event in events):
            raise ValueError("No render trace events during the current-job ODT service recording")
    return {"status": "collected", "job": job.name, "case_id": AUDIT_CASE,
            "service_receipt": recipe["receipt"], "render_trace": prepared["render_trace"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.job_dir.resolve(strict=True))))
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"ODT service evidence unavailable: {error}\n")
