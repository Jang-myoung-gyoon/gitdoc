"""GitDoc design, parallel implementation, independent verification and release rehearsal."""

from datetime import datetime, timezone
import os
import sys
from functools import partial
from operator import or_
from pathlib import Path
from tempfile import gettempdir
from time import time
from typing import Annotated, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from gitdoc_dev_graph.github_release import FeaturePR, ReleaseBatch, WEB
from gitdoc_dev_graph.models import STAGE_MODELS
from gitdoc_dev_graph.package_cache import native_build
from gitdoc_dev_graph.research import collect, request as research_request

from gitdoc_dev_graph.worktree import (
    PROFILES, ROLES, clean, codex_worker, commit_worker, git, rev, run_check, stage_advice, validate, worktree,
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
    merge_queue: list[FeaturePR]
    discover_merge_queue: bool
    release_batch: ReleaseBatch
    repair_base: str
    repair_tree: str
    repair_paths: list[str]
    handoff_pr: FeaturePR
    instruction_at: str
    candidate_handoff: dict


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
    stage: str
    started_at: float
    stage_started_at: float
    finished_at: float
    failure: dict
    failure_history: list[dict]
    decisions: dict[str, dict]
    model_assignments: dict[str, str]
    model_notes: Annotated[dict[str, dict], or_]
    decision_answers: Annotated[dict[str, str], or_]
    package_attempt: int
    github_release: dict
    github_merge: dict
    cleanup_heads: list[str]
    cleanup: dict
    handoff_ready: bool
    handoff_receipt: dict
    queue_refresh: list[dict]


DEFAULT_MAX_RETRIES = 12
MAX_RETRIES = 30
GRAPH_RECURSION_LIMIT = 600
MAIN = "refs/remotes/origin/main"
MAIN_ORIGINS = {WEB.lower(), "git@github.com:jang-myoung-gyoon/gitdoc",
                "ssh://git@github.com/jang-myoung-gyoon/gitdoc"}


def refresh_main(root):
    remote = git(root, "remote", "get-url", "origin", check=False)
    if remote.returncode or remote.stdout.strip().lower().removesuffix(".git") not in MAIN_ORIGINS:
        raise ValueError("Configure GitDoc's official repository as origin before starting a run.")
    fetched = git(root, "fetch", "--no-tags", "--no-write-fetch-head", "origin", f"refs/heads/main:{MAIN}", check=False)
    if fetched.returncode:
        raise ValueError("Could not refresh GitDoc origin/main. Retry after restoring Git access.")
    return rev(root, MAIN)


def advise(state, stage, instruction, context):
    if state.get("backend") != "codex" or os.environ.get("GITDOC_DEV_STAGE_ADVICE") == "0":
        return {}
    return {"model_notes": {stage: stage_advice(stage, instruction, context)}}


def gitdoc_root():
    return Path(os.environ.get("GITDOC_DEV_ROOT") or Path(__file__).resolve().parents[3]).resolve()


def design(state: Request):
    if stamp := state.get("instruction_at"):
        if not isinstance(stamp, str):
            raise ValueError("instruction_at must be a timestamp with a time zone.")
        stamp = datetime.fromisoformat(stamp)
        if not stamp.tzinfo or stamp > datetime.now(timezone.utc):
            raise ValueError("instruction_at must be a recorded past timestamp with a time zone.")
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
    root = gitdoc_root()
    if not (root / "docvers.py").is_file() or git(root, "rev-parse", "--show-toplevel").stdout.strip() != str(root):
        raise ValueError("Select a local GitDoc checkout.")
    base = refresh_main(root)
    if state.get("repair_base") and state["repair_base"] != base:
        raise ValueError("The conflict repair base changed before implementation could start.")
    run = uuid4().hex
    result = {
        "status": "designed", "work_items": items, "root": str(root), "run": run,
        "model_assignments": STAGE_MODELS,
        "folder": str(Path(gettempdir()).resolve() / f"gitdoc-graph-{run}"),
        "base": base,
        "python": os.environ.get("GITDOC_DEV_PYTHON") or str(root / (
            ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")),
        "backend": "codex" if os.environ.get("GITDOC_DEV_WORKERS") == "codex" else "manual",
        "attempt": 1, "max_retries": max_retries, "retry_through": 1 + max_retries,
        "active": roles, "feedback": "", "candidate": "",
        "research_origin": "design", "research_queue": pending, "research_round": 0,
        "started_at": time(), "stage": "design", "stage_started_at": time(),
    }
    return result | advise(result, "design", "Draft a work plan, dependencies and acceptance checks.",
                           {"task": task, "assignments": items, "main_sha": base})


def research(state: State, researcher):
    evidence = {}
    for job in state["research_queue"]:
        role, query = job["role"], job["request"]
        receipts = evidence.setdefault(role, list(state.get("evidence", {}).get(role, [])))
        previous = next((entry for entry in receipts if entry["request"] == query and entry["passed"]), None)
        if previous is None:
            receipt = {"request": query, **researcher(query, Path(state["root"]))}
            if query["kind"] == "rea":
                analysis = advise(state, "rea", "Explain the static evidence and identify unverified behavior.",
                                  receipt).get("model_notes", {})
                if analysis:
                    receipt["model_analysis"] = analysis["rea"]
            receipts.append(receipt)
    return {"evidence": evidence, "research_round": state["research_round"] + 1, "research_queue": []}


def design_review(state: State):
    if state["backend"] == "codex":
        return {"status": "design_approved"}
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
            return {"status": "cancelled", "finished_at": time()}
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
            return {"status": "cancelled", "finished_at": time()}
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
        if state.get("repair_base"):
            from gitdoc_dev_graph.pr_followups import prepare_repair

            prepare_repair(path, state)
        evidence = state.get("evidence", {})
        feedback = state["feedback"]
        if state.get("repair_base"):
            feedback += ("\nThe graph has already prepared the exact merge index. "
                         "Do not start or commit a merge. Resolve only the conflicted file contents.")
        plan = state.get("model_notes", {}).get("design", {})
        if plan.get("passed"):
            feedback += "\nAdvisory design notes within the assigned scope: " + plan["detail"]
        if decision := state.get("decision_answers", {}).get(role):
            feedback += "\nOwner's decision for this assignment: " + decision
        answer = worker(path, item, state["task"], feedback,
                        evidence.get("design", [])[-3:] + evidence.get(role, [])[-3:])
        if answer.get("status") == "ready" and state.get("repair_base"):
            git(path, "add", "-A")
            if git(path, "diff", "--cached", "--check", check=False).returncode:
                answer = {"status": "blocked"}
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
    if answer.get("status") == "decision" and isinstance(decision := answer.get("decision"), dict):
        question = decision.get("question")
        options = decision.get("options")
        if (isinstance(question, str) and question.strip() and isinstance(options, list)
                and 2 <= len(options) <= 5 and all(isinstance(option, str) and option.strip() for option in options)):
            receipt["decision"] = {"question": question.strip()[:600],
                                   "options": [option.strip()[:200] for option in options]}
    return {"implementation": {role: receipt}}


def decision_gate(state: State):
    answer = interrupt({"kind": "owner_decision", "action": ["answer", "cancel"],
                        "decisions": state["decisions"]})
    if not isinstance(answer, dict):
        return {}
    if answer.get("action") == "cancel":
        return {"status": "cancelled", "finished_at": time()}
    role, value = answer.get("role"), answer.get("value")
    if (answer.get("action") != "answer" or not isinstance(role, str) or role not in state["decisions"]
            or not isinstance(value, str) or not 1 <= len(value.strip()) <= 1000):
        return {}
    return {"status": "decision_answered", "active": [role], "decision_answers": {role: value.strip()},
            "attempt": state["attempt"] + 1}


def verification_dispatch(state: State):
    roles = [item["role"] for item in state["work_items"]]
    pending = [{"role": role, "request": state["implementation"][role]["research"]}
               for role in state["active"] if "research" in state["implementation"][role]]
    if pending and state["research_round"] < 4:
        return {"status": "researching", "active": [job["role"] for job in pending],
                "research_origin": "worker", "research_queue": pending}
    decisions = {role: state["implementation"][role]["decision"] for role in roles
                 if "decision" in state["implementation"][role]}
    if decisions:
        already_verified = state.get("verified", {})
        checked = {}
        for item in state["work_items"]:
            role = item["role"]
            implementation = state["implementation"][role]
            if implementation["passed"] and implementation["sha"] != already_verified.get(role, {}).get("sha"):
                checked.update(verify_feature({"state": state, "item": item})["verified"])
        return {"status": "awaiting_owner_decision", "decisions": decisions, "verified": checked}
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
    if state["status"] == "awaiting_owner_decision":
        return "owner_decision"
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


def rework(state: State, roles, feedback, *, stage="implementation", checks=(), environment=False):
    retry_through = state.get("retry_through", 1 + state.get("max_retries", DEFAULT_MAX_RETRIES))
    history = state.get("failure_history", [])
    heads = {role: state.get("implementation", {}).get(role, {}).get("sha", "") for role in roles}
    previous = history[-1] if history else {}
    same_error = previous.get("stage") == stage and previous.get("feedback") == feedback
    unchanged = same_error and previous.get("heads") == heads
    failure = {"stage": stage, "checks": list(checks), "feedback": feedback, "heads": heads,
               "changed_roles": [role for role in roles if role in previous.get("heads", {})
                                 and previous["heads"][role] != heads[role]],
               "previous_heads": previous.get("heads", {}),
               "repeats": previous.get("repeats", 0) + 1 if same_error else 1,
               "unchanged": previous.get("unchanged", 0) + 1 if unchanged else 1}
    # Only confirmed repeated verification/release failures count as lack of progress.
    stalled = stage != "implementation" and failure["unchanged"] >= 3
    return {"active": roles, "feedback": feedback, "candidate": "", "merge": {}, "deployment": {},
            "failure": failure, "failure_history": [*history[-29:], failure],
            "status": "blocked" if environment or stalled or state["attempt"] >= retry_through else "rework"}


def rework_gate(state: State):
    if state["status"] == "blocked" or state["backend"] == "manual":
        answer = interrupt({"action": ["retry", "cancel"], "roles": state["active"],
                            "attempt": state["attempt"], "failure": state.get("failure", {}),
                            "instruction": "Review the latest feedback or approve another retry block."})
        if not isinstance(answer, dict) or answer.get("action") not in {"retry", "cancel"}:
            return {}
        if answer["action"] == "cancel":
            return {"status": "cancelled", "finished_at": time()}
    next_attempt = state["attempt"] + 1
    updates = {"attempt": next_attempt, "status": "retrying", "research_round": 0, "package_attempt": 1}
    if state["status"] == "blocked":
        updates["retry_through"] = next_attempt + state.get("max_retries", DEFAULT_MAX_RETRIES)
        updates["failure_history"] = []
    return updates


def compose_candidate(state: State):
    roles = [item["role"] for item in state["work_items"]]
    failed = [role for role in roles if not state["verified"][role]["passed"]]
    if failed:
        failures = {role: [c["name"] for c in state["verified"][role]["checks"] if not c["passed"]]
                    for role in failed}
        failed_checks = [c for role in failed for c in state["verified"][role]["checks"] if not c["passed"]]
        return rework(state, failed, f"Independent feature verification failed: {failures}",
                      stage="feature_verification", checks=failed_checks,
                      environment=any(c.get("failure_kind") == "environment" for c in failed_checks))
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
            return rework(state, roles, f"Candidate merge failed when adding {role}. Conflicts: {conflicts}",
                          stage="integration")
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
        checks = [c for key, r in state["checks"].items() if key.startswith(prefix)
                  for c in r["checks"] if not c["passed"]]
        return rework(state, [i["role"] for i in state["work_items"] if i["profile"] in failures],
                      f"Integrated verification failed: {failures}", stage="integration", checks=checks,
                      environment=any(c.get("failure_kind") == "environment" for c in checks))
    return {"status": "verified", "package_attempt": 1} | advise(
        state, "verification", "Review the actual checks and report gaps or misleading coverage.",
        {"task": state["task"], "candidate_sha": state["candidate"], "checks": state["checks"]})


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
    if state.get("package_macos") and all(check["passed"] for check in checks):
        package = package_runner(path)
        checks.extend(package if isinstance(package, list) else [package])
    return {"deployment": {"sha": sha, "attempt": state.get("package_attempt", 1), "checks": checks,
                           "passed": all(check["passed"] for check in checks),
                           "package_requested": state.get("package_macos", False)}}


def macos_package(path):
    if sys.platform != "darwin":
        return {"name": "macOS app bundle", "passed": False, "failure_kind": "environment",
                "detail": "Requires macOS."}
    preflight = [run_check(path, f"Syntax {script}", ["sh", "-n", script])
                 for script in ("packaging/macos.sh", "packaging/sparkle.sh")]
    if not all(c["passed"] for c in preflight):
        return preflight
    if not clean(path):
        return [{"name": "Clean candidate", "passed": False, "detail": "The release worktree has changes."}]
    native = native_build(path)
    if not native["passed"]:
        return [*preflight, native]
    inputs = native.pop("native")
    package = run_check(path, "Build local macOS DMG", ["sh", "packaging/macos.sh"],
                        extra_env={"GITDOC_NATIVE_DIR": inputs}, package_network=True)
    if not package["passed"]:
        return [*preflight, native, package]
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
    return [*preflight, native, package, smoke, disk]


def release_gate(state: State):
    sha = state["candidate"]
    if not all(receipt.get("passed") and receipt.get("sha") == sha
               for receipt in (state["merge"], state["deployment"])):
        roles = [item["role"] for item in state["work_items"]]
        failed = [f"{c['name']}: {c['detail']}" for c in state["deployment"]["checks"] if not c["passed"]]
        if not state["merge"]["passed"]:
            failed.append(state["merge"]["detail"])
        checks = [c for c in state["deployment"]["checks"] if not c["passed"]]
        return rework(state, roles, f"Merge/deployment preparation failed: {failed}",
                      stage="deployment", checks=checks,
                      environment=any(c.get("failure_kind") == "environment" for c in checks))
    return {"status": "ready_for_release_handoff", "finished_at": time()} | advise(
        state, "deployment", "Summarize handoff readiness and remaining checks. Never approve publication.",
        {"task": state["task"], "candidate_sha": sha, "checks": state["deployment"]["checks"]})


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
        "release_gate": release_gate, "rework_gate": rework_gate, "owner_decision": decision_gate,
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
    graph.add_conditional_edges("verification_dispatch", send_verification, ["verify_feature", "compose_candidate", "research", "rework_gate", "owner_decision"])
    graph.add_conditional_edges("owner_decision", lambda state: (
        "implementation_gate" if state["status"] == "decision_answered"
        else END if state["status"] == "cancelled" else "owner_decision"),
        ["implementation_gate", "owner_decision", END])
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
