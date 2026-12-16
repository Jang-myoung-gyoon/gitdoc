"""Exercise the desktop bridge's binary PPT fallback output guard in the guest.

Usage: python -B qa/vm/ppt_output_guard.py JOB_DIR PRODUCT_QA_REQUEST_JSON CASE_ID
Capture stdout as case evidence. Each variant uses its own document in the
prepared scratch database. The presentation converter consumes staged fixtures.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from prepare import PPT_OUTPUT_GUARD, ROOT, job_path, read_request, requested_cases, scratch_database


def read_fixture(job, fixture):
    path = job_path(job, fixture["path"])
    data = path.read_bytes()
    if sha256(data).hexdigest() != fixture["sha256"]:
        raise ValueError(f"Synthetic fixture does not match the receipt: {fixture['path']}")
    return path, data


def snapshot(source, original_path):
    import store

    doc = source["document_id"]
    with store.database(readonly=True) as db:
        document = store.find_document(db, doc)
        branch = store.find_branch(db, doc, source["branch"])
        original = store.find_version(db, doc, source["initial_version_id"], "content")
        if document is None or document["title"] != source["title"] or branch is None or original is None:
            raise ValueError(f"Missing scratch document, branch or original: {source['title']}")
        history = db.execute(
            "SELECT id, base_id, version_label, status, sha256 FROM versions WHERE document_id = ? ORDER BY number",
            (doc,),
        ).fetchall()
    return {"head_id": branch["head_id"], "versions": [dict(row) for row in history],
            "stored_sha256": sha256(original["content"]).hexdigest(),
            "input_sha256": sha256(original_path.read_bytes()).hexdigest()}


def exercise(job, name, variant, working_copy, expected_calls):
    from desktop import bridge
    from editing import editable_office_blocks
    from gitdoc.adapters.documents.conversion import CONVERSION_ENGINES

    source, action = variant["source"], variant["action"]
    original_path, original = read_fixture(job, source)
    _, output = read_fixture(job, variant["output"])
    before = snapshot(source, original_path)
    base = source["initial_version_id"]
    if (before["head_id"] != base or len(before["versions"]) != source["initial_version_count"]
            or before["stored_sha256"] != source["sha256"]):
        raise ValueError(f"Unexpected starting version state: {source['title']}")

    working_blocks = editable_office_blocks("pptx", working_copy)
    anchor = action["before"]
    matches = [index for index, block in enumerate(working_blocks)
               if (block["section"], block["text"]) == (anchor["section"], anchor["text"])]
    if len(matches) != 1:
        raise ValueError(f"Expected one working-copy edit target: {source['title']}")
    working_blocks[matches[0]] = dict(working_blocks[matches[0]], text=action["changes"][0]["text"])
    expected_text = [(block["section"], block["text"]) for block in working_blocks]
    calls = []

    def supply_fixture(path, destination, *, recalculate_xlsx):
        route = (path.suffix, destination.suffix)
        data = path.read_bytes()
        if route == (".ppt", ".pptx") and not calls and data == original:
            result = working_copy
        elif route == (".pptx", ".ppt") and len(calls) == 1:
            blocks = editable_office_blocks("pptx", data)
            if [(block["section"], block["text"]) for block in blocks] != expected_text:
                raise AssertionError(f"{name}: the exported working copy differs from the requested edit")
            result = output
        else:
            raise AssertionError(f"{name}: unexpected conversion request {route}")
        destination.write_bytes(result)
        calls.append({"source": route[0], "target": route[1], "input_sha256": sha256(data).hexdigest(),
                      "output_sha256": sha256(result).hexdigest()})

    saved, message, cause = None, None, None
    with patch.dict(CONVERSION_ENGINES, {"presentation": supply_fixture}):
        try:
            saved = bridge.edit(source["document_id"], source["branch"], base, action, "QA PPT fallback output guard")
        except ValueError as error:
            message = str(error)
            if error.__cause__ is not None:
                cause = str(error.__cause__)

    after = snapshot(source, original_path)
    expected_cause = "macro project or encryption" if name == "unsupported-vba-marker" else None
    rejected = (message is not None and message.startswith("PPT 변환 저장본의 슬라이드와 편집값")
                and cause == expected_cause)
    return {"status": "passed" if rejected and len(calls) == expected_calls and before == after else "failed",
            "document_id": source["document_id"], "action": action, "output_fixture": variant["output"],
            "conversions": calls, "error": message, "cause": cause, "saved": saved, "before": before, "after": after}


def run(job, request_path, case_id):
    request, candidate = read_request(job_path(job, request_path))
    receipt = json.loads(job_path(job, "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))
    if receipt["candidate"] != candidate or receipt["status"] != "prepared":
        raise ValueError("The prepared fixture receipt does not match the requested candidate")
    case = receipt["cases"].get(case_id, {})
    if (case_id != PPT_OUTPUT_GUARD or case_id not in (requested_cases(request) or ())
            or case.get("status") != "prepared" or not case.get("variants")):
        raise ValueError(f"No prepared output guard fixtures for the requested case: {case_id}")

    database = scratch_database(job, receipt["database"])
    if not database.is_file():
        raise ValueError(f"The prepared scratch DB is missing: {receipt['database']}")
    os.environ["DOCVERS_DB"] = str(database)
    sys.path.insert(0, str(ROOT))
    import store
    from gitdoc.adapters.documents import legacy_ppt

    if store.DATABASE != database:
        raise ValueError("The product store must use the prepared scratch DB")
    _, working_copy = read_fixture(job, case["working_pptx"])
    with patch.dict(os.environ, {legacy_ppt.ENV: "1"}):
        variants = {name: exercise(job, name, variant, working_copy, case["expected_converter_calls"])
                    for name, variant in case["variants"].items()}
    passed = all(variant["status"] == "passed" for variant in variants.values())
    return {"candidate": candidate, "case_id": case_id, "status": "passed" if passed else "failed",
            "database": receipt["database"], "variants": variants}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("case_id")
    args = parser.parse_args()
    result = run(args.job_dir.resolve(strict=True), args.request.resolve(strict=True), args.case_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
