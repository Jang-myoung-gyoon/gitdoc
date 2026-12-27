"""Assert the same revision port observations with either storage backend."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import gitdoc_src  # noqa: F401
from gitdoc.application.use_cases.branches import create_branch
from gitdoc.application.use_cases.history import compare_versions, read_content, read_history
from gitdoc.application.use_cases.revisions import propose, register_initial, review
from gitdoc.domain.revisions import STALE_PROPOSAL, VersionNumber

CONTRACT = Path(__file__).with_name("sqlite-v1.json")
CLOCK = "2026-01-02 03:04:05"


def load_contract():
    spec = json.loads(CONTRACT.read_text(encoding="utf-8"))
    if spec["version"] != 1 or set(spec["cases"]) != set(CASES):
        raise ValueError("Unsupported SQLite revision contract")
    for name, expected in spec["input_sha256"].items():
        if hashlib.sha256(spec[name].encode()).hexdigest() != expected:
            raise ValueError(f"SQLite contract input changed: {name}")
    return spec


def upload(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return "synthetic.csv", "csv", len(data), hashlib.sha256(data).hexdigest(), "", data.decode(), data


def state(repo, backend):
    return {"branch_head": repo.branch(1, "MAIN")["head_id"], **backend.inspect(repo, 1)}


def inspect(backend):
    with backend.transaction() as repo:
        return state(repo, backend)


def review_commit(backend, spec):
    draft = propose(backend.transaction, 1, "main", 1, upload(spec["updated"]), "change")
    before = inspect(backend)
    review(backend.transaction, lambda: CLOCK, 1, draft, "approve", 1, " checked ")
    with backend.transaction() as repo:
        row = repo.version(1, draft, content=True)
        return {
            "before": before,
            "after": state(repo, backend),
            "version": [row[key] for key in ("number", "status", "review_note", "reviewed_at")]
                       + [row["content"].decode()],
        }


class InjectedFailure(RuntimeError):
    pass


def write_rollback(backend, spec):
    try:
        with backend.transaction(write=True) as repo:
            branch = repo.branch(1, "main")
            revision = repo.insert_version(
                branch, upload(spec["updated"]), VersionNumber(2, "v1.0.1", "patch", "contract"),
                "change", "approved", restored_from=None, merge_parent_id=None, page_edit=None,
            )
            repo.move_head(branch, revision)
            raise InjectedFailure("abort after head write")
    except InjectedFailure:
        return {"after": inspect(backend)}


def head_race(backend, spec):
    barrier = Barrier(2)

    def attempt(text):
        barrier.wait(timeout=10)
        try:
            return propose(backend.transaction, 1, "main", 1, upload(text), "race", use_workspace_policy=True)
        except ValueError as error:
            if str(error) != STALE_PROPOSAL:
                raise
            return "stale"

    payloads = [spec["updated"], spec["contender"]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, payloads))
    winner, = (index for index, result in enumerate(results) if isinstance(result, int))
    with backend.transaction() as repo:
        assert repo.version(1, results[winner], content=True)["content"] == payloads[winner].encode()
        return {"after": state(repo, backend), "errors": [result for result in results if isinstance(result, str)]}


def invalid_record(backend, spec, *, number=2, status="approved", parent=None):
    error = None
    try:
        with backend.transaction(write=True) as repo:
            repo.insert_version(repo.branch(1, "main"), upload(spec["updated"]),
                                VersionNumber(number, "v1.0.1", "patch", "contract"), "invalid", status,
                                restored_from=parent, merge_parent_id=None, page_edit=None)
    except backend.constraint_error as failure:
        error = backend.constraint_code(failure)
    return {"error": error, "after": inspect(backend)}


def history_and_lookup(backend, spec):
    approved = propose(backend.transaction, 1, "main", 1, upload(spec["updated"]), "change",
                       use_workspace_policy=True)
    propose(backend.transaction, 1, "main", approved, upload(spec["contender"]), "draft")
    with backend.transaction(write=True) as repo:
        create_branch(repo, 1, "draft", 1)
        main = repo.branch(1, "main")
        before, after = compare_versions(repo, 1, 1, approved)
        return {
            "history": [row["id"] for row in read_history(repo, main)],
            "second_page": [row["id"] for row in read_history(repo, main, 1, 1)],
            "original": read_content(repo, 1, 1).decode(),
            "missing": read_content(repo, 2, 1),
            "comparison": [before["extracted"], after["extracted"]],
            "branch_head": repo.branch(1, "draft")["head_id"],
            "main_head": main["head_id"],
        }


CASES = {
    "review_commit": review_commit, "write_rollback": write_rollback, "head_race": head_race,
    "invalid_status": lambda backend, spec: invalid_record(backend, spec, status="unknown"),
    "duplicate_number": lambda backend, spec: invalid_record(backend, spec, number=1),
    "missing_parent": lambda backend, spec: invalid_record(backend, spec, parent=999),
    "history_and_lookup": history_and_lookup,
}


def check_case(test, backend, spec, case):
    with backend.transaction(write=True) as repo:
        test.assertEqual(register_initial(repo, "Synthetic", upload(spec["original"])), (1, 1), case)
    observed = CASES[case](backend, spec)
    test.assertEqual(observed, spec["cases"][case], case)
    return observed
