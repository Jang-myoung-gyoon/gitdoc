"""GitDoc design, parallel implementation, independent verification and release rehearsal."""

import os
import sys
from functools import partial
from operator import or_
from pathlib import Path
from tempfile import gettempdir
from typing import Annotated, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from gitdoc_dev_graph.research import collect, request as research_request

from gitdoc_dev_graph.worktree import (
    PROFILES, ROLES, clean, codex_worker, commit_worker, git, rev, run_check, validate, worktree,
)


class WorkItem(TypedDict):
    role: str
    scope: str
    profile: str


class Request(TypedDict, total=False):
    task: str
    work_items: list[WorkItem]
    package_macos: bool
    design_research: list[dict]
    max_retries: int


class State(Request, total=False):
    root: str
    folder: str
    run: str
    base: str
    python: str
    backend: str
    status: str
    attempt: int
    retry_through: int
    active: list[str]
    feedback: str
    work_paths: Annotated[dict[str, str], or_]
    implementation: Annotated[dict[str, dict], or_]
    verified: Annotated[dict[str, dict], or_]
    checks: Annotated[dict[str, dict], or_]
    candidate: str
    candidate_path: str
    merge: dict
    deployment: dict
    research_origin: str
    research_queue: list[dict]
    evidence: Annotated[dict[str, list[dict]], or_]
    research_round: int


DEFAULT_MAX_RETRIES = 12
MAX_RETRIES = 30
GRAPH_RECURSION_LIMIT = 600


def design(state: Request):
    task = state.get("task", "").strip()
    items = state.get("work_items") or [{"role": "logic", "scope": task, "profile": "docs"}]
    roles = [item.get("role") for item in items]
    if (not task or len(task) > 4000 or not 1 <= len(items) <= len(ROLES)
            or any(role not in ROLES for role in roles) or len(roles) != len(set(roles))
            or any(item.get("profile") not in PROFILES or not item.get("scope", "").strip()
                   or len(item["scope"]) > 4000 for item in items)):
        raise ValueError("Enter a task and unique work items with a scope and a supported role/profile.")
    max_retries = state.get("max_retries", DEFAULT_MAX_RETRIES)
    if type(max_retries) is not int or not 0 <= max_retries <= MAX_RETRIES:
        raise ValueError(f"max_retries must be an integer from 0 to {MAX_RETRIES}.")
    initial_research = state.get("design_research", [])
    if len(initial_research) > 3:
        raise ValueError("Submit up to three initial design research requests.")
    pending = [{"role": "design", "request": research_request(item)} for item in initial_research]
    root = Path(os.environ.get("GITDOC_DEV_ROOT") or Path(__file__).resolve().parents[3]).resolve()
    if not (root / "docvers.py").is_file() or git(root, "rev-parse", "--show-toplevel").stdout.strip() != str(root):
        raise ValueError("Select a local GitDoc checkout.")
    has_main = not git(root, "show-ref", "--verify", "--quiet", "refs/remotes/origin/main", check=False).returncode
    run = uuid4().hex
    return {
        "status": "designed", "work_items": items, "root": str(root), "run": run,
        "folder": str(Path(gettempdir()).resolve() / f"gitdoc-graph-{run}"),
        "base": rev(root, "refs/remotes/origin/main" if has_main else "HEAD"),
        "python": os.environ.get("GITDOC_DEV_PYTHON") or str(root / (
            ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")),
        "backend": "codex" if os.environ.get("GITDOC_DEV_WORKERS") == "codex" else "manual",
        "attempt": 1, "max_retries": max_retries, "retry_through": 1 + max_retries,
        "active": roles, "feedback": "", "candidate": "",
        "research_origin": "design", "research_queue": pending, "research_round": 0,
    }


def research(state: State, researcher):
    evidence = {}
    for job in state["research_queue"]:
        role, query = job["role"], job["request"]
        receipts = evidence.setdefault(role, list(state.get("evidence", {}).get(role, [])))
        previous = next((entry for entry in receipts if entry["request"] == query and entry["passed"]), None)
        if previous is None:
            receipts.append({"request": query, **researcher(query, Path(state["root"]))})
    return {"evidence": evidence, "research_round": state["research_round"] + 1, "research_queue": []}


def design_review(state: State):
    answer = interrupt({"action": ["proceed", "research", "cancel"],
                        "instruction": "Review design evidence in state; proceed or submit another request."})
    if isinstance(answer, dict):
        action = answer.get("action")
        if action == "research":
            try:
                query = research_request(answer.get("request"))
            except ValueError:
                return {}
            return {"research_queue": [{"role": "design", "request": query}], "research_origin": "design"}
        if action == "proceed":
            return {"status": "design_approved"}
        if action == "cancel":
            return {"status": "cancelled"}
    return {}


def assign(state: State):
    return {"work_paths": {role: str(worktree(state, role, state["base"])) for role in state["active"]},
            "status": "implementing"}


def implementation_gate(state: State):
    if state["backend"] == "manual":
        answer = interrupt({"action": ["ready", "research", "cancel"], "roles": state["active"],
                            "instruction": "Commit each assignment before ready, or request evidence for a role."})
        if not isinstance(answer, dict):
            return {"status": "implementing"}
        action = answer.get("action")
        if action == "research" and answer.get("role") in state["active"]:
            try:
                query = research_request(answer.get("request"))
            except ValueError:
                return {"status": "implementing"}
            return {"status": "researching", "research_origin": "manual",
                    "research_queue": [{"role": answer["role"], "request": query}]}
        if action == "cancel":
            return {"status": "cancelled"}
        if action != "ready":
            return {"status": "implementing"}
    return {"status": "dispatch"}


def send_implementation(state: State):
    if state["status"] == "researching":
        return "research"
    if state["status"] == "cancelled":
        return END
    if state["status"] != "dispatch":
        return "implementation_gate"
    return [Send(f"implement_{item['role']}", {"state": state, "item": item})
            for item in state["work_items"] if item["role"] in state["active"]]


def implement(job, worker):
    state, item = job["state"], job["item"]
    role = item["role"]
    path = worktree(state, role, state["base"])
    answer = {"status": "ready"}
    if state["backend"] == "codex":
        evidence = state.get("evidence", {})
        answer = worker(path, item, state["task"], state["feedback"],
                        evidence.get("design", [])[-3:] + evidence.get(role, [])[-3:])
        if answer.get("status") == "ready":
            commit_worker(path, role)
    sha = rev(path)
    receipt = {"sha": sha, "passed": answer.get("status") == "ready" and sha != state["base"] and clean(path),
               "worktree": str(path)}
    if answer.get("status") == "research":
        try:
            receipt["research"] = research_request(answer.get("research"))
        except ValueError:
            pass
    return {"implementation": {role: receipt}}


def verification_dispatch(state: State):
    roles = [item["role"] for item in state["work_items"]]
    pending = [{"role": role, "request": state["implementation"][role]["research"]}
               for role in state["active"] if "research" in state["implementation"][role]]
    if pending and state["research_round"] < 4:
        return {"status": "researching", "active": [job["role"] for job in pending],
                "research_origin": "worker", "research_queue": pending}
    failed = [role for role in roles if not state["implementation"][role]["passed"]]
    if failed:
        return rework(state, failed, "Implementation must leave a clean, committed worktree.")
    needing_verification = [role for role in roles if
                            state.get("verified", {}).get(role, {}).get("sha") != state["implementation"][role]["sha"]
                            or not state.get("verified", {}).get(role, {}).get("passed")]
    return {"status": "verifying", "active": needing_verification}


def send_verification(state: State):
    if state["status"] == "researching":
        return "research"
    if state["status"] != "verifying":
        return "rework_gate"
    if not state["active"]:
        return "compose_candidate"
    return [Send("verify_feature", {"state": state, "item": item})
            for item in state["work_items"] if item["role"] in state["active"]]


def verify_feature(job):
    state, item = job["state"], job["item"]
    role = item["role"]
    sha = state["implementation"][role]["sha"]
    path = worktree(state, f"qa-{state['attempt']}-{role}", sha, detached=True)
    checks = validate(path, state["base"], item["profile"], state["python"])
    return {"verified": {role: {"sha": sha, "passed": all(check["passed"] for check in checks),
                                "checks": checks}}}


def rework(state: State, roles, feedback):
    retry_through = state.get("retry_through", 1 + state.get("max_retries", DEFAULT_MAX_RETRIES))
    return {"active": roles, "feedback": feedback, "candidate": "", "merge": {}, "deployment": {},
            "status": "blocked" if state["attempt"] >= retry_through else "rework"}


def rework_gate(state: State):
    if state["status"] == "blocked" or state["backend"] == "manual":
        answer = interrupt({"action": ["retry", "cancel"], "roles": state["active"],
                            "attempt": state["attempt"],
                            "instruction": "Review the latest feedback or approve another retry block."})
        if not isinstance(answer, dict) or answer.get("action") not in {"retry", "cancel"}:
            return {}
        if answer["action"] == "cancel":
            return {"status": "cancelled"}
    next_attempt = state["attempt"] + 1
    updates = {"attempt": next_attempt, "status": "retrying", "research_round": 0}
    if state["status"] == "blocked":
        updates["retry_through"] = next_attempt + state.get("max_retries", DEFAULT_MAX_RETRIES)
    return updates


def compose_candidate(state: State):
    roles = [item["role"] for item in state["work_items"]]
    failed = [role for role in roles if not state["verified"][role]["passed"]]
    if failed:
        failures = {role: [c["name"] for c in state["verified"][role]["checks"] if not c["passed"]]
                    for role in failed}
        return rework(state, failed, f"Independent feature verification failed: {failures}")
    path = worktree(state, f"candidate-{state['attempt']}", state["base"])
    for role in roles:
        sha = state["verified"][role]["sha"]
        if not git(path, "merge-base", "--is-ancestor", sha, "HEAD", check=False).returncode:
            continue
        result = git(path, "-c", "user.name=GitDoc Integration", "-c", "user.email=gitdoc-qa@example.invalid",
                     "merge", "--no-ff", "-m", f"Integrate verified {role} work", sha, check=False)
        if result.returncode:
            conflicts = git(path, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
            if not git(path, "rev-parse", "--verify", "MERGE_HEAD", check=False).returncode:
                git(path, "merge", "--abort")
            # Cross-role conflicts require coordinated changes on both sides.
            return rework(state, roles, f"Candidate merge failed when adding {role}. Conflicts: {conflicts}")
    if not clean(path):
        return rework(state, roles, "The integration worktree has uncommitted changes.")
    return {"status": "candidate", "candidate": rev(path), "candidate_path": str(path)}


def send_candidate_checks(state: State):
    if state["status"] != "candidate":
        return "rework_gate"
    profiles = sorted({item["profile"] for item in state["work_items"]})
    return [Send("verify_candidate", {"state": state, "profile": profile}) for profile in profiles]


def verify_candidate(job):
    state, profile = job["state"], job["profile"]
    path = worktree(state, f"integration-qa-{state['attempt']}-{profile}", state["candidate"], detached=True)
    checks = validate(path, state["base"], profile, state["python"])
    return {"checks": {f"{state['attempt']}:{profile}":
                       {"profile": profile, "sha": state["candidate"], "checks": checks}}}


def accept_candidate(state: State):
    prefix = f"{state['attempt']}:"
    failures = [receipt["profile"] for key, receipt in state["checks"].items()
                if key.startswith(prefix) and receipt["sha"] == state["candidate"]
                and any(not c["passed"] for c in receipt["checks"])]
    if failures:
        return rework(state, [i["role"] for i in state["work_items"] if i["profile"] in failures],
                      f"Integrated verification failed: {failures}")
    return {"status": "verified"}


def merger(state: State):
    sha = state["candidate"]
    source = Path(state["candidate_path"])
    heads = [receipt["sha"] for receipt in state["verified"].values()]
    verified = rev(source) == sha and clean(source) and all(
        not git(source, "merge-base", "--is-ancestor", head, sha, check=False).returncode for head in heads)
    if not verified:
        return {"merge": {"passed": False, "sha": sha, "detail": "The verified candidate moved."}}
    target = worktree(state, f"merge-{state['attempt']}", state["base"])
    if not clean(target):
        return {"merge": {"passed": False, "sha": sha, "detail": "The merge worktree has local changes."}}
    result = git(target, "merge", "--ff-only", sha, check=False)
    passed = not result.returncode and rev(target) == sha
    return {"merge": {"passed": passed, "sha": sha, "worktree": str(target),
                      "branch": git(target, "branch", "--show-current").stdout.strip(),
                      "detail": f"Local fast-forward exited {result.returncode}."}}


def deployment(state: State, package_runner):
    sha = state["candidate"]
    path = worktree(state, f"release-{state['attempt']}", sha, detached=True)
    checks = [run_check(path, "Release workflow present", ["git", "cat-file", "-e",
                                                          "HEAD:.github/workflows/release.yml"])]
    if state.get("package_macos"):
        package = package_runner(path)
        checks.extend(package if isinstance(package, list) else [package])
    return {"deployment": {"sha": sha, "checks": checks,
                           "passed": all(check["passed"] for check in checks),
                           "package_requested": state.get("package_macos", False)}}


def macos_package(path):
    if sys.platform != "darwin":
        return {"name": "macOS app bundle", "passed": False, "detail": "Requires macOS."}
    package = run_check(path, "Build local macOS DMG", ["sh", "packaging/macos.sh"])
    if not package["passed"]:
        return [package]
    bundle = path / "dist/macos/GitDoc.app"
    resources = bundle / "Contents/Resources"
    smoke = run_check(path, "Packaged macOS smoke test",
                      [str(resources / "python/bin/python3"), "-B", "packaging/smoke.py",
                       str(resources / "app"), str(bundle)])
    images = sorted(str(dmg) for dmg in (path / "dist").glob("GitDoc-*-macos-arm64.dmg"))
    if len(images) != 1:
        disk = {"name": "Disk image verification", "passed": False, "detail": "Expected one DMG."}
    else:
        disk = run_check(path, "Disk image verification", ["hdiutil", "verify", images[0]])
        if disk["passed"]:
            disk["artifact"] = images[0]
    return [package, smoke, disk]


def release_gate(state: State):
    sha = state["candidate"]
    if not all(receipt.get("passed") and receipt.get("sha") == sha
               for receipt in (state["merge"], state["deployment"])):
        roles = [item["role"] for item in state["work_items"]]
        failed = [f"{c['name']}: {c['detail']}" for c in state["deployment"]["checks"] if not c["passed"]]
        if not state["merge"]["passed"]:
            failed.append(state["merge"]["detail"])
        return rework(state, roles, f"Merge/deployment preparation failed: {failed}")
    answer = interrupt({
        "action": ["approve", "revise", "cancel"], "candidate": sha,
        "instruction": "Approve the local handoff. GitHub publication uses the repository release process."
    })
    if isinstance(answer, dict):
        if answer.get("action") == "approve":
            return {"status": "ready_for_release_handoff"}
        if answer.get("action") == "cancel":
            return {"status": "cancelled"}
        if answer.get("action") == "revise" and isinstance(answer.get("note"), str) and answer["note"].strip():
            return rework(state, [item["role"] for item in state["work_items"]], answer["note"].strip()[:4000])
    return {"status": "verified"}


def build_graph(checkpointer=None, *, worker=codex_worker, package_runner=macos_package, researcher=collect):
    graph = StateGraph(State, input_schema=Request)
    nodes = {
        "design": design, "design_review": design_review,
        "research": partial(research, researcher=researcher),
        "assign_worktrees": assign, "implementation_gate": implementation_gate,
        "verification_dispatch": verification_dispatch, "verify_feature": verify_feature,
        "compose_candidate": compose_candidate, "verify_candidate": verify_candidate,
        "accept_candidate": accept_candidate, "merger": merger,
        "deployment": partial(deployment, package_runner=package_runner),
        "release_gate": release_gate, "rework_gate": rework_gate,
        **{f"implement_{role}": partial(implement, worker=worker) for role in ROLES},
    }
    for name, node in nodes.items():
        graph.add_node(name, node)
    graph.add_edge(START, "design")
    graph.add_conditional_edges("design", lambda state: "research" if state["research_queue"]
                                else "assign_worktrees", ["research", "assign_worktrees"])
    graph.add_conditional_edges("design_review", lambda state: "research" if state["research_queue"]
                                else "assign_worktrees" if state["status"] == "design_approved"
                                else END if state["status"] == "cancelled" else "design_review",
                                ["research", "assign_worktrees", "design_review", END])
    graph.add_conditional_edges("research", lambda state: "design_review" if state["research_origin"] == "design"
                                else "implementation_gate", ["design_review", "implementation_gate"])
    graph.add_edge("assign_worktrees", "implementation_gate")
    graph.add_conditional_edges("implementation_gate", send_implementation,
                                [*(f"implement_{role}" for role in ROLES), "implementation_gate", "research", END])
    for role in ROLES:
        graph.add_edge(f"implement_{role}", "verification_dispatch")
    graph.add_conditional_edges("verification_dispatch", send_verification, ["verify_feature", "compose_candidate", "research", "rework_gate"])
    graph.add_edge("verify_feature", "compose_candidate")
    graph.add_conditional_edges("compose_candidate", send_candidate_checks, ["verify_candidate", "rework_gate"])
    graph.add_edge("verify_candidate", "accept_candidate")
    graph.add_conditional_edges("accept_candidate",
                                lambda state: ["merger", "deployment"] if state["status"] == "verified"
                                else "rework_gate", ["merger", "deployment", "rework_gate"])
    graph.add_edge(["merger", "deployment"], "release_gate")
    graph.add_conditional_edges("release_gate", lambda state: (
        "rework_gate" if state["status"] in {"rework", "blocked"}
        else "release_gate" if state["status"] == "verified" else END),
        ["rework_gate", "release_gate", END])
    graph.add_conditional_edges("rework_gate", lambda state: (
        END if state["status"] == "cancelled" else "assign_worktrees"
        if state["status"] == "retrying" else "rework_gate"), ["assign_worktrees", "rework_gate", END])
    return graph.compile(checkpointer=checkpointer, name="gitdoc_development").with_config(
        {"recursion_limit": GRAPH_RECURSION_LIMIT}
    )


graph = build_graph()
