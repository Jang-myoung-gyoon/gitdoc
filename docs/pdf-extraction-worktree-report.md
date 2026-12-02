# PDF extraction recovery

| Reference | SHA |
| --- | --- |
| Assigned worktree HEAD and local `origin/main` | `09f609a1c5de100a8e8aff9cd5cc8a9b7042c7fc` |
| Historical candidate | `d901d2608a657888be62cdaee7a3fa160ac558ce` |
| Candidate's first parent | `cafce983bc4aa12678ac2cc78e125b305e373397` |

## Reconciliation

Compared `git diff d901d26^1 d901d26` with `git diff cafce98 origin/main`. Main already includes single-page OCR, character-range coloring ([#31](https://github.com/Jang-myoung-gyoon/gitdoc/pull/31), `7ea473d`), same-parent page moves ([#34](https://github.com/Jang-myoung-gyoon/gitdoc/pull/34), `2660175`), and Word tracked changes ([#32](https://github.com/Jang-myoung-gyoon/gitdoc/pull/32), `a26cfce`). The first-parent product patch applied cleanly. The bilingual READMEs keep the newer descriptions for other formats. The feature table keeps the original page-edit and MCP verification row and adds a separate extraction row.

| Remaining candidate changes | Verification |
| --- | --- |
| Non-contiguous pages to one PDF or one file per page | Selection is deduplicated and written in source order. Independently reopened output matches expected text, geometry, supported annotations, and rendered pixels. Existing names survive a collision and new outputs are rolled back. An extraction after a page move reads the moved revision and preserves both stored versions. |
| Embedded image PNG, body TXT, and annotation TXT, HTML, and Markdown | Checked embedded resolution and alpha, UTF-8 text in page order, annotation content, and literal rendering of annotation text in markup formats. |
| Selected-page OCR | Deterministic recognition fixtures verify searchable text, matching rendered pixels, and one draft for the selection. A failed page leaves revision history intact. |

The [public open PR snapshot](https://github.com/Jang-myoung-gyoon/gitdoc/pulls) listed six Hangul PRs (#7–#12). It predates the assigned base. Scanned unmerged commits reachable from the checkout's `refs/remotes/origin` for extraction entry points using `git log -G`. These refs had no matching changes for page export, PNG, body TXT, annotation summary, or selected-page OCR. The PDF refs in that snapshot of the local clone cover object editing (`516865f`), text color (`320c11b`), and text editing (`c5a7825`). Live confirmation of the complete open PR list and remote main was unavailable. The shell read failed at GitHub DNS resolution and the public API did not return current results.

## Reproduction

Run from the assigned worktree with a project Python environment containing the desktop and local document-tool test dependencies. The verification used Python 3.12 and pypdf 6.21.4.

```sh
mkdir -p "$PWD/.build/pdf-recovery/tmp"
export TMPDIR="$PWD/.build/pdf-recovery/tmp"
export DOCVERS_DB="$PWD/.build/pdf-recovery/synthetic.sqlite3"
export CARGO_TARGET_DIR="$PWD/.build/pdf-recovery/target"
export DOCVERS_PDF_EDITOR="$CARGO_TARGET_DIR/debug/gitdoc-pdf"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_INCREMENTAL=0
export PYTHONDONTWRITEBYTECODE=1

cargo build --offline --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-pdf
cargo test --offline --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop screen::tests::
cargo test --offline --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop pdf_text_tools::tests::

python - <<'PY'
import unittest
from unittest.mock import patch

loader = unittest.TestLoader()
with patch("preview.requires_poppler", return_value=False), \
        patch("document_render.requires_poppler", return_value=False):
    suite = unittest.TestSuite()
    for pattern in ("test_pdf_*.py", "test_mcp_document_tools.py", "test_browser_workspace.py"):
        suite.addTests(loader.discover("tests", pattern=pattern))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
PY

git diff --check
git diff HEAD
git diff --no-index -- /dev/null desktop/pdf_exports.py
```

All 48 targeted Python tests passed against synthetic files and databases, including the JSON-lines bridge, the browser export route, and in-process document-tool handlers. The native binary built offline. Eight screen tests passed, with one existing converter-dependent test ignored. Both native PDF text tests passed. The screen tests exercised selection and save requests with a test picker. OCR recognition was simulated and installed recognizers and foreground desktop interaction were outside this run.

Three additional Word tracked-change tests passed. The converter-dependent canvas test ended with `sandbox-exec`/LibreOffice exit 71 on both the recovered worktree and an unmodified archive of the assigned base. Local logs, the synthetic test runner, `first-parent.patch`, and `recovered.patch` are under `.build/pdf-recovery/`.

## Automatic handoff

The existing graph code and configuration are preserved. Ran the following from the worktree with a Python environment containing LangGraph. All four local tests passed, covering stale receipt rejection, duplicate-scan handling, existing PR reuse, and exact SHA routing with mocked delivery.

```sh
PYTHONPATH="$PWD/dev/langgraph:$PWD/dev/langgraph/tests" python -m unittest -v \
  test_handoff.HandoffTests.test_changed_or_incomplete_receipts_are_rejected \
  test_handoff.HandoffTests.test_repeated_scan_reuses_one_delivery_thread \
  test_handoff.HandoffTests.test_exact_existing_pr_is_reused_and_no_push_is_attempted \
  test_handoff.HandoffTests.test_handoff_graph_passes_the_exact_pr_to_delivery
```

The graph owns the result commit and the normal automatic handoff after integrated validation.
