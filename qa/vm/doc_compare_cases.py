"""Inputs and desktop actions for the two remaining DOC comparison VM cases."""

from hashlib import sha256

from word97_fixture import synthetic_doc

MAIN, TARGET = "main", "qa-target"
LABELS = ("v1.0.0", "v1.0.1")
REPEATED = ("공통 문단",) * 201
SINGLE_CHANGE = (*REPEATED[:100], "검토 완료", *REPEATED[101:])
SHORT_BODY = ("시작", "검토 중", "끝")

CASES = {
    "compare.doc-body.native.repeated-paragraph": {
        "title": "QA DOC comparison - repeated paragraph",
        "inputs": ((REPEATED, False), (SINGLE_CHANGE, False)),
        "expected_diff_lines": [
            "@@ -99,5 +99,5 @@", " 공통 문단", " 공통 문단", "-공통 문단", "+검토 완료", " 공통 문단", " 공통 문단",
        ],
        "expected_faults": [],
    },
    "compare.doc-body.native.damaged-target": {
        "title": "QA DOC comparison - damaged target v1.0.1",
        "inputs": ((SHORT_BODY, False), (SHORT_BODY, True)),
        "expected_diff_lines": [],
        "expected_faults": ["비교본 · v1.0.1 · 이 바이너리 DOC의 본문을 읽을 수 없습니다."],
    },
}


def stage_fixture(job, path, paragraphs, damaged):
    data = synthetic_doc(paragraphs, damaged=damaged)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as output:
            output.write(data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError(f"Existing synthetic DOC differs: {path}")
    digest = sha256(data).hexdigest()
    # Raw uploads preserve the broken piece table and avoid converter-based extraction.
    upload = (path.name, "doc", len(data), digest, "", "", data)
    return upload, {"path": path.relative_to(job).as_posix(), "sha256": digest, "size": len(data)}


def seed_pair(store, db, title, uploads):
    from gitdoc.application.use_cases import branches, revisions

    repo = store.SQLiteRevisions(db)
    matches = db.execute("SELECT id FROM documents WHERE title = ?", (title,)).fetchall()
    if len(matches) > 1:
        raise ValueError(f"Duplicate synthetic document: {title}")
    if matches:
        document = matches[0]["id"]
    else:
        document, base = revisions.register_initial(repo, title, uploads[0])
        branches.create_branch(repo, document, TARGET, base)
        revisions.append(repo, repo.branch(document, TARGET), uploads[1], "Synthetic DOC comparison")

    heads = [repo.branch(document, branch) for branch in (MAIN, TARGET)]
    if any(head is None for head in heads):
        raise ValueError(f"Missing comparison branch for {title}")
    ids = [head["head_id"] for head in heads]
    parents = (None, ids[0])
    for branch, version, label, parent, upload in zip((MAIN, TARGET), ids, LABELS, parents, uploads, strict=True):
        record = repo.version(document, version, content=True)
        fields = ("branch_name", "version_label", "base_id", "extension", "status", "filename", "sha256", "content")
        expected = (branch, label, parent, "doc", "approved", upload[0], upload[3], upload[-1])
        if record is None or tuple(record[field] for field in fields) != expected:
            raise ValueError(f"Unexpected stored DOC version for {title} {branch} {label}")
    return document, ids


def prepare_cases(store, job, job_path, selected):
    store.initialize()
    evidence = {}
    with store.database(write=True) as db:
        for case_id in selected:
            case = CASES[case_id]
            name = case_id.rsplit(".", 1)[-1]
            fixtures = []
            for side, (paragraphs, damaged) in zip(("base", "target"), case["inputs"], strict=True):
                path = job_path(job, f"inputs/doc-body-comparison/{name}-{side}.doc")
                fixtures.append(stage_fixture(job, path, paragraphs, damaged))
            uploads, sources = zip(*fixtures, strict=True)
            title = case["title"]
            document, ids = seed_pair(store, db, title, uploads)
            evidence[case_id] = {
                "case_id": case_id,
                "title": title,
                "document_id": document,
                "branch": TARGET,
                "baseline": f"{MAIN} {LABELS[0]}",
                "target": f"{TARGET} {LABELS[1]}",
                "versions": [dict(source, version_id=version, version_label=label, branch=branch)
                             for source, version, label, branch in zip(sources, ids, LABELS, (MAIN, TARGET), strict=True)],
                "comparison_request": {"op": "view", "params": {"doc": document, "ids": ids, "mode": "auto"}},
                "actions": [
                    f"Confirm the workspace label in 문서함. Open {title} and switch to {TARGET}.",
                    f"Select {LABELS[1]} in history and {LABELS[0]} in 기준 버전.",
                    "Let the single-version preview settle. Click 두 버전 비교 and capture the body comparison with the two labels visible.",
                    "Match the visible diff and errors to this case's expectations and check that 추출 텍스트 차이가 없습니다. is absent.",
                    "Use the candidate's prior bridge evidence for original preservation and converter calls.",
                ],
                "expected_diff_lines": case["expected_diff_lines"],
                "expected_faults": case["expected_faults"],
                "expected_no_changes_notice": False,
                "expected_converter_calls": 0,
                "screenshot": f"{name}.png",
            }
    return evidence
