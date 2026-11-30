"""Local GitDoc development workflow for terminal use and LangSmith Studio."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

Profile = Literal["docs", "python", "desktop", "browser"]
Decision = Literal["implement", "validate", "review", "finish"]
PROFILES = ("docs", "python", "desktop", "browser")


class DevelopmentRequest(TypedDict):
    task: str
    profile: Profile


class Check(TypedDict):
    name: str
    passed: bool
    detail: str


class DevelopmentState(DevelopmentRequest, total=False):
    branch: str
    base: str
    plan: list[str]
    implementation: str
    checks: list[Check]
    decision: Decision
    status: str
    review_note: str
    result: str


def worktree():
    return Path(os.environ.get("GITDOC_DEV_ROOT") or Path(__file__).resolve().parents[3]).resolve()


def git(root, *arguments):
    return subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, timeout=15,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )


def prepare(state: DevelopmentRequest):
    task = state.get("task", "").strip()
    profile = state.get("profile")
    if not task or profile not in PROFILES:
        raise ValueError("Enter a task and select a supported test profile.")
    root = worktree()
    if not (root / "docvers.py").is_file():
        raise ValueError("Select a local GitDoc worktree.")
    top = git(root, "rev-parse", "--show-toplevel")
    branch = git(root, "branch", "--show-current")
    if top.returncode or Path(top.stdout.strip()).resolve() != root or not branch.stdout.strip():
        raise ValueError("Select a GitDoc worktree with a checked-out branch.")
    base = git(root, "merge-base", "HEAD", "origin/main")
    if base.returncode:
        base = git(root, "rev-parse", "HEAD")
    if base.returncode:
        raise ValueError("Could not resolve the GitDoc worktree baseline.")
    return {
        "branch": branch.stdout.strip(),
        "base": base.stdout.strip(),
        "plan": [
            "Read the tracked AGENTS.md and inspect the relevant code and tests.",
            "Reproduce the issue with disposable data and implement a focused change.",
            f"Run the {profile} checks and review the change against the original task.",
        ],
        "checks": [],
        "status": "awaiting_implementation",
    }


def implement(_state: DevelopmentState):
    # LangSmith may record the interrupt payload in its error field.
    response = interrupt({
        "prompt": "Implement the task described in the thread state.",
        "responses": [{"action": "ready", "note": "Implementation summary"}, {"action": "cancel"}],
    })
    if isinstance(response, dict):
        if response.get("action") == "cancel":
            return {"status": "cancelled", "decision": "finish"}
        note = response.get("note")
        if response.get("action") == "ready" and isinstance(note, str) and note.strip():
            return {"implementation": note.strip(), "review_note": "", "decision": "validate"}
    return {"review_note": "Select ready with a summary or cancel.", "decision": "implement"}


def run_check(root, name, command, env):
    try:
        run = subprocess.run(command, cwd=root, env=env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=600, check=False)
    except subprocess.TimeoutExpired:
        return {"name": name, "passed": False, "detail": "Timed out after 600 seconds."}
    except OSError:
        return {"name": name, "passed": False, "detail": "Required executable is unavailable."}
    return {"name": name, "passed": run.returncode == 0, "detail": f"Exit code {run.returncode}."}


def validate(state: DevelopmentState):
    root = worktree()
    branch = git(root, "branch", "--show-current")
    if branch.returncode or branch.stdout.strip() != state["branch"]:
        checks = [{"name": "Worktree", "passed": False, "detail": "Return to the original branch."}]
    else:
        profile = state["profile"]
        python = os.environ.get("GITDOC_DEV_PYTHON") or str(root / (
            ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"))
        commands = {
            "docs": [],
            "python": [("Python regression suite", [python, "-m", "unittest", "discover", "-s", "tests", "-v"])],
            "desktop": [("Rust desktop suite", ["cargo", "test", "--locked", "--manifest-path", "desktop/native/Cargo.toml"])],
            "browser": [("Headless browser suite", ["node", "tests/test_browser_scroll.cjs"])],
        }
        with TemporaryDirectory(prefix="gitdoc-dev-checks-") as folder:
            env = {
                **{key: value for key, value in os.environ.items()
                   if not key.startswith(("LANGSMITH_", "LANGCHAIN_"))},
                "DOCVERS_DB": str(Path(folder) / "documents.sqlite3"),
                "GIT_OPTIONAL_LOCKS": "0",
                "PYTHON": python,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            checks = [run_check(root, name, command, env) for name, command in [
                ("Git diff whitespace", ["git", "diff", "--check", state["base"], "--"]),
                *commands[profile],
            ]]
    passed = all(check["passed"] for check in checks)
    return {
        "checks": checks,
        "decision": "review" if passed else "implement",
        "status": "awaiting_review" if passed else "checks_failed",
    }


def review(_state: DevelopmentState):
    response = interrupt({
        "prompt": "Review the implementation and checks in the thread state.",
        "responses": [{"action": "approve"}, {"action": "revise", "note": "Requested changes"}, {"action": "cancel"}],
    })
    if isinstance(response, dict):
        match response.get("action"):
            case "approve":
                return {"status": "ready_for_pr", "decision": "finish"}
            case "cancel":
                return {"status": "cancelled", "decision": "finish"}
            case "revise" if isinstance(response.get("note"), str) and response["note"].strip():
                return {"status": "changes_requested", "review_note": response["note"].strip(), "decision": "implement"}
    return {"review_note": "Select approve, revise with a note, or cancel.", "decision": "review"}


def summarize(state: DevelopmentState):
    if state["status"] == "cancelled":
        return {"result": "Development workflow cancelled."}
    checks = ", ".join(check["name"] for check in state["checks"])
    return {"result": "\n".join([
        state["task"],
        f"Branch `{state['branch']}` is ready for a review PR.",
        state["implementation"],
        f"Checks passed for {checks}.",
    ])}


def next_step(state: DevelopmentState) -> Decision:
    return state["decision"]


def build_graph(checkpointer=None):
    builder = StateGraph(DevelopmentState, input_schema=DevelopmentRequest)
    builder.add_node("prepare", prepare)
    builder.add_node("implement", implement)
    builder.add_node("validate", validate)
    builder.add_node("review", review)
    builder.add_node("finish", summarize)
    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "implement")
    builder.add_conditional_edges("implement", next_step, ["validate", "finish", "implement"])
    builder.add_conditional_edges("validate", next_step, ["implement", "review"])
    builder.add_conditional_edges("review", next_step, ["implement", "review", "finish"])
    builder.add_edge("finish", END)
    return builder.compile(checkpointer=checkpointer, name="gitdoc_development")


graph = build_graph()
