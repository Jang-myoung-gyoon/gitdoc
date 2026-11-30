import argparse
import json
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .workflow import build_graph, graph


def main():
    parser = argparse.ArgumentParser(description="Inspect or exercise the GitDoc developer workflow.")
    parser.add_argument("mode", choices=("diagram", "demo"))
    args = parser.parse_args()
    if args.mode == "diagram":
        print(graph.get_graph().draw_mermaid())
        return

    app = build_graph(InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid4())}}
    result = app.invoke({"task": "Exercise the development workflow with a documentation task.",
                         "profile": "docs"}, config)
    if result.get("__interrupt__"):
        result = app.invoke(Command(resume={"action": "ready", "note": "Synthetic implementation summary."}), config)
    if result["status"] == "awaiting_review":
        result = app.invoke(Command(resume={"action": "approve"}), config)
    print(json.dumps({key: result[key] for key in ("branch", "status", "checks")}, indent=2))
    raise SystemExit(0 if result["status"] == "ready_for_pr" else 1)


if __name__ == "__main__":
    main()
