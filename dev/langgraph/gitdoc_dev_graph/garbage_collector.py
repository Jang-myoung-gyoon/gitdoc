"""Independent collection of verified, unused GitDoc development resources."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from subprocess import TimeoutExpired
from typing import TypedDict
from urllib.error import URLError
from uuid import NAMESPACE_URL, uuid5

from langgraph.graph import END, START, StateGraph

from gitdoc_dev_graph import github_release as github
from gitdoc_dev_graph.workflow import gitdoc_root, refresh_main
from gitdoc_dev_graph.worktree import cleanup_merged_worktrees, git, process_directories


GRAPH_ID = "gitdoc_garbage_collector"


class Request(TypedDict, total=False):
    expected_plan: str


class State(Request, total=False):
    status: str
    plan: dict
    result: dict


def protected_branches(client):
    keep = {n.strip() for n in os.environ.get("GITDOC_DEV_KEEP_BRANCHES", "").split(",") if n.strip()}
    for pull in github.pull_requests(client, state="open"):
        keep.update(ref["ref"] for ref in (pull["head"], pull["base"])
                    if (ref.get("repo") or {}).get("full_name") == github.REPO)
    for pull in github.pull_requests(client, state="closed", base="main"):
        if ((pull["head"].get("repo") or {}).get("full_name") == github.REPO
                and any(label["name"].casefold() == "keep-branch" for label in pull.get("labels", []))):
            keep.add(pull["head"]["ref"])
    for page in range(1, 21):
        releases = client.call(f"/releases?per_page=100&page={page}")
        for release in releases:
            if target := release.get("target_commitish"):
                keep.add(target.removeprefix("refs/heads/"))
        if len(releases) < 100:
            return keep
    raise github.ReleaseError("Could not verify the complete list of release branches.")


def checked_out_branches(root):
    return {line.removeprefix("branch refs/heads/")
            for line in git(root, "worktree", "list", "--porcelain").stdout.splitlines()
            if line.startswith("branch refs/heads/")}


def local_branches(root, main, keep):
    checked_out = checked_out_branches(root)
    records = git(root, "for-each-ref", f"--merged={main}",
                  "--format=%(refname:short) %(objectname)", "refs/heads/codex/").stdout
    result = {}
    for row in records.splitlines():
        name, sha = row.split()
        if (name not in keep and name not in checked_out and not name.startswith(("codex/release-", "codex/release/"))
                and github.SHA.fullmatch(sha)):
            result[name] = sha
    return result


def inventory(root, client, main, active):
    keep = protected_branches(client)
    remote = github.cleanup_remote_branches(root, client, main, dry_run=True, keep_branches=keep)
    keep.update(name for name, reason in remote["retained"].items() if reason == "branch moved or is protected")
    worktrees = cleanup_merged_worktrees(root, main, active_paths=active, dry_run=True,
                                         detached_checks=True, keep_branches=keep)
    targets = {"worktrees": worktrees["heads"], "local_branches": local_branches(root, main, keep),
               "remote_branches": remote["heads"]}
    raw = json.dumps({"main": main, "targets": targets}, sort_keys=True).encode()
    return {"id": hashlib.sha256(raw).hexdigest(), "main": main, "targets": targets,
            "retained": {"worktrees": worktrees["retained"], "remote_branches": remote["retained"]}}, keep


def collection_main(root, client):
    remote = client.call("/branches/main")["commit"]["sha"]
    if not github.SHA.fullmatch(remote):
        raise github.ReleaseError("Could not verify the GitHub main commit.")
    local = git(root, "rev-parse", "--verify", "refs/remotes/origin/main", check=False)
    if local.returncode == 0 and local.stdout.strip() == remote:
        return remote
    if refresh_main(root) != remote:
        raise github.ReleaseError("GitHub main changed while preparing the collection.")
    return remote


def collect_state(state):
    try:
        root = gitdoc_root()
        client = github.owner_client(root)
        main = collection_main(root, client)
        status, checks = github.required_runs(client, main, "push", github.REQUIRED, branch="main")
        if status != "passed":
            return {"status": "waiting_for_main_checks", "plan": {"main": main, "ci": status,
                    "checks": [check["html_url"] for check in checks.values()]}, "result": {}}
        active = process_directories()
        if active is None:
            raise github.ReleaseError("Could not identify active local worktrees.")
        active.add(Path(__file__).resolve().parents[3])
        plan, keep = inventory(root, client, main, active)
        approved = state.get("expected_plan")
        if not approved:
            return {"status": "preview", "plan": plan, "result": {}}
        if approved != plan["id"]:
            return {"status": "inventory_changed", "plan": plan, "result": {}}
        if os.environ.get("GITDOC_DEV_GC_WRITES") != "1":
            return {"status": "writes_disabled", "plan": plan, "result": {}}
        if main != client.call("/branches/main")["commit"]["sha"]:
            return {"status": "inventory_changed", "plan": plan, "result": {}}
        return {"status": "collected", "plan": plan,
                "result": apply_plan(root, client, main, active, keep, plan["targets"])}
    except (OSError, ValueError, KeyError, TypeError, TimeoutExpired, URLError, github.ReleaseError) as error:
        detail = str(error) if isinstance(error, github.ReleaseError) else "Could not verify collection state."
        return {"status": "blocked", "plan": {}, "result": {"detail": detail}}


def apply_plan(root, client, main, active, keep, targets):
    result = {"worktrees": cleanup_merged_worktrees(root, main, active_paths=active, detached_checks=True,
                                                   keep_branches=keep, approved=targets["worktrees"]),
              "local_branches": {"removed": [], "retained": {}}, "remote_branches": {}}
    current = local_branches(root, main, keep)
    for name, head in targets["local_branches"].items():
        if current.get(name) != head or name in checked_out_branches(root):
            result["local_branches"]["retained"][name] = "branch changed or is checked out"
            continue
        # Git checks linked-worktree ownership and verifies merge ancestry again against origin/main.
        deletion = git(root, "-c", f"branch.{name}.remote=origin", "-c", f"branch.{name}.merge=refs/heads/main",
                       "branch", "-d", "--", name, check=False)
        if deletion.returncode:
            result["local_branches"]["retained"][name] = "Git refused removal"
        else:
            result["local_branches"]["removed"].append(name)
    try:
        result["remote_branches"] = github.cleanup_remote_branches(
            root, client, main, keep_branches=keep, approved=targets["remote_branches"])
    except (OSError, ValueError, TimeoutExpired, URLError, github.ReleaseError):
        result["remote_branches"]["detail"] = "Remote cleanup stopped during verification."
    return result


def new_collection(client, plan, *, apply):
    thread_id = str(uuid5(NAMESPACE_URL, f"{GRAPH_ID}:{plan['id']}:{apply}"))
    client.threads.create(thread_id=thread_id, if_exists="do_nothing",
                          metadata={"title": "GitDoc 가비지 컬렉터", "gitdoc_queue": "maintenance"})
    if client.runs.list(thread_id, limit=1):
        return thread_id
    client.runs.create(thread_id, GRAPH_ID, input={"expected_plan": plan["id"]} if apply else {},
                       multitask_strategy="reject")
    return thread_id


def pulse(url, ledger, *, apply):
    import fcntl
    from langgraph_sdk import get_sync_client

    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = collect_state({})
        plan = state.get("plan", {})
        if state["status"] != "preview" or not any(plan["targets"].values()):
            return state | {"submitted": False}
        if ledger.exists() and ledger.read_text().strip() == f"{plan['id']}:{apply}":
            return {"status": "unchanged", "submitted": False}
        with get_sync_client(url=url) as client:
            thread = new_collection(client, plan, apply=apply)
        pending = ledger.with_suffix(".pending")
        pending.write_text(f"{plan['id']}:{apply}\n")
        pending.replace(ledger)
        return {"status": "submitted", "submitted": True, "thread": thread, "main": plan["main"]}


graph = StateGraph(State, input_schema=Request).add_node("collect", collect_state).add_edge(
    START, "collect").add_edge("collect", END).compile()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check or signal GitDoc's independent garbage collector.")
    parser.add_argument("--url", default="http://127.0.0.1:2047")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and args.ledger is None:
        parser.error("--apply requires --ledger and a write-enabled collector server.")
    print(json.dumps(pulse(args.url, args.ledger, apply=args.apply) if args.ledger else collect_state({}),
                     ensure_ascii=False, indent=2))
