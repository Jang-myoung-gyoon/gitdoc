"""Reconcile safe, missed transitions on existing GitDoc execution threads."""

from collections import Counter
from contextlib import suppress
import re
from urllib.parse import urlencode

from httpx import HTTPError, HTTPStatusError

from gitdoc_dev_graph import github_release as github
from gitdoc_dev_graph import handoff
from gitdoc_dev_graph.pr_followups import blocked_operations
from gitdoc_dev_graph.supervision import connect
from gitdoc_dev_graph.worktree import git


GRAPH = "gitdoc_workflow"
RETRY_NODES = {"github_merge", "github_release", "verify_feature", "verify_candidate"}
RETRYABLE = ("IncompleteRead(", "ConnectionResetError(", "RemoteDisconnected(",
             "RemoteProtocolError(", "ReadTimeout(", "ConnectTimeout(")
ATTEMPTS = 2


def leaves(state):
    for task in state.get("tasks", ()):
        nested = task.get("state")
        if isinstance(nested, dict) and nested.get("tasks"):
            yield from leaves(nested)
        else:
            yield task


def retryable_checkpoint(state):
    tasks = list(leaves(state))
    failed = [task for task in tasks if task.get("error")]
    return (len(failed) == 1 and not any(task.get("interrupts") for task in tasks)
            and failed[0].get("name") in RETRY_NODES
            and str(failed[0]["error"]).startswith(RETRYABLE))


def passed_main_wait(state, github_client, cache):
    for task in state.get("tasks", ()):
        nested = task.get("state")
        if task.get("name") != "Release Preparation" or not isinstance(nested, dict):
            continue
        if "github_merge_gate" not in nested.get("next", ()):
            continue
        receipt = nested.get("values", {}).get("github_merge", {})
        sha = receipt.get("merge_sha", "")
        if receipt.get("phase") != "wait_main" or not github.SHA.fullmatch(sha):
            continue
        if sha not in cache:
            verdict, runs = github.required_runs(github_client, sha, "push", github.REQUIRED, branch="main")
            cache[sha] = bool(verdict == "passed" and github.compare(github_client, sha, "main")) and (
                sha + ":" + ",".join(f"{r['id']}/{r.get('run_attempt')}" for r in runs.values()))
        return cache[sha]
    return None


def changed(root, base, head):
    return set(filter(None, git(root, "diff", "--no-renames", "--name-only", "-z", base, head).stdout.split("\0")))


def legacy_action(root, state, main, pr_paths, peers):
    sha, base, _ = handoff.candidate(state)
    if handoff.ancestor(root, sha, main):
        return "already_in_main"
    if not (handoff.ancestor(root, base, main) and handoff.ancestor(root, base, sha)):
        return "legacy_review"
    if (re.search(r"\bPR\s*#\d+|/pull/\d+|릴리스\s*(묶음|준비|패키징)|"
                  r"\brelease\s+(batch|preparation|readiness|packag)", state.get("task", ""), flags=re.I)
            or "docs/release-readiness.md" in peers[sha]):
        return "legacy_review"
    paths = peers[sha]
    if not paths:
        return "already_in_main"
    competing = paths & (pr_paths | changed(root, base, main))
    if competing or any(paths & other for head, other in peers.items() if head != sha):
        return "legacy_overlap"
    return "legacy_handoff"


def open_pr_paths(client):
    combined = set()
    for pull in github.pull_requests(client, state="open"):
        info = client.call(f"/pulls/{pull['number']}")
        if info.get("changed_files", 3001) > 3000:
            raise ValueError("Open PR scope could not be fully verified.")
        files = []
        for page in range(1, 31):
            rows = client.call(f"/pulls/{pull['number']}/files?" + urlencode({"page": page, "per_page": 100}))
            files.extend(rows)
            if len(rows) < 100:
                break
        if len(files) != info["changed_files"]:
            raise ValueError("Open PR diff changed during recovery.")
        combined.update(r["filename"] for r in files)
        combined.update(r["previous_filename"] for r in files if r.get("previous_filename"))
        if client.call(f"/pulls/{pull['number']}")["head"]["sha"] != info["head"]["sha"]:
            raise ValueError("Open PR head changed during recovery.")
    return combined


def threads(client, status):
    for offset in range(0, 1000, 100):
        rows = client.threads.search(status=status, limit=100, offset=offset)
        yield from (row for row in rows if (row.get("metadata") or {}).get("graph_id") == GRAPH)
        if len(rows) < 100:
            return


def resume(client, thread, receipt, *, command=None, checkpoint=None, preview=False):
    runs = client.runs.list(thread, limit=100)
    if not runs or any(r["status"] in {"running", "pending"} for r in runs):
        return "not_ready"
    if not command and (runs[0]["status"] != "error" or runs[0].get("run_id") != receipt):
        return "not_ready"
    if command:
        current = client.threads.get_state(thread)
        if not checkpoint or current.get("checkpoint") != checkpoint or not current.get("next"):
            return "not_ready"
    prior = [(r.get("metadata") or {}).get("gitdoc_recovery_of") for r in runs]
    if receipt in prior or sum(bool(item) for item in prior) >= ATTEMPTS:
        return "already_attempted"
    if preview:
        return "would_resume"
    args = {"command": command} if command else {"input": None}
    try:
        client.runs.create(thread, runs[0]["assistant_id"], multitask_strategy="reject",
                           metadata={"gitdoc_recovery_of": receipt}, **args)
    except HTTPStatusError as error:
        if error.response.status_code != 409:
            raise
        return "not_ready"
    return "resumed"


def inspect_source(source, github_client, cache, *, preview, delivery=None, root=None):
    candidates = []
    summary = Counter()
    with connect(source) as client:
        for status in ("error", "interrupted"):
            for row in threads(client, status):
                thread = row["thread_id"]
                state = client.threads.get_state(thread, subgraphs=True)
                if status == "error" and retryable_checkpoint(state):
                    runs = client.runs.list(thread, limit=1)
                    if runs and runs[0]["status"] == "error":
                        summary[resume(client, thread, runs[0]["run_id"], preview=preview)] += 1
                elif status == "interrupted":
                    signal = passed_main_wait(state, github_client, cache)
                    if signal:
                        result = resume(client, thread, signal, command={"resume": {"action": "refresh"}},
                                        checkpoint=state.get("checkpoint"), preview=preview)
                        summary[result] += 1
                    else:
                        summary["other_interrupts"] += 1
                        if delivery and source == delivery:
                            for action, evidence in blocked_operations(
                                    root, delivery, github_client, source, state, preview=preview):
                                if action == "repin":
                                    result = resume(client, thread, evidence,
                                                    command={"resume": {"action": "refresh"}},
                                                    checkpoint=state.get("checkpoint"), preview=preview)
                                    summary["repin_" + result] += 1
                                elif action == "repair":
                                    summary["repair_preview" if preview else "repair_queued"] += 1
                else:
                    summary["non_retryable"] += 1
        for row in threads(client, "idle"):
            state = row.get("values") or {}
            if state.get("status") != handoff.READY or state.get("handoff_ready") or state.get("handoff_pr"):
                continue
            with suppress(ValueError, TypeError, KeyError):
                handoff.candidate(state)
                candidates.append((source, row["thread_id"], state))
    return summary, candidates


def reconcile(root, url, sources, *, preview=False, legacy=False):
    github_client = github.owner_client(root)
    cache, totals, candidates = {}, Counter(), []
    for source in sorted(sources | {url}):
        try:
            summary, old = inspect_source(source, github_client, cache, preview=preview, delivery=url, root=root)
            totals.update(summary)
            candidates.extend(old)
        except (HTTPError, OSError, ValueError, KeyError, github.ReleaseError):
            totals["source_unavailable"] += 1
    if not legacy or not candidates:
        return dict(totals | Counter({"legacy_candidates": len(candidates)}))

    main = github_client.call("/branches/main")["commit"]["sha"]
    if not github.SHA.fullmatch(main) or git(root, "cat-file", "-e", main, check=False).returncode:
        return dict(totals | Counter({"legacy_main_unavailable": len(candidates)}))
    known, peers = [], {}
    for source, thread, state in candidates:
        sha, base, _ = handoff.candidate(state)
        try:
            peers[sha] = changed(root, base, sha)
        except ValueError:
            totals["legacy_objects_unavailable"] += 1
        else:
            known.append((source, thread, state))
    scopes = open_pr_paths(github_client)
    submitted = set()
    with connect(url) as delivery:
        for source, thread, state in known:
            action = legacy_action(root, state, main, scopes, peers)
            totals[action] += 1
            sha = state["candidate"]
            if action == "legacy_handoff" and not preview and sha not in submitted:
                handoff.enqueue(delivery, source, thread, sha, retry=True)
                submitted.add(sha)
    return dict(totals)
