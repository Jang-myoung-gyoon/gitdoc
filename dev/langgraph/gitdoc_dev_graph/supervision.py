"""Submit isolated runs and relay owner decisions from one operator conversation."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from langgraph_sdk import get_sync_client


GRAPH = "gitdoc_workflow"


def connect(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("Use the local loopback GitDoc graph server.")
    return get_sync_client(url=url)


def submit(client, jobs):
    if not isinstance(jobs, list) or not jobs or any(
        not isinstance(job, dict) or not isinstance(job.get("task"), str) or not job["task"].strip()
        or job.get("merge_queue") is not None or job.get("release_batch") is not None or job.get("discover_merge_queue")
        for job in jobs
    ):
        raise ValueError("Supply a JSON array of independent GitDoc feature requests.")
    for job in jobs:
        thread = client.threads.create(metadata={"title": job["task"][:120]})["thread_id"]
        run = client.runs.create(thread, GRAPH, input=job, multitask_strategy="reject")
        yield {"thread_id": thread, "run_id": run["run_id"], "task": job["task"]}


def pending_roles(state):
    if (state.get("values", {}).get("status") == "awaiting_owner_decision"
            and "owner_decision" in state.get("next", [])):
        return state["values"]["decisions"]
    for task in state.get("tasks", []):
        nested = task.get("state")
        if isinstance(nested, dict):
            if roles := pending_roles(nested):
                return roles
    return {}


def decisions(client):
    offset = 0
    while rows := client.threads.search(status="interrupted", limit=100, offset=offset):
        for row in rows:
            thread = row["thread_id"]
            for role, decision in pending_roles(client.threads.get_state(thread, subgraphs=True)).items():
                yield {"thread_id": thread, "role": role, **decision}
        if len(rows) < 100:
            break
        offset += len(rows)


def answer(client, thread, role, value):
    if (not 1 <= len(value.strip()) <= 1000
            or role not in pending_roles(client.threads.get_state(thread, subgraphs=True))):
        raise ValueError("The selected role and thread have no current owner decision to answer.")
    return client.runs.create(
        thread, GRAPH, command={"resume": {"action": "answer", "role": role, "value": value.strip()}},
        multitask_strategy="reject",
    )["run_id"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:2024")
    commands = parser.add_subparsers(dest="mode", required=True)
    submit_command = commands.add_parser("submit")
    submit_command.add_argument("file", type=Path)
    commands.add_parser("decisions")
    answer_command = commands.add_parser("answer")
    for name in ("thread", "role", "value"):
        answer_command.add_argument(name)
    args = parser.parse_args()
    implementation = os.environ.get("GITDOC_DEV_IMPLEMENTATION_URL", "http://127.0.0.1:2030").rstrip("/")
    if os.environ.get("GITDOC_DEV_ON_DEMAND_SUBMIT") == "1" and args.url.rstrip("/") == implementation:
        from gitdoc_dev_graph.on_demand import wake

        wake(os.environ.get("GITDOC_DEV_DELIVERY_URL", "http://127.0.0.1:2029"), "implementation", implementation)
    client = connect(args.url)
    if args.mode == "submit":
        for receipt in submit(client, json.loads(args.file.read_text(encoding="utf-8"))):
            print(json.dumps(receipt, ensure_ascii=False), flush=True)
    elif args.mode == "decisions":
        print(json.dumps(list(decisions(client)), ensure_ascii=False))
    else:
        print(answer(client, args.thread, args.role, args.value))


if __name__ == "__main__":
    main()
