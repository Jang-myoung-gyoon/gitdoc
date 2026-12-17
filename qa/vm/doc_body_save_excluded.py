"""Exercise only the prepared DOC exclusion case through the guest app bridge.

Usage: python -B qa/vm/doc_body_save_excluded.py JOB_DIR PRODUCT_QA_REQUEST_JSON CASE_ID
Run after preparation under the guest execution audit. This action records the
product render trace separately from preparation and GUI activity.
"""

import argparse
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
from tempfile import mkdtemp

from doc_body_save_cases import CONTROL_NAMES, ENV, EXCLUDED, EXCLUDED_RUNNER, FOLDER, SHARED_SECTOR
from prepare import job_path, read_request, requested_cases, scratch_database, select_cases, write_receipt

EVIDENCE = "evidence/doc-body-save-excluded.json"


def snapshot(database, source):
    doc, branch = source["document_id"], source["branch"]
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        title = db.execute("SELECT title FROM documents WHERE id = ?", (doc,)).fetchone()
        head = db.execute("SELECT head_id FROM branches WHERE document_id = ? AND name = ?",
                          (doc, branch)).fetchone()
        versions = db.execute("SELECT id, base_id, version_label, extension, filename, sha256, status "
                              "FROM versions WHERE document_id = ? ORDER BY number", (doc,)).fetchall()
    if title is None or title["title"] != source["title"] or head is None:
        raise ValueError(f"Prepared document or branch is missing: {source['title']}")
    return {"head_id": head["head_id"], "versions": [dict(version) for version in versions]}


def bridge_requests(executable, job, env, requests):
    payload = "".join(json.dumps(request) + "\n" for request in requests)
    with subprocess.Popen([executable, "--headless-bridge"], cwd=job, env=env, encoding="utf-8",
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as bridge:
        try:
            stdout, stderr = bridge.communicate(payload, timeout=45)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(bridge.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            bridge.communicate()
            raise
    replies = [json.loads(line) for line in stdout.splitlines()]
    if bridge.returncode or len(replies) != len(requests):
        raise ValueError(f"Candidate bridge returned {bridge.returncode} with {len(replies)} replies: {stderr}")
    return replies


def exercise(job, output, database, executable, env, name, source, expected_error):
    original = job_path(job, Path(FOLDER) / f"{name}.doc")
    data = original.read_bytes()
    digest = source["sha256"]
    if source["path"] != original.relative_to(job).as_posix() or sha256(data).hexdigest() != digest:
        raise ValueError(f"Synthetic DOC does not match its preparation receipt: {name}")

    base, doc = source["initial_version_id"], source["document_id"]
    before = snapshot(database, source)
    versions = before["versions"]
    if (before["head_id"] != base or len(versions) != 1 or source["initial_version_count"] != 1
            or versions[0]["id"] != base or versions[0]["base_id"] is not None
            or versions[0]["version_label"] != source["initial_version_label"]
            or versions[0]["extension"] != "doc" or versions[0]["filename"] != original.name
            or versions[0]["sha256"] != digest):
        raise ValueError(f"Prepared DOC does not have its unmodified initial version: {name}")

    edits = source["rejected_edits"]
    required = {"outside_controls", "cross_field"} if "form" in name else {"outside_controls"}
    if edits.keys() != required:
        raise ValueError(f"Missing prepared rejection inputs: {name}")
    exported = output / original.name
    view = {"op": "view", "params": {"doc": doc, "ids": [base]}}
    requests = [view]
    for body in edits.values():
        requests.append({"op": "doc_body_save", "params": {"doc": doc, "branch": source["branch"],
                                                          "base": base, "body": body}})
    requests.extend((view, {"op": "save", "params": {"doc": doc, "version": base, "format": "doc",
                                                      "path": str(exported), "overwrite": False}}))
    replies = bridge_requests(executable, job, env, requests)
    after = snapshot(database, source)
    read_only = all(isinstance(reply.get("result"), dict) and reply["result"].get("doc_body_editable") is False
                    and reply["result"].get("doc_body") == source["expected_body"]
                    for reply in (replies[0], replies[-2]))
    rejected = all(reply == {"error": expected_error} for reply in replies[1:-2])
    exported_data = exported.read_bytes() if exported.is_file() else None
    binary_unchanged = exported_data == data == original.read_bytes()
    passed = read_only and rejected and before == after and binary_unchanged and "error" not in replies[-1]
    return {"status": "passed" if passed else "failed", "document_id": doc, "expected_error": expected_error,
            "requests": requests, "replies": replies, "read_only": read_only, "saves_rejected": rejected,
            "before": before, "after": after, "input_sha256": digest, "binary_unchanged": binary_unchanged,
            "export": exported.relative_to(job).as_posix(),
            "exported_sha256": sha256(exported_data).hexdigest() if exported_data is not None else None}


def run(job, request_path, case_id):
    request, candidate = read_request(job_path(job, request_path))
    _, _, doc_cases, _ = select_cases(requested_cases(request))
    if case_id != EXCLUDED or case_id not in doc_cases:
        raise ValueError(f"The request does not select the DOC exclusion case: {case_id}")
    receipt = json.loads(job_path(job, "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))
    case = receipt["cases"].get(case_id, {})
    if (receipt["candidate"] != candidate or receipt["status"] != "prepared"
            or case.get("runner") != EXCLUDED_RUNNER or receipt["launch_env"].get(ENV) != "1"):
        raise ValueError("The DOC exclusion runner requires the matching preparation receipt and launch opt-in")
    database = scratch_database(job, receipt["database"])
    contents = Path("GitDoc VM QA.app/Contents")
    executable = job_path(job, contents / "MacOS/gitdoc-desktop")
    engine = contents / "Resources/app"
    output = Path(mkdtemp(prefix="doc-excluded-", dir=job_path(job, "evidence")))
    trace = output / "render.jsonl"
    env = {key: value for key, value in os.environ.items() if key not in ("DOCVERS_ROOT", "DOCVERS_PYTHON")}
    env.update({"DOCVERS_DB": str(database), ENV: "1", "GITDOC_RENDER_TRACE": str(trace)})

    evidence = {"candidate": candidate, "case_id": case_id, "status": "blocked", "database": receipt["database"],
                "trace": trace.relative_to(job).as_posix(), "sources": {}}
    evidence_path = job_path(job, EVIDENCE)
    stage = "locate-candidate-bridge"
    try:
        for path in (engine / "PACKAGED", engine / "desktop/bridge.py", contents / "Resources/python/bin/python3"):
            if not job_path(job, path).is_file():
                raise ValueError(f"Missing staged candidate runtime file: {path}")
        with executable.open("rb") as binary:
            evidence["desktop_sha256"] = file_digest(binary, "sha256").hexdigest()
        trace.touch(exist_ok=False)
        sources = case["sources"]
        for name in (*CONTROL_NAMES, SHARED_SECTOR):
            if name in sources:
                stage = f"exercise:{name}"
                evidence["sources"][name] = exercise(job, output, database, executable, env, name, sources[name],
                                                     case["expected_save_error"])
        stage = "read-render-trace"
        events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        converter_calls = sum(event["name"] == "office_converter_called" for event in events)
        evidence["converter_calls"] = converter_calls
        opened = [event["version_id"] for event in events if event["name"] == "doc_body_opened"]
        expected_opens = [sources[name]["initial_version_id"] for name in evidence["sources"] for _ in range(2)]
        if converter_calls != case["expected_converter_calls"] or any(
            item["status"] == "failed" for item in evidence["sources"].values()
        ):
            evidence["status"] = "failed"
        elif opened != expected_opens:
            evidence.update(stage=stage, error="Missing DOC open and reopen events", opened_versions=opened)
        elif case["status"] == "prepared" and set(evidence["sources"]) == {*CONTROL_NAMES, SHARED_SECTOR}:
            evidence["status"] = "passed"
        else:
            evidence["preflight"] = case.get("preflight")
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        evidence.update(stage=stage, error=str(error))
    write_receipt(evidence_path, evidence)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("case_id")
    args = parser.parse_args()
    evidence = run(args.job_dir.resolve(strict=True), args.request, args.case_id)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return int(evidence["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
