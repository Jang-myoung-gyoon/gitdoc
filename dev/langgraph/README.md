# GitDoc development workflow

Submit product changes and editor capability studies to `gitdoc_workflow` using the latest `origin/main`. The project conversation is used to improve or supervise the graph and answer project questions. Record the thread link and base SHA before implementation. Pass existing patches and research receipts into the graph so its assigned worktrees can continue them.

For graph changes, verify the exact candidate commit locally against current `origin/main` and roll it out to the operating workers before the GitHub merge. Switch idle workers or workers at a compatible checkpoint. Keep their checkpoint storage, ports, and permissions, record the previous and launched commit, and verify the resumed server can read the existing runs. Restore the previous worker revision if startup or checkpoint validation fails. The remote merge follows the usual required GitHub checks, and subsequent graph work starts from the latest `origin/main`.

Run the local graph in LangSmith Studio or the terminal. Each new run refreshes GitDoc's official `origin/main` and pins the fetched commit and uses a dedicated branch and worktree per feature. A refresh failure blocks the new run. Existing runs keep their original base. The GitDoc checkout used to start the graph stays available for other work.

| Stage | What runs |
| --- | --- |
| Design | Accept the task and independent assignments. Each assignment specifies its role, scope and test profile. Request technical evidence before handing off the design. |
| Implementation | Available roles are desktop UI (`ui`), feature logic (`logic`), web (`web`), MCP and skills (`mcp_skill`), and LLM integrations (`llm`). Configured Codex CLI workers run in parallel. Manual mode supplies the same worktrees for external implementers. |
| Verification | Check committed feature heads in separate snapshots. Integrate verified commits on a candidate branch, then check the combined commit with the selected profiles in parallel. Failed checks return the relevant assignments to implementation. Integration conflicts return the affected plan to implementation with the conflicting paths. |
| Release preparation | Feature runs produce a verified candidate and can rehearse macOS packaging. A merge queue verifies and merges the selected feature PRs on GitHub. Batch runs then review an integration PR, merge it after its checks pass, check the merged SHA, build signed release artifacts, then publish and verify the release. |

Feature implementation runs produce review candidates. The configured delivery worker can queue verified candidates as they are ready, then release accumulated changes in a separate batch or continue into an approved batch from the same queue run. A batch reaches `released` only after GitHub shows the approved integration PR merged, the exact merge SHA has passed release checks, and the public release, platform assets and Sparkle feed can be reopened.

## Start locally

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[studio]'
cp .env.example .env
.venv/bin/python -m gitdoc_dev_graph demo
.venv/bin/langgraph dev --host 127.0.0.1 --port 2024 --no-browser
```

Select `gitdoc_workflow` in Studio Graph mode to see the four collapsed stages. Expand a stage for its agents and checks. View a thread at `http://127.0.0.1:2024/gitdoc-progress?thread=<Studio-thread-ID>` for a status strip, elapsed clock, completed role count and failure details. `gitdoc_development` remains available for older threads. Studio access may require a LangSmith session. A restart leaves Git worktrees and commits on disk. Close any open editors before removing completed worktrees with `git worktree remove`.

Open `/gitdoc-progress` without a thread ID to see runs from all configured local worker servers. The dashboard groups delivery and implementation, shows the current stage and implementation roles, and links to each run. It refreshes the overview every 10 seconds while it is visible. The default pools use ports 2029 and 2030 plus the current Agent Server. Set `GITDOC_DEV_PROGRESS_PORTS` to a comma-separated list of local Agent Server ports for a different setup (for example `2024` for a single server). Select a worker heading to see its role and running, assignment-waiting, or resumable runs. Set `GITDOC_DEV_GARBAGE_COLLECTOR_URL` and include its port to show garbage collection alongside delivery and implementation. When active delivery and implementation ports differ from the defaults, the old ports are shown under history.

Set `GITDOC_DEV_ROOT` to the GitDoc checkout with the official GitDoc repository configured as `origin`. The graph fetches `main` before planning each new task. Set `GITDOC_DEV_PYTHON` to the interpreter containing GitDoc’s dependencies. `GITDOC_DEV_WORKERS=codex` enables independently running, workspace-write Codex CLI workers using the operator’s configured CLI login. Only opt in on a trusted local checkout. The default is an implementation interrupt; commit the changes in the paths under `work_paths`, then resume with `{"action":"ready"}`. A role must include actual committed changes. Candidate and review paths are in the thread state.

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

The `docs`, `python`, `desktop` and `browser` profiles check whitespace and, when selected, run GitDoc’s Python regression, Rust desktop test or Playwright browser suite. Each command uses a temporary database. Install the relevant tools and dependencies on the host first. Set `package_macos` on Apple Silicon to exercise the existing macOS package and smoke scripts, then verify the local DMG. A syntax and clean-checkout preflight runs first. The private macOS cache in `~/Library/Caches/GitDoc/LangGraph` groups Rust dependencies by repository, toolchain and lockfile. The app binaries are rebuilt if the candidate SHA changes. The installer and its smoke tests still run on the selected SHA. This rehearsal uses no production signing identity. Windows installer verification runs through the existing Windows release workflow.

Resume a rework interruption with `{"action":"retry"}` or `{"action":"cancel"}`. Automatic runs allow 12 retries after the initial attempt by default. Set `max_retries` from 0 to 30 in the Studio input. When a run reaches the limit, approval starts another block at the same retry setting. Each retry goes through implementation and verification again before the release handoff. A recognized transient package transport or disk-image error retries packaging up to three attempts for the same candidate, while preserving its verification and local merge. Repeated verification or packaging-source failures without new changes pause with the failing checks, repeat count and changed roles. Missing tooling or a timeout requests review. When verification and local packaging receipts match the candidate, the handoff finishes automatically. Continue independent work when a separate release authorization or environment decision is outstanding.

## Merge reviewed feature PRs

Start a `gitdoc_workflow` thread with a list of GitDoc PRs in merge order. Pin each tested HEAD. For a stacked PR, include its parent earlier in the same list:

```json
{
  "merge_queue": [
    {"pull_request": 98, "head_sha": "0123456789abcdef0123456789abcdef01234567"},
    {"pull_request": 99, "head_sha": "abcdef0123456789abcdef0123456789abcdef01", "parent_pr": 98}
  ]
}
```

The regression workflow always classifies the PR merge-base diff or the main push range. Missing history and unknown source paths run the full matrix. Office/Hangul and PDF regressions run independently, and the required gate checks every selected job. The graph recognizes this gate from the exact workflow attempt and keeps requiring the legacy updater run for commits before the transition.

The Linux Office job builds a pinned image from the Ubuntu snapshot in `.github/ci/office.Dockerfile`. The cache key includes the image recipe, package setup and Python requirements. A passing `main` job seeds the exact cached image for later PRs. On cache misses the job rebuilds the image. Package list and install failures retain separate logs. The job records Word, slides, spreadsheet and shared regression durations while retaining cross-format coverage.

The queue confirms that each merged PR is present in `main` and waits for the regressions on its exact merge commit before any next merge. Before a PR is merged, an independent PR can advance while a different PR is blocked by its own checks. It requires current GitHub mergeability and the change-scoped regression workflow on the exact PR HEAD targeting `main`. A stacked PR can be retargeted to `main` after its approved parent merges. Its branch-target checks run again. Studio shows PR and CI links while external GitHub checks run. Resume with `{"action":"refresh"}` to pick up their results. A changed HEAD requires a new queue input. A merge-only queue finishes at `features_merged`.

Set `GITDOC_DEV_GITHUB_WRITES=1` on the trusted loopback server for live execution. Given the explicit queue and an exact passing HEAD, the graph retargets and merges automatically using the verified repository owner credential. On a read-only server, the same queue displays readiness and blockers.

Live delivery uses that same verified owner credential while discovering and inspecting the queue. This keeps large queues and completion-triggered refreshes off GitHub's anonymous API quota. Read-only servers use the public API by default. A trusted loopback preview can set `GITDOC_DEV_GITHUB_OWNER_READ=1` to read with the verified owner identity while writes remain disabled.

Add a separately approved `release_batch` to the same input to continue into packaging and publication once all queued features are merged. The batch PR must still pass its checks and contain the actual feature merge commits before its automatic merge. If preparing the batch PR requires those merge commits, run the merge-only queue first, then prepare the batch PR.

Start a delivery-only thread with `{"discover_merge_queue":true}` when no PR list is specified. It snapshots open ready-for-review PR heads in this repository, in creation order. Repeat discovery for any remaining PRs after the current queue. For a non-main base, its current head must be reachable from main before a retarget. The graph verifies the base again before writing, then checks for workflow runs created after the base change. It can retarget other eligible PRs during main CI and waits for that main CI before the next actual merge.

## Wake delivery on GitHub Actions completion

Keep the graph server on loopback. Forward only `POST /gitdoc-actions-completed` from an HTTPS webhook receiver that your GitHub repository can reach. Subscribe the repository webhook to Workflow runs and provide the same shared secret as `GITDOC_DEV_ACTIONS_WEBHOOK_SECRET` in the local agent environment. Set `GITDOC_DEV_AGENT_URL` to its loopback address. The receiver validates the GitHub signature and matches the completed SHA to an interrupted delivery thread. It sends only a refresh action. The delivery graph gets authoritative check results from GitHub after waking. While checks are running, review or retarget other PRs, inspect failures, or advance independent work. Studio refresh remains available for missed deliveries.

The GitDoc progress page's Agent Instructions tab describes the four stages and delivery rules.

## Give delivery the first worker slot

Reserve one Agent Server worker for GitHub merges, release batches and Actions completion. Run implementation on a separate Agent Server. New requests go through the submission command so delivery never waits for an implementation slot.

```sh
.venv/bin/python -m gitdoc_dev_graph submit task.json
```

By default the command sends merge queues, queue discovery and release batches to the delivery server on port 2029. It sends feature work, including local packaging rehearsals, to the implementation server on port 2030. It prints the assigned server and GitDoc progress link. Set `GITDOC_DEV_DELIVERY_URL` or `GITDOC_DEV_IMPLEMENTATION_URL` in the submission process if the local ports differ. When submitting directly in Studio, select the corresponding server. The Actions completion relay must point to the delivery server, and the server keeps the existing review and check requirements. GitHub schedules hosted Actions jobs independently.

## Recover failed delivery checks

When GitHub reports that its hosted runner never acquired a required main job, the write-enabled delivery server automatically reruns the affected workflow's failed jobs on the same SHA. It confirms that every unsuccessful job in that workflow has the runner-assignment annotation and that the attempt is still current. It allows three automatic retries and then leaves the failure visible. Code failures and cancellations without that annotation follow the ordinary recovery path. The delivery run yields its worker until the next completion signal.

Process every ready PR in the delivery queue. After a merge, verify the exact main commit before continuing. Record the PR, SHA, failed jobs, and log URLs on a failure. For a code or configuration problem, send an implementation request through the workflow and verify the fix. Refresh the queue with the tested replacement PR head. Recover a failed main check before resuming the rest of the queue. If a repair PR fixes a failed main commit, start the refreshed queue with that item’s `main_recovery_sha` set to the tested repair commit. The graph requires it to be the current GitHub main tip, descend from the original merge, and have passing main checks. Retry the failed jobs on the same SHA only for an identified transient failure. Keep working through recoverable failures until the required checks pass. A release source fix uses a new validated batch and keeps existing tags immutable. The progress page shows failure receipts and the recovery action. Send Studio decision reports only when the owner must resolve permissions, signing, or release scope.

## Read a deployment decision report

Open the **판단 보고서** tab on a thread's GitDoc progress page for decisions only the repository owner can make. This includes changing a selected PR or target and choosing a different release version when an existing tag conflicts. Each report records the observed evidence, the links examined, and the remaining decision. Routine merges and publications, CI waits, and technical failures that the agent can investigate, retry or fix stay on the progress tab. Earlier reports are retained in the thread state for audit.

## Clean up after verified merges

After a verified live merge queue or public release finishes, the delivery graph wakes the
configured collector and submits one preview per completion. The collector checks its own
inventory and permissions. A collector connection failure is recorded with the completed
delivery so it can be investigated without repeating the merge or release.

When the operating graph commit changes, record both revisions and page through every
worker's tasks. Match active, queued, interrupted, failed, and unhanded candidates to
their checkpoints, worktrees, commit SHAs, dependencies, and GitHub status. Retain
completed and cancelled records as history. Back up checkpoints and switch active
workers at a safe boundary. Migrate only tasks that need the new routing, using the
existing IDs and commits where possible. A necessary replacement must link to the
original and carry forward its candidate without starting a duplicate. Reconcile the
inventory again on the new runtime and confirm routing, CI wakeups, and handoffs.
Record pending external conditions and ask the owner only for required decisions.

A live merge run cleans completed Codex worktrees and branches once GitHub confirms the merge and its exact `main` regressions pass. Local cleanup uses Git's regular worktree removal and keeps the local branch ref. It skips worktrees with tracked changes, untracked or ignored files, locks, an active process, or ambiguous history. A read-only preview has no cleanup side effects.

GitHub cleanup considers `codex/` branches whose merged PR targets this repository's `main` and whose remote HEAD still matches the merged PR. Protected branches and branches used by open PRs or retained local worktrees are kept. The graph preserves release branches and their local worktrees, including branches explicitly targeted by a GitHub release and branches whose HEAD matches a release tag. It skips cleanup if it cannot verify release retention. Mark a PR with the `keep-branch` label or list exact branch names in the server's comma-separated `GITDOC_DEV_KEEP_BRANCHES` setting. The progress page records removal counts and the reasons remote branches were retained.

## Release an accumulated batch

Prepare a reviewed integration PR targeting GitDoc `main`. It must contain the merge commits of at least two feature PRs added since the previous stable release. It must also set the desktop manifest to the intended stable tag version. Start a new `gitdoc_workflow` thread with input like:

```json
{
  "release_batch": {
    "pull_request": 100,
    "feature_prs": [98, 99],
    "head_sha": "0123456789abcdef0123456789abcdef01234567",
    "tag": "v0.1.9",
    "notes": "Release notes approved for this batch."
  }
}
```

The graph reads GitHub on each refresh. It waits for the reviewed PR and its required checks, then verifies the exact merge SHA on `main` and its regression checks. On a version tag, the packaging workflow also runs the updater suite and gates publication on both installers and that suite. Publication verifies artifact and uploaded asset digests before opening the public release and its Sparkle feed. A failed or pending GitHub check stays visible at its URL and never changes the approved SHA.

For live GitHub writes, set `GITDOC_DEV_GITHUB_WRITES=1` and set `GITDOC_DEV_APPROVED_BATCH_SHA256` to the output of `.venv/bin/python -m gitdoc_dev_graph batch-fingerprint approved-batch.json`. The local approval binds the PR list, commit, tag, and release notes to that one batch. Keep the server on loopback. The tested integration PR merges automatically within the selected batch. The annotated tag and publication each require `{"action":"approve","phase":"tag","sha":"<the displayed SHA>"}` with the corresponding phase and SHA. Use `{"action":"refresh"}` after CI progresses. All writes verify the repository and owner account from the repository-scoped Git credential. An existing release or tag for a different revision stops the run.

## Stage model assignments

Design uses `gpt-6.2-astra`. Implementation, verification, deployment preparation and REA interpretation use `gpt-6.2-sol`. The worker and public search subprocess pass the model explicitly. Stage notes supplement deterministic REA and test receipts. They do not authorize GitHub writes or change the pass/fail decisions. Set `GITDOC_DEV_STAGE_ADVICE=0` to isolate deterministic QA; automatic workers still explicitly use Sol. Design evidence proceeds without manual intake approval in automatic mode.

## Supervise independent runs from one conversation

Start the loopback server with `langgraph dev --n-jobs-per-worker 3` to allow independent runs to execute concurrently. Keep dependent roles in one request. Write independent feature requests as a JSON array and submit them from the same operator conversation:

```sh
.venv/bin/python -m gitdoc_dev_graph.supervision --url http://127.0.0.1:2024 submit jobs.json
.venv/bin/python -m gitdoc_dev_graph.supervision --url http://127.0.0.1:2024 decisions
.venv/bin/python -m gitdoc_dev_graph.supervision --url http://127.0.0.1:2024 answer THREAD_ID ROLE 'Owner decision'
```

The supervisor lists only current structured owner questions. Answering resumes only the selected thread and role. The progress page also shows its pending question and choices. Tests for completed roles can run before their dependent integration waits. Keep supervising other runs when a decision is pending.

## Research in design and implementation

The research node returns separate evidence records to the requesting stage and role. Add `"design_research":[{"kind":"web","query":"Official PDFium documentation for page object fill color"}]` to the initial input. Review the results in `evidence.design`, then resume with `{"action":"proceed"}` or request another item with `{"action":"research","request":{"kind":"rea","artifact":"fixture.asar"}}`.

During manual implementation, use `{"action":"research","role":"ui","request":{"kind":"web","query":"Official accessibility guidance for a text color control"}}`. Automated workers can return the same kind of request via their response schema and continue when the graph supplies the receipt. A failed or unavailable provider produces a failure receipt. It does not manufacture evidence.

- Set `GITDOC_DEV_WEB_SEARCH=1` for public technical queries through Codex CLI search. Supply public search terms only.
- Set `GITDOC_DEV_REA` to a compatible installed REA CLI and `GITDOC_DEV_REA_ARTIFACTS` to an operator-approved local directory. Use a relative path inside that directory. ASAR inputs retain the Electron analysis. Apple `.app` bundles return Info.plist evidence, Android APK and iOS IPA inputs return package inventory and an application graph when the installed REA supports projection, and other install files or directories go through REA's generic artifact or desktop inspection. A missing projection is reported with the inventory. Evidence includes the observed SHA when supplied by REA, the type of inspection, and its limits. Static receipts do not establish runtime behavior. Native process observation and live browser extraction use separate workflows.
- Keep `LANGSMITH_TRACING=false` for local task data. The optional tracing example masks inputs, outputs and metadata. Treat provider output as reference evidence, including its stated limitations.

Run focused regression tests with `.venv/bin/python -m unittest discover -s tests -v`. The terminal demo creates and removes a separate synthetic repository. It models the worktree, verification and approval path without changing your GitDoc branches.

[LangGraph parallel workers](https://docs.langchain.com/oss/python/langgraph/graph-api#send) · [LangSmith Studio](https://docs.langchain.com/langsmith/studio) · [REA JavaScript applications](https://github.com/morluto/rea)

### Verified candidate handoff

On the delivery Agent Server set `GITDOC_DEV_GITHUB_WRITES=1`, its
`GITDOC_DEV_DELIVERY_URL`, and `GITDOC_DEV_HANDOFF_SOURCES` to the comma-separated
loopback URLs of trusted implementation servers. All workers must share the Git
objects for the local GitDoc checkout. The delivery server scans completed
verified candidates every 30 seconds and creates one delivery thread per source
thread and candidate SHA. The delivery thread uses the configured repository owner
to publish a feature PR and enters the usual GitHub check and merge gate. It does
not create a release batch, version tag, or release.

For a request to update an existing PR, set `handoff_pr` to the PR number
(`pull_request`) and verified `head_sha`. Record the original instruction's
timestamp as `instruction_at` (ISO 8601 with time zone) when known. Git commit
and PR update dates alone do not establish when an instruction was given.
Conflict reconciliation runs in a detached worktree, compares the relevant
instructions and changes, and repeats the candidate's local verification
profiles before pushing. Unresolved conflicts and stale existing PR heads are
recorded on the individual delivery card.

Use `python -m gitdoc_dev_graph handoff-pending --legacy --preview` to inventory
finished candidates from older servers. After reviewing the candidates for
duplicate or superseded work, submit the relevant sources without `--preview`.
For normal intake, omit `--legacy`. Existing PR and branch receipts allow safe
retry after a lost response.

### On-demand workers

Keep the delivery server online. Configure the implementation and collector
LangGraph directories on delivery using the commented
`GITDOC_DEV_ON_DEMAND_*_DIR` settings in `.env.example`. Shared worker URLs
must point to distinct loopback ports. CLI operators submitting new feature
work through the configured delivery server enable `GITDOC_DEV_ON_DEMAND_SUBMIT=1`.
The collector's change detector calls `on_demand.wake(delivery_url, "garbage_collector", collector_url)`
only after finding a new plan, before submitting its graph run.

On-demand processes keep their existing checkpoint directories. They stop
after 90 seconds of inactivity once their server reports no busy run.
The overview remains available from delivery and identifies parked workers.
Disable legacy always-on launch jobs for these ports when switching ownership.

### Recover previous runs

The delivery server periodically checks configured handoff sources and its own
checkpoints. It retries known transport failures at verified read/check nodes,
or refreshes a delivery checkpoint when the exact main CI receipt passed.
Cancellation, product decisions, and ambiguous checkpoints stay untouched.
Recovery uses the existing thread and records a bounded retry receipt.
Before parking implementation, delivery confirms that finished verified
candidates were offered to handoff.

Run `python -m gitdoc_dev_graph recover --legacy --preview` to locate old
candidate commits. An old candidate can be handed off only if its scope is
disjoint from changes on current main, open PRs, and peer candidates. Overlapping
work remains available for integration review. After inspecting the preview,
`recover --legacy` applies the same checks and submits eligible candidates.


The **Agent graph** tab shows live implementation, verification, delivery,
design, REA, and maintenance stages. Waiting runs remain at the stage
entrance, running runs move around the stage, and an observed stage change
moves along a connection. Select a task point for its current status and
run details. The graph follows reduced-motion preferences.
