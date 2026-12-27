"""Read a prepared fallback case before and after editing in the guest app.

Usage: python -B qa/vm/ppt_state.py JOB_DIR PRODUCT_QA_REQUEST_JSON CASE_ID
       [--original-export JOB_RELATIVE_PPT_PATH]
Capture stdout for each observation. The probe opens the receipt's scratch DB
read-only and reads binary PPT slides without invoking LibreOffice.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from prepare import ROOT, job_path, read_request, requested_cases, scratch_database


def read_state(job, request, case_id, original_export=None):
    request, candidate = read_request(request)
    selected = requested_cases(request)
    receipt_path = job_path(job, "evidence/prepared-fixtures.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if receipt["candidate"] != candidate or receipt["status"] != "prepared":
        raise ValueError("The prepared fixture receipt does not match the requested candidate")
    case = receipt["cases"].get(case_id, {})
    if ((selected is not None and case_id not in selected) or case.get("status") != "prepared"
            or case.get("state_probe", {}).get("case_id") != case_id):
        raise ValueError(f"No prepared fallback input for the requested case: {case_id}")

    database = scratch_database(job, receipt["database"])
    if not database.is_file():
        raise ValueError(f"The prepared scratch DB is missing: {receipt['database']}")
    source = case["source"]
    input_path = job_path(job, source["path"])

    # The product store captures DOCVERS_DB on import.
    os.environ["DOCVERS_DB"] = str(database)
    sys.path.insert(0, str(ROOT))
    import store
    from legacy_slides import read_slides, slide_view

    if store.DATABASE != database:
        raise ValueError("The product store must use the prepared scratch DB")
    doc_id, base_id = source["document_id"], source["initial_version_id"]
    with store.database(readonly=True) as db:
        document = store.find_document(db, doc_id)
        if document is None or document["title"] != source["title"]:
            raise ValueError(f"The prepared document is missing: {source['title']}")
        branch = store.find_branch(db, doc_id, source["branch"])
        if branch is None:
            raise ValueError(f"The prepared branch is missing: {source['branch']}")
        fields = "id, version_label, extension, filename, base_id, content"
        original = store.find_version(db, doc_id, base_id, fields)
        head = store.find_version(db, doc_id, branch["head_id"], fields)
        if original is None or head is None or original["filename"] != input_path.name:
            raise ValueError("The prepared base version or branch HEAD is missing")
        versions = db.execute("SELECT id, version_label, status FROM versions WHERE document_id = ? "
                              "ORDER BY number", (doc_id,)).fetchall()

    head = dict(head)
    content = head.pop("content")
    slides = read_slides(content) if head["extension"] == "ppt" else None
    head.update(sha256=sha256(content).hexdigest(), slides=slide_view([slides])[0][0] if slides else None)
    original_hashes = {
        "id": base_id,
        "expected_sha256": source["sha256"],
        "stored_sha256": sha256(original["content"]).hexdigest(),
        "input_sha256": sha256(input_path.read_bytes()).hexdigest() if input_path.is_file() else None,
    }
    if original_export is not None:
        exported = job_path(job, original_export)
        original_hashes["exported_sha256"] = sha256(exported.read_bytes()).hexdigest()
    return {
        "candidate": candidate,
        "case_id": case_id,
        "database": receipt["database"],
        "document_id": doc_id,
        "branch": source["branch"],
        "versions": [dict(version) for version in versions],
        "head": head,
        "original": original_hashes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("case_id")
    parser.add_argument("--original-export", type=Path)
    args = parser.parse_args()
    print(json.dumps(read_state(args.job_dir.resolve(strict=True), args.request, args.case_id, args.original_export),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
