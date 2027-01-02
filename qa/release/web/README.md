# Installed browser and MCP release QA

Run on an isolated macOS or Windows QA host. Supply the GitDoc installation tree from the candidate's DMG or EXE and the expected installer hash, commit and version from the release controller. The runner checks the actual installer hash and the installed engine's version marker. The controller must verify the installer signature, build provenance and association between the installer and install tree. The runner uses the installed GitDoc Python, viewer entry point and MCP server.

Provision Node.js, Playwright and its Chromium build ahead of the run. Use the standard Playwright cache or pass `--browser-cache`. DOCX preview requires local LibreOffice. Use its standard location or pass `--soffice`. Provision Poppler for previews that require it and pass `--pdftoppm` if installed elsewhere. On macOS, the viewer runs its converter through `sandbox-exec`, so the QA host must allow the viewer to apply that converter sandbox. No downloads are performed by the runner. Use an offline QA host. Playwright permits page requests to the isolated loopback viewer only.

```sh
"$installed/Contents/Resources/python/bin/python3" -E -s -B qa/release/web/run.py \
  --installed "$installed" --package "$dmg" \
  --commit "$commit" --version "$version" --package-sha256 "$package_sha256" \
  --desktop-handoff "$handoff" --output "$new_results_directory"
```

On Windows, use `<install>\python\python.exe`, the installation root and its candidate EXE. If Playwright was provisioned elsewhere, pass `--node-path <node_modules>`. Use `--rehearsal` in place of the handoff to seed a synthetic comparison through the installed MCP server. A report with mode `rehearsal` is ineligible for release approval.

## Installed QA controller

The controller invokes `run.py --context <context.json> --result <web.json>`. The driver uses the installed Python and writes the gate cases `web.docx.compare-saved`, `mcp.stdio.edit-reopen` and `web.viewer.print`. The gate fragment adds timestamps and SHA-256 digests for the evidence files. Detailed browser and MCP results are in `web-driver/report.json`. The print check uses its own synthetic PDF, HWP and XLSX workspace and retains verified original-size PDFs, Chromium print PDFs and `/print-dialog.pdf` responses under `print-driver/`. `print.log` records each response's page count, paper sizes, text and paper-bounds result. The same run scrolls the HWP comparison at 640 × 420 and writes `hwp-comparison-scroll.json`. A missing output fails the case. Safari system-dialog measurements are recorded by the Safari QA cases. A recorded failure or block still yields a successful driver process exit so the controller can read the fragment.

In controller mode, the desktop driver writes the handoff after saving and reopening the DOCX and verifying its evidence. The handoff includes `document_id`, `base_version_id`, `target_version_id`, `base_sha256`, `target_sha256`, `branch` and `expected_text`. It must identify the same build and synthetic database as the controller. The desktop fixture begins with a blank DOCX and saves `left new right` with only `new` bold. The viewer checks both downloaded contents and their desktop digests. The independent stdio case edits one cell in a two-row CSV and checks the unchanged cells, both versions after a fresh session and rejection without any version or branch change. A missing or invalid handoff blocks the comparison and leaves the MCP checks runnable.

A browser pass requires PNG screenshots of the desktop comparison, version links, the original and saved readers with their download menus and history dialogs, rendered preview, both narrow viewports and both overflow menus, plus the Playwright trace ZIP. The recorded screenshots must match the viewports used during the run, and the ZIP must contain browser events. The controller records missing or invalid evidence as a browser block and still emits the MCP result. Failed preview responses include the viewer's per-endpoint error when available.

Release Actions sets up Node 22.21.1 on both runner platforms. The controller installs Playwright 1.63.0 and its Chromium in the runner's disposable workspace and passes the absolute Node executable, `NODE_PATH` and `PLAYWRIGHT_BROWSERS_PATH` to the isolated browser run. Setup failures block the web gate and appear in `browser-setup.log`. A successful launch records the runtime versions in `web-driver/playwright.log`. When LibreOffice is unavailable or macOS rejects the installed engine's converter sandbox, the runner attaches `preview-preflight.log` and records the preview as blocked. It still runs browser navigation, downloads and responsive controls if the viewer can bind loopback.

The development graph's separate `browser` profile runs `tests/test_browser_scroll.cjs` against the source viewer with the product guard, in-memory versions and synthetic Hangul previews. The worker needs the repository's Python dependencies, Playwright with Chromium and a loopback listener. Physical Hangul rendering runs in the isolated engine contracts.

## Source local listener contract

Build `apps/local-web/Cargo.toml` and run `python -B -m qa.engine_contracts.product_tests --command -- python -B -m qa.release.web.check_axum_contract PATH_TO_BINARY` from the checkout. Use a host that can bind loopback and add `--port` if the default test port `48796` is occupied. Each listener starts with the same synthetic in-memory repository. The [replay](check_local_contract.py) checks both servers' HTTP responses and the Rust dispatch trace.

## Standalone desktop handoff

After saving and reopening the synthetic first-slice DOCX, close the desktop test session. Give the runner a JSON manifest and the isolated synthetic database under the same directory. Include SQLite sidecars if the desktop process left them. The runner opens the DB read-only and uses SQLite backup so the web viewer and MCP fixture reads share one disposable snapshot with the original document, branch and version IDs intact. The independent MCP edit and rejection checks use a separate synthetic database. A tool inventory or roundtrip failure therefore leaves the browser handoff available for verification. All app state, downloads and generated DOCX files are discarded on exit.

```json
{
  "synthetic": true,
  "database": "documents.sqlite3",
  "commit": "<full candidate commit>",
  "version": "<X.Y.Z>",
  "package_sha256": "<candidate installer SHA-256>",
  "document_id": 1,
  "original_version_id": 1,
  "saved_version_id": 2,
  "original_sha256": "<SHA-256 of original DOCX captured before editing>",
  "title": "GitDoc QA Range",
  "prefix": "Before ",
  "selection": "Selected",
  "suffix": " after"
}
```

Use a single body paragraph of plain text. Save an edit that applies bold only to the selection. The comparison uses the exact supplied IDs and the two version-specific links. The browser downloads are checked for their stored digests, the original pre-edit digest, the full text and explicit bold at every character. It is valid for the saved version to be a pending or approved child of the original.

## Results

Read `report.json` in the newly created output directory. Each case has `case_id`, `target`, `status`, `commit`, `version`, `package_sha256`, `evidence` and `failure_kind`. The runner exits nonzero for failed or blocked cases. Evidence paths are relative to that directory.

| Case | Verified behavior |
| --- | --- |
| `web.docx.compare` | Library search, version-history comparison, exact workspace and version IDs, comparison and individual reader headers, version-specific links, active history entry for each opened version, downloads and DOCX integrity |
| `web.docx.preview` | Exact version metadata, one-to-one page alignment, version-specific PNG responses, equal-size pages displayed side by side and a rendered pixel difference from the saved edit |
| `web.docx.responsive` | Reader toolbar fit at 390 and 320 px, history dialog, overflow menu screenshots, highlight toggling, zoom within the reader and return to the library |
| `mcp.stdio.tools` | Installed JSON-RPC handshake and paginated tool inventory against `mcp-tools.json` |
| `mcp.docx.roundtrip` | Synthetic DOCX registration, read, edit, fresh stdio session, version list and reopening both versions |
| `mcp.docx.reject` | Invalid edit operation returns an error and leaves history and branch state intact |

Keep the screenshots, trace and logs with the JSON report. The report records completed version link and download steps, fitted and enlarged reader dimensions, and the observed status of metadata, alignment and PNG responses. It retains those observations if a later assertion in the case fails. If the failure screenshot itself fails, the report keeps the original assertion and records a separate screenshot error. A browser timeout preserves completed assertion failures and their evidence. Other browser cases are blocked when the run cannot finish. A viewer startup or Chromium launch failure blocks browser verification and preserves the resolved fixture IDs, both version digests and the independent MCP results. If paired rendering fails after the comparison loads, the runner still exercises the responsive toolbar, dialogs and library navigation. The responsive case remains blocked if those checks pass because overlay toggling and zoom require both previews. To verify the browser slice, the QA host must allow the packaged viewer to bind a loopback port and Playwright to launch Chromium.

If the host blocks loopback or browser startup, use the socket-free route check for diagnosis. It seeds the handoff through real MCP stdio, takes the same read-only SQLite backup and exercises the viewer's library, history, comparison and download routes through its Flask test client. It also checks that a handoff with the wrong installer digest is rejected.

```sh
"$python" -E -s -B qa/release/web/check_routes.py "$python" "$installed/Contents/Resources/app"
```

Use `<install>\app` for the installed engine on Windows, or pass the repository root to check source routes with the required Python dependencies. Add `--desktop-fixture` to exercise the controller handoff with an approved revision and a blank original. Add `--stdio` to check the complete observed tool list and both edit, reopen and rejection fixtures. Add `--render-preview` on a host with the converters available to check page alignment and decode both PNG responses through Flask. The route check produces no release report. Browser interactions, screenshots and traces require the installed Playwright run.

Update the tool inventory when MCP tool registration changes. Follow-up coverage includes other formats and MCP operations, web write actions, other browsers and physical mobile devices. Hub and external services require separate QA.
