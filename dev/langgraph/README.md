# GitDoc development workflow

Run the local graph in LangSmith Studio or the terminal. A run pins the local `origin/main` commit and uses a dedicated branch and worktree per feature. The GitDoc checkout used to start the graph stays available for other work.

| Stage | What runs |
| --- | --- |
| Design | Accept the task and independent assignments. Each assignment specifies its role, scope and test profile. Request technical evidence before handing off the design. |
| Implementation | Available roles are desktop UI (`ui`), feature logic (`logic`), web (`web`), MCP and skills (`mcp_skill`), and LLM integrations (`llm`). Configured Codex CLI workers run in parallel. Manual mode supplies the same worktrees for external implementers. |
| Verification | Check committed feature heads in separate snapshots. Integrate verified commits on a candidate branch, then check the combined commit with the selected profiles in parallel. Failed checks return the relevant assignments to implementation. Integration conflicts return the affected plan to implementation with the conflicting paths. |
| Deployment | A dedicated merger fast-forwards a local integration handoff branch to the verified candidate while a separate worker checks release prerequisites and optionally builds and smoke-tests an unsigned macOS DMG. Both use the same candidate SHA. Failures and review revisions go back to implementation. |

Publication remains a separate handoff. Repository maintainers use the existing authorized GitHub review and release workflows. They refresh `main`, verify the applicable checks and merge result, and run production packaging and signing against the approved revision. Local rehearsal can overlap merge preparation. The resulting public assets must come from the commit actually approved for release.

## Start locally

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[studio]'
cp .env.example .env
.venv/bin/python -m gitdoc_dev_graph demo
.venv/bin/langgraph dev --host 127.0.0.1 --port 2024 --no-browser
```

Select `gitdoc_development` from the Studio URL printed by the server. Use Graph mode. Studio access may require a LangSmith session. The in-memory server stores graph threads for its running session. A restart leaves Git worktrees and commits on disk. Close any open editors before removing completed worktrees with `git worktree remove`.

Set `GITDOC_DEV_ROOT` to the GitDoc checkout and refresh its `origin/main` before starting a task. Set `GITDOC_DEV_PYTHON` to the interpreter containing GitDoc’s dependencies. `GITDOC_DEV_WORKERS=codex` enables independently running, workspace-write Codex CLI workers using the operator’s configured CLI login. Only opt in on a trusted local checkout. The default is an implementation interrupt; commit the changes in the paths under `work_paths`, then resume with `{"action":"ready"}`. A role must include actual committed changes. Candidate and review paths are in the thread state.

Use a synthetic input to try Studio:

```json
{
  "task": "Exercise independently owned PDF UI and viewer changes",
  "work_items": [
    {"role": "ui", "scope": "Document the PDF toolbar control", "profile": "docs"},
    {"role": "web", "scope": "Document browser keyboard navigation", "profile": "docs"}
  ],
  "package_macos": false
}
```

The `docs`, `python`, `desktop` and `browser` profiles check whitespace and, when selected, run GitDoc’s Python regression, Rust desktop test or Playwright browser suite. Each command uses a temporary database. Install the relevant tools and dependencies on the host first. Set `package_macos` on Apple Silicon to exercise the existing macOS package and smoke scripts, then verify the local DMG. This rehearsal uses no production signing identity. Windows installer verification runs through the existing Windows release workflow.

Resume a rework interruption with `{"action":"retry"}` or `{"action":"cancel"}`. Automatic runs allow 12 retries after the initial attempt by default. Set `max_retries` from 0 to 30 in the Studio input. When a run reaches the limit, approval starts another block at the same retry setting. Each retry goes through implementation and verification again before the release handoff. Review the candidate’s exact SHA in Studio and use `{"action":"approve"}`, `{"action":"revise","note":"Package smoke repro and fix needed"}` or `{"action":"cancel"}`.

## Research in design and implementation

The research node returns separate evidence records to the requesting stage and role. Add `"design_research":[{"kind":"web","query":"Official PDFium documentation for page object fill color"}]` to the initial input. Review the results in `evidence.design`, then resume with `{"action":"proceed"}` or request another item with `{"action":"research","request":{"kind":"rea","artifact":"fixture.asar"}}`.

During manual implementation, use `{"action":"research","role":"ui","request":{"kind":"web","query":"Official accessibility guidance for a text color control"}}`. Automated workers can return the same kind of request via their response schema and continue when the graph supplies the receipt. A failed or unavailable provider produces a failure receipt. It does not manufacture evidence.

- Set `GITDOC_DEV_WEB_SEARCH=1` for public technical queries through Codex CLI search. Supply public search terms only.
- Set `GITDOC_DEV_REA` to a compatible installed REA CLI and `GITDOC_DEV_REA_ARTIFACTS` to an operator-approved local directory. The implemented route extracts static evidence from ASAR fixtures. It reports the evidence ID, artifact digest, locations and limitations. Native process observation and live browser extraction require a separate authorized workflow.
- Keep `LANGSMITH_TRACING=false` for local task data. The optional tracing example masks inputs, outputs and metadata. Treat provider output as reference evidence, including its stated limitations.

Run focused regression tests with `.venv/bin/python -m unittest discover -s tests -v`. The terminal demo creates and removes a separate synthetic repository. It models the worktree, verification and approval path without changing your GitDoc branches.

[LangGraph parallel workers](https://docs.langchain.com/oss/python/langgraph/graph-api#send) · [LangSmith Studio](https://docs.langchain.com/langsmith/studio) · [REA JavaScript applications](https://github.com/morluto/rea)
