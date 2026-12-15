# DOCX VM inputs

Run `python3 qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON` with the candidate's Python dependencies in the disposable guest. Run GitDoc with the receipt's `database` path as `DOCVERS_DB`, which defaults to `JOB_DIR/artifacts/workspace.sqlite`. `JOB_DIR/evidence/prepared-fixtures.json` records the candidate, case actions, document and version IDs, input hashes, and expected values. Paths in the receipt are relative to the job directory, except for `browser_path` and `desktop_url`, which are application routes. The guest uses the candidate's `gitdoc-pdf` helper and normal converter configuration.

The hook seeds the tracking controls under `inputs/docx-tracking/`. For the requested preview and export cases it stages `shared.docx`, `revised.docx`, or `table.docx` under `inputs/docx-preview/`. `shared.docx` uses the three-page keep-with-next fixture from the product's DOCX QA. `revised.docx` changes just the final run from `Tail two` to `Tail new` and is approved on `qa-target` under the same document. `table.docx` has a two-by-two Writer fallback table between two marked paragraphs.

## Browser preview

1. Use the graph's registered browser QA path with the scratch database and loopback app origin. Open the case's `browser_path` in the isolated browser and wait for page one to render. Check the page indicator and ordered text from the receipt.
2. Click `다음 페이지` once and capture page two with `2 / 3` visible. Check the expected lines and sample the interior ink of the `Target 123` run in the rendered page PNG for `#8C2020`.

## Browser PDF download

1. Open the case's `browser_path` in the registered browser QA session and use the browser PDF viewer's Download action. Save the download at `downloaded_pdf` and verify its page count.
2. Compare the download's SHA-256 with the retained MCP export or digest for the same candidate and input hash. If neither is available in the guest, create the reference at `reference_pdf` with the candidate's `python3 docvers.py tool export_document --json PAYLOAD`. Supply the receipt's `document_id`, `base_version_id` as `version_id`, and the absolute `reference_pdf` path as `output_path`. Record the source of the reference and both hashes.

## Browser comparison

Open the receipt's comparison `browser_path` in the registered browser QA session. Advance to position three with `다음 페이지`. Capture the aligned original and revised page threes with the visual difference highlights enabled. Confirm the `Tail two` and `Tail new` lines and preserve the screenshot and the `[3, 3]` pair from the viewer's page-alignment response.

## Native PDF and print preview

Open the receipt's `desktop_url` in the running QA app. In Version View, advance from page one to page two and capture the expected text and page indicator. Use `저장` → `PDF` to write `saved_pdf` inside the job and record the three-page file and SHA-256. Open `인쇄`, capture the macOS print preview showing three pages, then cancel the dialog.

## Writer table export

Run the receipt's `qa/vm/check_docx_table.py` action in the guest. It uses desktop bridge `save` for the PDF and original and records the PDF, text, converter trace, and original SHA-256. Open the PDF with PDFium and a second renderer such as Preview or Poppler, and confirm that all four cell labels appear in the expected grid between the two surrounding paragraphs.

## Native input

1. Open each spacing fixture in Version View and Body Edit. Capture the two target lines and compare them with `expected_lines` in the preparation receipt.
2. On `spacing-60.docx`, click in the target paragraph, move the caret with Left and Right, and drag across `Wrap`. Capture the resulting selection and caret coordinates. Capture a distinct Korean IME preedit frame and a committed frame. Undo the temporary Korean edit before testing the fixed replacement.
3. Select `Wrap` and type `Edit`. Capture Undo and Redo, save, and reopen the saved version. Verify the text and `w:spacing w:val="60"` in the saved OOXML. Compare both protected paragraphs' coordinates and RGB pixels across the original, edited and reopened frames. Collect product trace evidence for the native path.

## Compatibility preview

1. For a complete pass, run `python3 qa/vm/check_docx_fallback.py JOB_DIR CONTROL` from the candidate checkout in the guest. Use `negative`, `over-limit`, `hangul-boundary` and `ligature` as the control names. Each run records its own Version View PDF and PNG, Body Edit PNG and fallback reason, bridge traces, and original export checksum. A failed run records the individual operation errors and exits with code 1.
2. Open all four controls in the GUI and capture the compatibility previews. In `negative.docx`, try replacing `Wrap` with `Edit` and record a successful save and reopen or the explicit rejection. Verify the seeded original's bytes after the attempt.

## Negative bridge edit retry

Run `python3 qa/vm/check_docx_fallback.py JOB_DIR negative --body-edit-only` first in a freshly prepared guest, while `negative.docx` v1.0.0 is still the `main` head. This captures only `body-edit.png`, its LibreOffice backend and trace in `body-edit-result.json`. Reuse the prior Version View and original export evidence for the same candidate. A GUI save advances `main`; collect the initial bridge frame before that save.
