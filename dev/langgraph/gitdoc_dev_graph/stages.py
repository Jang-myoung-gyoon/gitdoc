"""The four-stage Studio view. The flat graph stays registered for existing threads."""

import os
from subprocess import TimeoutExpired
from functools import partial
from pathlib import Path
from urllib.error import URLError
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from time import time
from uuid import NAMESPACE_URL, uuid5

from httpx import HTTPError, HTTPStatusError

from langgraph.graph import END, START, StateGraph

from gitdoc_dev_graph import github_release as github
from gitdoc_dev_graph import handoff
from gitdoc_dev_graph import workflow as steps
from gitdoc_dev_graph.on_demand import loopback_port, wake
from gitdoc_dev_graph.supervision import connect
from gitdoc_dev_graph.worktree import cleanup_merged_worktrees, git, process_directories, rev


def stage_graph(name, nodes):
    def begin(state):
        update = {"stage": name, "stage_started_at": time()}
        if name == "deployment" and (state.get("merge_queue") or state.get("release_batch")):
            update |= steps.advise(state, "deployment", "Summarize queue review priorities without authorizing any write.",
                                   {"queue": state.get("merge_queue"), "batch": state.get("release_batch")})
        return update

    stage = StateGraph(steps.State)
    stage.add_node("enter_stage", begin)
    stage.add_edge(START, "enter_stage")
    for key, action in nodes.items():
        stage.add_node(key, action)
    return stage


def wake_garbage_collector(state):
    result = {"finished_at": time()}
    status = state["status"]
    delivery_url = os.environ.get("GITDOC_DEV_DELIVERY_URL")
    collector_url = os.environ.get("GITDOC_DEV_GARBAGE_COLLECTOR_URL")
    if (status not in {"features_merged", "released"} or os.environ.get("GITDOC_DEV_GITHUB_WRITES") != "1"
            or not delivery_url or not collector_url):
        return result
    if status == "released":
        heads = [state.get("github_release", {}).get("sha", "")]
    else:
        heads = state.get("github_merge", {}).get("merge_shas", [])
    if not heads or not all(isinstance(sha, str) and github.SHA.fullmatch(sha) for sha in heads):
        return result
    thread = str(uuid5(NAMESPACE_URL, f"gitdoc:delivery-gc:{status}:{','.join(sorted(set(heads)))}"))
    try:
        port = loopback_port(collector_url)
        if port == loopback_port(delivery_url):
            raise ValueError("Delivery and garbage collection use separate workers.")
        wake(delivery_url, "garbage_collector", collector_url)
        with connect(collector_url) as client:
            client.threads.create(thread_id=thread, if_exists="do_nothing",
                                  metadata={"title": "배포 완료 · 가비지 컬렉터", "gitdoc_queue": "maintenance"})
            if not client.runs.list(thread, limit=1):
                try:
                    client.runs.create(thread, "gitdoc_garbage_collector", input={}, multitask_strategy="reject")
                except HTTPStatusError as error:
                    if error.response.status_code != 409 or not client.runs.list(thread, limit=1):
                        raise
        result["collector_handoff"] = {"status": "submitted", "thread": thread, "port": port}
    except (HTTPError, OSError, RuntimeError, ValueError):
        result["collector_handoff"] = {"status": "unavailable"}
    return result


def delivery_reader(release_client, root):
    if release_client is not None:
        return release_client()
    if (os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1"
            or os.environ.get("GITDOC_DEV_GITHUB_OWNER_READ") == "1"):
        return github.owner_client(root)
    return github.GitHub()


def plan(state, release_client=None):
    if state.get("candidate_handoff"):
        return {"status": "candidate_handoff", "work_items": [], "research_queue": []}
    queue, batch = state.get("merge_queue"), state.get("release_batch")
    if queue is not None:
        github.validated_queue(queue)
    if state.get("discover_merge_queue") and queue is None:
        queue = github.discover_queue(delivery_reader(release_client, steps.gitdoc_root()),
                                      features=batch.get("feature_prs") if batch else None)
        if not queue and not batch:
            return steps.design(state | {"task": state.get("task") or "GitHub feature merge queue"}) | {
                "status": "queue_empty", "work_items": [], "finished_at": time()}
    if batch:
        github.validated_batch(batch)
        if queue and any(item["pull_request"] not in batch["feature_prs"] for item in queue):
            raise ValueError("Queued feature PRs must belong to the release batch.")
    if queue or batch:
        title = f"GitHub release batch {batch['tag']}" if batch else "GitHub feature merge queue"
        return steps.design(state | {"task": state.get("task") or title}) | {
            "status": "github_delivery", "work_items": [], "merge_queue": queue or []}
    return steps.design(state)


def design_stage(research, release_client):
    stage = stage_graph("design", {"plan": partial(plan, release_client=release_client),
                                    "research": research, "design_review": steps.design_review})
    stage.add_edge("enter_stage", "plan")
    stage.add_conditional_edges("plan", lambda s: "research" if s["research_queue"] and s["status"] not in {"github_delivery", "queue_empty"} else END, ["research", END])
    stage.add_edge("research", "design_review")
    stage.add_conditional_edges("design_review", lambda s: (
        "research" if s["research_queue"] else END if s["status"] in {"design_approved", "cancelled"}
        else "design_review"), ["research", "design_review", END])
    return stage.compile(name="Design")


def implementation_stage(worker, research):
    stage = stage_graph("implementation", {
        "rework_gate": steps.rework_gate, "assign_worktrees": steps.assign,
        "implementation_gate": steps.implementation_gate, "research": research,
        "implementation_result": steps.verification_dispatch, "owner_decision": steps.decision_gate,
        **{f"implement_{role}": partial(steps.implement, worker=worker) for role in steps.ROLES},
    })
    stage.add_conditional_edges("enter_stage", lambda s: (
        "rework_gate" if s["status"] in {"rework", "blocked"} else "assign_worktrees"),
        ["rework_gate", "assign_worktrees"])
    stage.add_conditional_edges("rework_gate", lambda s: (
        END if s["status"] == "cancelled" else "assign_worktrees" if s["status"] == "retrying"
        else "rework_gate"), ["assign_worktrees", "rework_gate", END])
    stage.add_edge("assign_worktrees", "implementation_gate")
    stage.add_conditional_edges("implementation_gate", steps.send_implementation,
                                [*(f"implement_{r}" for r in steps.ROLES), "implementation_gate", "research", END])
    for role in steps.ROLES:
        stage.add_edge(f"implement_{role}", "implementation_result")
    stage.add_edge("research", "implementation_gate")
    stage.add_conditional_edges("implementation_result", lambda s: (
        "research" if s["status"] == "researching" else
        "owner_decision" if s["status"] == "awaiting_owner_decision" else END), ["research", "owner_decision", END])
    stage.add_conditional_edges("owner_decision", lambda s: (
        "implementation_gate" if s["status"] == "decision_answered" else
        END if s["status"] == "cancelled" else "owner_decision"), ["implementation_gate", "owner_decision", END])
    return stage.compile(name="Implementation")


def verification_stage():
    stage = stage_graph("verification", {
        "verify_feature": steps.verify_feature, "compose_candidate": steps.compose_candidate,
        "verify_candidate": steps.verify_candidate, "accept_candidate": steps.accept_candidate,
    })
    stage.add_conditional_edges("enter_stage", steps.send_verification, ["verify_feature", "compose_candidate"])
    stage.add_edge("verify_feature", "compose_candidate")
    stage.add_conditional_edges("compose_candidate", lambda s: (
        steps.send_candidate_checks(s) if s["status"] == "candidate" else END), ["verify_candidate", END])
    stage.add_edge("verify_candidate", "accept_candidate")
    stage.add_edge("accept_candidate", END)
    return stage.compile(name="Verification")


PACKAGE_ATTEMPTS = 3


def package_route(state):
    result = state["deployment"]
    if result.get("sha") != state["candidate"] or not state["merge"].get("passed"):
        return "release_gate"
    failed = [check for check in result["checks"] if not check["passed"]]
    if not failed or any(check.get("failure_kind") != "transient" for check in failed):
        return "release_gate"
    return "advance_package" if state.get("package_attempt", 1) < PACKAGE_ATTEMPTS else "package_wait"


def advance_package(state):
    return {"package_attempt": state.get("package_attempt", 1) + 1, "status": "retrying_package"}


def package_wait(state):
    answer = steps.interrupt({"action": ["retry", "cancel"], "stage": "deployment",
                              "candidate": state["candidate"], "attempt": state["package_attempt"],
                              "checks": [c for c in state["deployment"]["checks"] if not c["passed"]]})
    if isinstance(answer, dict) and answer.get("action") == "retry":
        return {"package_attempt": 1, "status": "retrying_package"}
    if isinstance(answer, dict) and answer.get("action") == "cancel":
        return {"status": "cancelled", "finished_at": time()}
    return {"status": "waiting_package"}


def release_result(state):
    result = steps.release_gate(state)
    if result["status"] in {"ready_for_release_handoff", "cancelled"}:
        result["finished_at"] = time()
    if result["status"] == handoff.READY:
        result["handoff_ready"] = True
    return result


def report_receipt(receipt):
    reports = {}
    for item in [receipt, *receipt.get("blockers", [])]:
        if report := item.get("decision"):
            key = f"{report['code']}:{item.get('pull_request', '')}:{item.get('sha', '')}"
            reports[key] = report | {"recorded_at": time(), "links": item.get("urls", [])}
    return {"deployment_reports": reports, "open_reports": list(reports)}


def github_error(error):
    if not error.owner_decision:
        return github.progress("wait", str(error))
    return github.needs_decision(
        str(error), "release_scope", "정식 출시 범위 확인",
        [str(error), "현재 PR과 태그 조합으로는 지정된 묶음을 안전하게 출시할 수 없습니다."],
        "다른 PR이나 새 버전으로 출시 범위를 바꿀지, 이번 출시를 보류할지 결정해 주세요.")


def github_receipt(receipt):
    if receipt["phase"] == "released":
        return {"github_release": receipt, "status": "released", "finished_at": time()} | report_receipt(receipt)
    return {"github_release": receipt, "status": "github_waiting"} | report_receipt(receipt)


def recover_runner(state, receipt):
    return github.retry_main_ci(Path(state["root"]), receipt,
                                enabled=os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1")


def github_check(state, release_client):
    try:
        receipt = github.inspect(delivery_reader(release_client, Path(state["root"])), state["release_batch"])
        receipt = recover_runner(state, receipt)
        result = github_receipt(receipt)
        recovery = receipt.get("recovery")
        if recovery and not recovery.get("retried") and state.get("github_release", {}).get("recovery") != recovery:
            result |= steps.advise(state, "deployment", "Summarize the verified release failure and repair path.", receipt)
        return result
    except github.ReleaseError as error:
        return github_receipt(github_error(error))
    except (URLError, OSError, ValueError, KeyError, TypeError, ParseError):
        return github_receipt(github.progress("wait", "Could not verify the GitHub batch state."))


def github_batch_advance(state, release_advance):
    receipt = state["github_release"]
    try:
        return github_receipt(release_advance(Path(state["root"]), state["release_batch"], receipt,
                                             enabled=os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1"))
    except github.ReleaseError as error:
        return github_receipt(github_error(error))
    except (URLError, OSError, ValueError, KeyError, TypeError, ParseError, BadZipFile):
        return github_receipt(github.progress("wait", "GitHub operation could not be verified. Refresh its state."))


def github_gate(state, release_advance):
    receipt = state["github_release"]
    action_required = receipt["phase"] in {"tag", "publish"}
    choices = ["approve", "refresh", "cancel"] if action_required else ["refresh", "cancel"]
    answer = steps.interrupt({"action": choices, **receipt, "tag": state["release_batch"]["tag"]})
    if isinstance(answer, dict):
        action = answer.get("action")
        if action == "cancel":
            return {"status": "cancelled", "finished_at": time()}
        if action == "refresh":
            return {"status": "github_refresh"}
        if (action_required and action == "approve" and answer.get("sha") == receipt["sha"]
                and answer.get("phase") == receipt["phase"]):
            return github_batch_advance(state, release_advance)
    return {"status": "github_waiting"}


def merge_receipt(receipt):
    return {"github_merge": receipt, "status": (
        "features_merged" if receipt["phase"] == "features_merged" else "github_merge_waiting")} | report_receipt(receipt)


def merge_check(state, release_client):
    try:
        client = delivery_reader(release_client, Path(state["root"]))
        receipt = github.inspect_queue(client, state["merge_queue"])
        if state.get("candidate_handoff") and receipt["phase"] == "merge_feature":
            main = client.call("/branches/main")["commit"]["sha"]
            status, runs = github.required_runs(client, main, "push", github.REQUIRED, branch="main")
            if status != "passed":
                receipt = github.progress("wait_main", f"Current main CI for {main[:12]} is {status}.",
                                          merge_sha=main, urls=[r["html_url"] for r in runs.values()],
                                          **github.recovery("main_ci", main, status, runs))
            elif main != receipt["base_sha"]:
                return merge_receipt(github.progress("wait_main", "GitHub is updating the PR base.",
                                                    merge_sha=main))
        receipt = recover_runner(state, receipt)
        result = merge_receipt(receipt)
        recovery = receipt.get("recovery")
        if recovery and not recovery.get("retried") and state.get("github_merge", {}).get("recovery") != recovery:
            result |= steps.advise(state, "deployment", "Summarize the verified CI failure and repair path.", receipt)
        return result
    except github.ReleaseError as error:
        return merge_receipt(github_error(error))
    except (URLError, OSError, ValueError, KeyError, TypeError):
        return merge_receipt(github.progress("wait", "Could not verify the GitHub merge queue."))


def merge_feature(state, merge_advance):
    receipt = state["github_merge"]
    try:
        result = merge_advance(Path(state["root"]), state["merge_queue"], receipt, enabled=True)
    except github.ReleaseError as error:
        result = github_error(error)
    except (URLError, OSError, ValueError, KeyError, TypeError):
        result = github.progress("wait", "GitHub merge could not be verified. Refresh its state.")
    if (result["phase"] == receipt["phase"] and result.get("pull_request") == receipt["pull_request"]):
        result = result | {"phase": "wait", "detail": "PR state changed or its merge is not yet confirmed. Refresh GitHub."}
    for key in ("merged_prs", "merge_shas", "blockers", "urls"):
        result.setdefault(key, receipt.get(key, []))
    return merge_receipt(result)


def merge_gate(state):
    answer = steps.interrupt({"action": ["refresh", "cancel"], **state["github_merge"]})
    if isinstance(answer, dict):
        if answer.get("action") == "cancel":
            return {"status": "cancelled", "finished_at": time()}
        if answer.get("action") == "refresh":
            return {"status": "github_merge_refresh"}
    return {"status": "github_merge_paused"}


def cleanup_context(state):
    if os.environ.get("GITDOC_DEV_GITHUB_WRITES") != "1":
        return []
    if state.get("github_release", {}).get("phase") in {"tag", "publish", "released"}:
        return [state["github_release"]["sha"]]
    return state.get("github_merge", {}).get("merge_shas", [])


def cleanup_worktrees(state):
    context = cleanup_context(state)
    output = {"cleanup_heads": context}
    root = Path(state["root"])
    try:
        origin = git(root, "remote", "get-url", "origin").stdout.strip()
        if origin.lower().removesuffix(".git") != github.WEB.lower():
            return output | {"cleanup": {"detail": "GitDoc origin could not be verified."}}
        active_paths = process_directories()
        if active_paths is None:
            return output | {"cleanup": {"detail": "Could not check which local worktrees are in use."}}
        active_paths.add(Path(__file__).resolve().parents[3])
        active_paths.update(Path(path) for path in state.get("work_paths", {}).values())
        if state.get("candidate_path"):
            active_paths.add(Path(state["candidate_path"]))
        git(root, "fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
        main = rev(root, "refs/remotes/origin/main")
        if any(not github.SHA.fullmatch(sha) or git(root, "merge-base", "--is-ancestor",
                                                   sha, main, check=False).returncode for sha in context):
            return output | {"cleanup": {"detail": "Verified merge heads are unavailable in fetched GitDoc main."}}
        client = github.owner_client(root)
        release_heads, release_branches = github.release_retention(client)
        retention = {"release_heads": release_heads, "release_branches": release_branches}
        result = cleanup_merged_worktrees(root, main, active_paths=active_paths, **retention)
        try:
            result["remote_branches"] = github.cleanup_remote_branches(root, client, main, **retention)
        except (github.ReleaseError, OSError, ValueError, TimeoutExpired, URLError, KeyError, TypeError):
            result["detail"] = "Remote branch cleanup could not be verified."
        return output | {"cleanup": result}
    except (github.ReleaseError, OSError, ValueError, TimeoutExpired, URLError, KeyError, TypeError):
        return output | {"cleanup": {"detail": "Local worktree cleanup could not be verified."}}


def needs_cleanup(state):
    context = cleanup_context(state)
    return context and context != state.get("cleanup_heads", [])


def merge_route(state):
    if state["status"] == "github_merge_refresh":
        return "github_merge"
    if needs_cleanup(state) and state["status"] != "cancelled":
        return "cleanup_after_feature"
    if state["status"] == "features_merged":
        return "github_release" if state.get("release_batch") else "wake_garbage_collector"
    if state["status"] == "cancelled":
        return END
    if (state["status"] != "github_merge_paused"
            and state["github_merge"]["phase"] in {"merge_feature", "retarget_feature"}):
        if os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1":
            return "merge_feature"
    return "github_merge_gate"


def batch_route(state, *, check_merge=False):
    if state["status"] == "github_refresh":
        return "github_release"
    if state["status"] == "cancelled":
        return END
    if needs_cleanup(state):
        return "cleanup_after_release"
    if state["status"] == "released":
        return "wake_garbage_collector"
    if check_merge and state["github_release"]["phase"] == "merge" and os.environ.get("GITDOC_DEV_GITHUB_WRITES") == "1":
        return "merge_release"
    return "github_gate"


def deliver_candidate(state):
    result = handoff.deliver(state, steps.gitdoc_root(), steps.refresh_main)
    receipt = result["handoff_receipt"]
    if result["status"] == "handoff_pr_ready":
        result |= {"root": str(steps.gitdoc_root()), "merge_queue": [
            {key: receipt[key] for key in ("pull_request", "head_sha")}]}
    return result


def release_stage(package_runner, release_client, release_advance, merge_advance):
    stage = stage_graph("deployment", {
        "candidate_handoff": deliver_candidate,
        "merge_local": steps.merger, "package": partial(steps.deployment, package_runner=package_runner),
        "package_result": lambda _: {}, "advance_package": advance_package,
        "package_wait": package_wait, "release_gate": release_result,
        "github_merge": partial(merge_check, release_client=release_client),
        "github_merge_gate": merge_gate,
        "merge_feature": partial(merge_feature, merge_advance=merge_advance),
        "merge_release": partial(github_batch_advance, release_advance=release_advance),
        "finish_merge": lambda _: {"finished_at": time()},
        "wake_garbage_collector": wake_garbage_collector,
        "cleanup_after_feature": cleanup_worktrees, "cleanup_after_release": cleanup_worktrees,
        "github_release": partial(github_check, release_client=release_client),
        "github_gate": partial(github_gate, release_advance=release_advance),
    })
    stage.add_conditional_edges("enter_stage", lambda s: (
        "candidate_handoff" if s["status"] == "candidate_handoff" else
        "github_merge" if s.get("merge_queue") else
        "github_release" if s.get("release_batch") else ["merge_local", "package"]),
        ["candidate_handoff", "github_merge", "github_release", "merge_local", "package"])
    stage.add_conditional_edges("candidate_handoff", lambda s: (
        "github_merge" if s["status"] == "handoff_pr_ready" else END), ["github_merge", END])
    for node in ("github_merge", "github_merge_gate", "merge_feature", "cleanup_after_feature"):
        stage.add_conditional_edges(node, merge_route, [
            "github_merge", "github_merge_gate", "merge_feature", "github_release", "wake_garbage_collector",
            "cleanup_after_feature", END])
    # Preserve the old terminal node for checkpoints created by earlier workers.
    stage.add_edge("finish_merge", "wake_garbage_collector")
    stage.add_edge("wake_garbage_collector", END)
    for node in ("github_release", "merge_release", "github_gate", "cleanup_after_release"):
        stage.add_conditional_edges(node, partial(batch_route, check_merge=node == "github_release"), [
            "github_release", "github_gate", "merge_release", "cleanup_after_release", "wake_garbage_collector", END])
    # Wait for both initial receipts; subsequent package attempts keep the verified merge receipt.
    stage.add_edge(["merge_local", "package"], "package_result")
    stage.add_conditional_edges("package", lambda s: (
        "package_result" if s["status"] == "retrying_package" else END), ["package_result", END])
    stage.add_conditional_edges("package_result", package_route, ["release_gate", "advance_package", "package_wait"])
    stage.add_edge("advance_package", "package")
    stage.add_conditional_edges("package_wait", lambda s: (
        "package" if s["status"] == "retrying_package" else END if s["status"] == "cancelled" else "package_wait"),
        ["package", "package_wait", END])
    stage.add_conditional_edges("release_gate", lambda s: "release_gate" if s["status"] == "verified" else END,
                                ["release_gate", END])
    return stage.compile(name="Release Preparation")


def build_graph(checkpointer=None, *, worker=steps.codex_worker, package_runner=steps.macos_package,
                researcher=steps.collect, release_client=None, release_advance=github.advance,
                merge_advance=github.advance_queue):
    graph = StateGraph(steps.State, input_schema=steps.Request)
    research = partial(steps.research, researcher=researcher)
    graph.add_node("Design", design_stage(research, release_client))
    graph.add_node("Implementation", implementation_stage(worker, research))
    graph.add_node("Verification", verification_stage())
    graph.add_node("Release Preparation", release_stage(package_runner, release_client, release_advance, merge_advance))
    graph.add_edge(START, "Design")
    graph.add_conditional_edges("Design", lambda s: (
        END if s["status"] in {"cancelled", "queue_empty"} else "Release Preparation" if s["status"] in {"github_delivery", "candidate_handoff"} else "Implementation"),
        ["Implementation", "Release Preparation", END])
    graph.add_conditional_edges("Implementation", lambda s: (
        END if s["status"] == "cancelled" else "Implementation" if s["status"] in {"rework", "blocked"}
        else "Verification"), ["Implementation", "Verification", END])
    graph.add_conditional_edges("Verification", lambda s: (
        "Release Preparation" if s["status"] == "verified" else "Implementation"),
        ["Implementation", "Release Preparation"])
    graph.add_conditional_edges("Release Preparation", lambda s: (
        "Implementation" if s["status"] in {"rework", "blocked"} else END),
        ["Implementation", END])
    return graph.compile(checkpointer=checkpointer, name="gitdoc_workflow").with_config(
        {"recursion_limit": steps.GRAPH_RECURSION_LIMIT})


graph = build_graph()
