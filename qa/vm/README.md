# DOCX tracking VM inputs

Run `python3 qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON` with the candidate's Python dependencies in the disposable guest. Run GitDoc with the same `DOCVERS_DB`, which defaults to `JOB_DIR/artifacts/workspace.sqlite`. The hook stages seven DOCX files under `JOB_DIR/inputs/docx-tracking/` and registers their original versions. `JOB_DIR/evidence/prepared-fixtures.json` records the document and version IDs, input hashes and expected values for the six cases. Use the registered documents for desktop actions and the staged files for original-byte comparisons.

## Native input

1. Open each spacing fixture in Version View and Body Edit. Capture the two target lines and compare them with `expected_lines` in the preparation receipt.
2. On `spacing-60.docx`, click in the target paragraph, move the caret with Left and Right, and drag across `Wrap`. Capture the resulting selection and caret coordinates. Capture a distinct Korean IME preedit frame and a committed frame. Undo the temporary Korean edit before testing the fixed replacement.
3. Select `Wrap` and type `Edit`. Capture Undo and Redo, save, and reopen the saved version. Verify the text and `w:spacing w:val="60"` in the saved OOXML. Compare both protected paragraphs' coordinates and RGB pixels across the original, edited and reopened frames. Collect product trace evidence for the native path.

## Compatibility preview

1. For each fallback control run `python3 qa/vm/check_docx_fallback.py JOB_DIR CONTROL` from the candidate checkout in the guest. Use `negative`, `over-limit`, `hangul-boundary` and `ligature` as the control names. Use the candidate's `gitdoc-pdf` helper and the guest's normal product converter configuration. Each run records its own Version View PDF and PNG, Body Edit PNG and fallback reason, bridge traces, and original export checksum. A failed run records the individual operation errors and exits with code 1.
2. Open all four controls in the GUI and capture the compatibility previews. In `negative.docx`, try replacing `Wrap` with `Edit` and record a successful save and reopen or the explicit rejection. Verify the seeded original's bytes after the attempt.
