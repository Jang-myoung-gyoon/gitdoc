# GitDoc VM inputs

Run `python3 qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON` with the candidate's Python dependencies in the disposable guest. Run GitDoc with the receipt's `database` path as `DOCVERS_DB`, which defaults to `JOB_DIR/artifacts/workspace.sqlite`. `JOB_DIR/evidence/prepared-fixtures.json` records the candidate, case actions, document and version IDs, input hashes, and expected values. Paths in the receipt are relative to the job directory, except for `browser_path` and `desktop_url`, which are application routes. The guest uses the candidate's `gitdoc-pdf` helper and normal converter configuration.

With no case list, the hook prepares PPT, DOCX reflow, DOCX tracking, shared DOCX preview and DOCX table fixtures. An explicit list selects the named cases and can include DOCM, DOC, ODT and Hangul recipes in the same workspace. On retry, the hook keeps recorded Word fixtures and refreshes an unfinished pinned Writer preflight when its prerequisite was unavailable.

Tracking controls live under `inputs/docx-tracking/`. For DOCX preview and export cases the hook stages `shared.docx`, `revised.docx`, or `table.docx` under `inputs/docx-preview/`. `shared.docx` uses the three-page keep-with-next fixture from the product's DOCX QA. `revised.docx` changes just the final run from `Tail two` to `Tail new` and is approved on `qa-target` under the same document. `table.docx` has a two-by-two Writer fallback table between two marked paragraphs.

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

For `mcp.docm.table-writer-fallback`, use the arguments in that case's `action`. The same script calls the local MCP `export_document` tool for PDF and DOCM, with a private preview cache to force a Writer attempt. The DOCM contains labeled cells and inert VBA parts. Compare the PDF grid in both renderers and confirm one successful Writer call. If Writer refuses the file or cannot start, retain its error, converter trace, and the matching original hash. The case remains incomplete until the Writer grid has been observed.

## DOCM native save and print

Open `desktop_url` in the running guest QA app. Use the [native PDF and print preview steps](#native-pdf-and-print-preview) on `macro.docm` v1.0.0. Capture `2 / 3` and `작업 Target 123`, save `native.pdf`, and compare its SHA-256 with the MCP reference as in [Browser PDF download](#browser-pdf-download). In PDFium and Preview or Poppler, check all three pages, their order, the mixed Korean and Latin text, the colored run, text extraction, and the bookmark count. Capture the three-page macOS print dialog and cancel it. The `target` deep link opens the separately approved `qa-target` revision, with `작업 Edited 123` on page two.

## DOCM browser preview and download

Open `browser_path` through the registered browser QA path on the job's loopback viewer. Advance once and capture `2 / 3`, the receipt's ordered lines, and the colored `Target 123` run. Choose **더보기 → 미리보기 PDF 열기** in the viewer to open the PDF at `pdf_path`, download it to `downloaded_pdf`, and apply the [Browser PDF download checks](#browser-pdf-download). Check the ordered pages, Korean text extraction, colored run, and bookmark count with PDFium and Preview or Poppler. If comparison is assigned, use `target.comparison_path` and observe `작업 Edited 123` on the target side at page two.

## DOCM pinned Writer baseline

In the disposable arm64 guest, the preparation hook checks `DOCVERS_SOFFICE` or the executable from normal GitDoc converter discovery. It runs Writer with `--headless --version` under the product converter sandbox with a fresh product profile and checks the exact build's native arm64 slice. The case's `writer_preflight` records the selected source and executable SHA-256, version output and observed build, and the failing step when applicable. Proceed with Writer inputs only when it reports `status: ready`.

If the receipt reports `pinned_writer_unavailable`, retain the observed build or launch diagnostic. The graph needs a trusted macOS arm64 artifact for LibreOfficeDev `26.8.0.0.alpha0` build `2c87e51eeaa2b413ff4ae097b2705eea1995d8e5` or a build from that exact LibreOffice/core commit on an approved Apple Silicon builder. Record the artifact source and package SHA-256 before provisioning, supply the absolute path to the guest's `soffice` via `DOCVERS_SOFFICE`, and repeat the hook for this case. The fixture receipt remains prepared while the Writer prerequisite is outstanding.

To investigate the recorded load failure, first run `docm_types_namespace_control` (`types-default-namespace.docm`) through the pinned Writer. Only the namespace spelling in `[Content_Types].xml` differs from `macro.docm`. Record its input SHA-256, exit code, load diagnostic and PDF page count if produced. Reuse the existing `docx_control` and `docm_opc_control` evidence where applicable. If additional control exports are needed, keep them separate using each control's file, hash and, for DOCM, its registered version.

For the parity comparison, use the exact original `file` and `sha256` for both the candidate's MCP `export_document` and the preflighted Writer. Use a fresh product preview cache for each MCP sample. With the pinned fonts, use `office_profile` and `run_office_converter` from `gitdoc.adapters.documents.external_tools` for each independent headless `--convert-to pdf:writer_pdf_Export` sample. The product profile turns off macros, links and active content. Record Writer build and binary hash, Hangul and Latin font hashes, input hash, duration, exit or load error, and output for each sample. Record a median only when all requested samples for that input complete. Compare all three pages in PDFium and Preview or Poppler for dimensions, order, text extraction, positions, styles, glyphs and bookmarks. Write the observations to the case's `evidence` path. Parity remains outstanding until Writer can load the original `macro.docm`.

## Physical Mac Hangul IME

The receipt supplies synthetic HWP and HWPX inputs and the expected text for an approved physical Mac measurement. In Body Edit, put the caret at the end of the first `가A12 mixed 한글 Z89` paragraph, above `Lower guard 890`. With 2-Set Korean selected, press the physical `r`, then `k`, keys. Capture the composing `가` before confirming it by moving the caret. Save, reopen, and verify that the only text change is the appended `가` and that the original exports match the prepared hashes. Time the input event that completes the preedit syllable and the first physical display frame containing it on the same timebase. Record the two timestamps and elapsed milliseconds for each format. VM screenshot intervals do not satisfy the physical 500 ms criterion.

When the guest reports `fixture_status: unavailable`, record its preparation diagnostic and retry this case after the graph provides a supported `rhwp`. The DOCM cases can run from the same receipt.

## Native input

1. Open each spacing fixture in Version View and Body Edit. Capture the two target lines and compare them with `expected_lines` in the preparation receipt.
2. On `spacing-60.docx`, click in the target paragraph, move the caret with Left and Right, and drag across `Wrap`. Capture the resulting selection and caret coordinates. Capture a distinct Korean IME preedit frame and a committed frame. Undo the temporary Korean edit before testing the fixed replacement.
3. Select `Wrap` and type `Edit`. Capture Undo and Redo, save, and reopen the saved version. Verify the text and `w:spacing w:val="60"` in the saved OOXML. Compare both protected paragraphs' coordinates and RGB pixels across the original, edited and reopened frames. Collect product trace evidence for the native path.

## Compatibility preview

1. For a complete pass, run `python3 qa/vm/check_docx_fallback.py JOB_DIR CONTROL` from the candidate checkout in the guest. Use `negative`, `over-limit`, `hangul-boundary` and `ligature` as the control names. Each run records its own Version View PDF and PNG, Body Edit PNG and fallback reason, bridge traces, and original export checksum. A failed run records the individual operation errors and exits with code 1.
2. Open all four controls in the GUI and capture the compatibility previews. In `negative.docx`, try replacing `Wrap` with `Edit` and record a successful save and reopen or the explicit rejection. Verify the seeded original's bytes after the attempt.

## Negative bridge edit retry

Run `python3 qa/vm/check_docx_fallback.py JOB_DIR negative --body-edit-only` first in a freshly prepared guest, while `negative.docx` v1.0.0 is still the `main` head. This captures only `body-edit.png`, its LibreOffice backend and trace in `body-edit-result.json`. Reuse the prior Version View and original export evidence for the same candidate. A GUI save advances `main`; collect the initial bridge frame before that save.
