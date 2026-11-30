# GitDoc development workflow

LangGraph coordinates a development task in a local GitDoc worktree. The implementation and review steps pause for a human or the development tool working in that worktree. The validation step runs the selected GitDoc checks and sends failures back to implementation. Approval produces a summary for a review PR.

```mermaid
flowchart LR
    A[Prepare] --> B[Implement]
    B --> C[Validate]
    C -->|Checks fail| B
    C -->|Checks pass| D[Review]
    D -->|Request changes| B
    D -->|Approve| E[Finish]
```

## Local setup

From this directory, use a Python 3.12 environment dedicated to the workflow.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[studio]'
cp .env.example .env
.venv/bin/python -m gitdoc_dev_graph demo
.venv/bin/python -m gitdoc_dev_graph diagram
```

Set `GITDOC_DEV_ROOT` in `.env` to target another local GitDoc worktree. Keep that worktree on its task branch throughout a run. For Python and browser checks, set `GITDOC_DEV_PYTHON` if GitDoc's interpreter is outside that worktree. The terminal demo reads exported shell variables. Agent Server reads `.env` when it starts.

| Profile | Checks |
| --- | --- |
| `docs` | Git diff whitespace for tracked changes against the worktree baseline |
| `python` | Whitespace and the GitDoc Python regression suite |
| `desktop` | Whitespace and the locked Rust desktop test suite |
| `browser` | Whitespace and the existing Playwright browser regression, with Playwright and Chromium installed |

Install the GitDoc development dependencies for Python and desktop checks. The browser check resolves Playwright from the checkout or from `NODE_PATH` when installed in a separate directory.

Validation creates an isolated GitDoc database and records the check names and exit codes. To inspect a failure, run the corresponding command in the worktree.

- Python uses `python -m unittest discover -s tests -v`.
- Desktop uses `cargo test --locked --manifest-path desktop/native/Cargo.toml`.
- Browser uses `node tests/test_browser_scroll.cjs`.

GitHub operations remain manual.

## LangSmith

Create a LangSmith agent and select its local environment. Set `LANGSMITH_API_KEY`, `LANGSMITH_AGENT_ID`, `LANGSMITH_AGENT_ENVIRONMENT`, and `LANGSMITH_TRACING=true` in the ignored `.env` file. Set `LANGSMITH_WORKSPACE_ID` or `LANGSMITH_ENDPOINT` when required by the account. The example hides trace inputs, outputs, and metadata to keep task descriptions and review notes in the local graph state. Node names and timing are available in traces. Review task details and check results in the local Studio thread state. [LangGraph tracing](https://docs.langchain.com/langsmith/trace-with-langgraph) · [Trace masking](https://docs.langchain.com/langsmith/mask-inputs-outputs)

```sh
.venv/bin/langgraph dev --host 127.0.0.1 --port 2024 --no-browser
```

Open the Studio URL printed by the server and select `gitdoc_development` in Graph mode. Enter a synthetic task such as `{"task":"Clarify the README setup example","profile":"docs"}`. Resume the implementation step with `{"action":"ready","note":"Updated the example."}` and the review with `{"action":"approve"}`. Use `{"action":"revise","note":"Clarify the example."}` to send a review back to implementation, or `{"action":"cancel"}` to end the run. The local development server holds the thread checkpoints for the active session. [Local server](https://docs.langchain.com/oss/python/langgraph/local-server) · [LangSmith Studio](https://docs.langchain.com/langsmith/studio)

```sh
.venv/bin/python -m unittest discover -s tests -v
```
