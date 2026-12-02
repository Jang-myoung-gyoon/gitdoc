import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from langgraph_sdk import get_sync_client

from .github_release import batch_fingerprint
from .handoff import source_urls, sweep
from .on_demand import wake
from .recovery import reconcile
from .workflow import gitdoc_root
from .stages import build_graph, graph


def demo():
    with TemporaryDirectory(prefix="gitdoc-graph-demo-") as folder:
        root = Path(folder) / "fixture"
        root.mkdir()

        def git(path, *args):
            subprocess.run(["git", "-c", "user.name=GitDoc Demo", "-c",
                            "user.email=gitdoc-demo@example.invalid", *args],
                           cwd=path, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        git(root, "init", "-b", "main")
        (root / "docvers.py").write_text("# Demo\n")
        release_workflow = root / ".github/workflows/release.yml"
        release_workflow.parent.mkdir(parents=True)
        release_workflow.write_text("name: Fixture\n")
        git(root, "add", ".")
        git(root, "commit", "-m", "Synthetic baseline")

        origin = Path(folder) / "origin.git"
        git(root, "clone", "--bare", str(root), str(origin))
        git(root, "remote", "add", "origin", str(origin))
        env = {"GITDOC_DEV_ROOT": str(root), "GITDOC_DEV_WORKERS": "manual", "LANGSMITH_TRACING": "false"}
        with (patch.dict(os.environ, env), patch("gitdoc_dev_graph.workflow.gettempdir", return_value=folder),
              patch("gitdoc_dev_graph.workflow.MAIN_ORIGINS", {str(origin).lower().removesuffix(".git")})):
            app = build_graph(InMemorySaver())
            config = {"configurable": {"thread_id": str(uuid4())}, "recursion_limit": 100}
            result = app.invoke({"task": "Exercise two independent GitDoc assignments", "work_items": [
                {"role": "ui", "scope": "Synthetic desktop change", "profile": "docs"},
                {"role": "web", "scope": "Synthetic browser change", "profile": "docs"},
            ]}, config)
            paused = app.get_state(config, subgraphs=True).tasks[0].state
            for role, value in paused.values["work_paths"].items():
                worktree = Path(value)
                (worktree / f"{role}.txt").write_text("Synthetic change\n")
                git(worktree, "add", ".")
                git(worktree, "commit", "-m", f"Synthetic {role} change")
            result = app.invoke(Command(resume={"action": "ready"}), config)
    print(json.dumps({key: result[key] for key in ("status", "candidate", "merge", "deployment")}, indent=2))
    return result["status"] == "ready_for_release_handoff"


def submit(task):
    delivery = bool(task.get("merge_queue") or task.get("discover_merge_queue") or task.get("release_batch"))
    delivery_url = os.environ.get("GITDOC_DEV_DELIVERY_URL", "http://127.0.0.1:2029").rstrip("/")
    implementation_url = os.environ.get("GITDOC_DEV_IMPLEMENTATION_URL", "http://127.0.0.1:2030").rstrip("/")
    if delivery_url == implementation_url:
        raise ValueError("Delivery and implementation must use separate worker servers.")
    queue, url = ("delivery", delivery_url) if delivery else ("implementation", implementation_url)
    if not delivery and os.environ.get("GITDOC_DEV_ON_DEMAND_SUBMIT") == "1":
        wake(delivery_url, "implementation", implementation_url)
    with get_sync_client(url=url) as client:
        thread = client.threads.create(metadata={"gitdoc_queue": queue})
        thread_id = thread["thread_id"]
        run = client.runs.create(thread_id, "gitdoc_workflow", input=task)
    return {
        "queue": queue, "server": url, "thread_id": thread_id,
        "run_id": run["run_id"], "progress": f"{url}/gitdoc-progress?thread={thread_id}",
    }


def main():
    parser = argparse.ArgumentParser(description="Inspect or exercise the GitDoc development workflow.")
    parser.add_argument("mode", choices=("diagram", "demo", "batch-fingerprint", "submit", "handoff-pending", "recover"))
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("--legacy", action="store_true", help="Include previously finished local candidates")
    parser.add_argument("--preview", action="store_true", help="List candidates without creating delivery runs")
    args = parser.parse_args()
    if args.mode in ("batch-fingerprint", "submit"):
        if args.file is None:
            parser.error(f"{args.mode} requires an approved JSON file")
        raw = json.loads(args.file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            parser.error("The JSON file must contain an object.")
        if args.mode == "submit":
            print(json.dumps(submit(raw), ensure_ascii=False))
        else:
            print(batch_fingerprint(raw.get("release_batch", raw)))
    elif args.mode in {"handoff-pending", "recover"}:
        sources = source_urls()
        if not sources:
            parser.error("Configure GITDOC_DEV_HANDOFF_SOURCES first")
        url = os.environ.get("GITDOC_DEV_DELIVERY_URL", "http://127.0.0.1:2029")
        result = (reconcile(gitdoc_root(), url, sources, legacy=args.legacy, preview=args.preview)
                  if args.mode == "recover" else sweep(url, sources, legacy=args.legacy, preview=args.preview))
        print(json.dumps(result, ensure_ascii=False))
    elif args.mode == "diagram":
        print(graph.get_graph().draw_mermaid())
    else:
        raise SystemExit(0 if demo() else 1)


if __name__ == "__main__":
    main()
