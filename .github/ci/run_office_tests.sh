#!/usr/bin/env bash
set -euo pipefail

suite=${1:?expected word-objects-tables-shapes, word-objects-bridge, word-docx, word-formats, word-pixels, slides, spreadsheet or shared}
case "$suite" in
  word-objects-*)
    # These shards run only on real LibreOffice. Report a missing converter before the tests start.
    if ! command -v "${DOCVERS_SOFFICE:-soffice}" >/dev/null; then
      printf '%s requires LibreOffice (soffice)\n' "$suite" >&2
      exit 1
    fi
    ;;
esac

product_check() {
  local name=$1
  shift
  local evidence=()
  if [[ -n "${GITDOC_ENGINE_AUDIT_DIR:-}" ]]; then
    evidence=(--evidence "$GITDOC_ENGINE_AUDIT_DIR/$name-engine-audit.json")
  fi
  python -B -m qa.engine_contracts.product_tests "${evidence[@]}" -- "$@"
}

# Cases that start the real LibreOffice child run outside the product guard.
isolated_check() {
  PYTHONPATH="tests${PYTHONPATH:+:$PYTHONPATH}" python -B -m unittest "$@"
}

case "$suite" in
  word-objects-tables-shapes)
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_adjacent_tables_stay_distinct_in_saved_doc \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_docx_table_width_options_round_trip_as_native_properties \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_existing_adjacent_shapes_are_edited_by_source_address \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_native_objects_save_reopen_and_render
    ;;
  word-objects-bridge)
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_delete_selected_existing_table \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_move_existing_objects_to_text_and_resize_through_the_bridge \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_move_existing_page_objects_through_the_bridge \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordDocumentObjectTests.test_paged_canvas_find_and_replace_keep_pending_text_and_undo
    ;;
  word-docx)
    product_check "$suite" discover -s tests -p 'test_docx_*.py' -v
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.TrackedCanvasTests.test_canvas_records_new_revisions_and_reopens_the_same_docx \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.DocxBridgeRendererTests
    ;;
  word-formats)
    product_check "$suite" discover -s tests -p 'test_office_*.py' -v
    ;;
  word-pixels)
    export DOCVERS_QA_RENDER_WORD=1 DOCVERS_QA_RENDER_PPTX=1
    failed=0
    product_check word-style-pixels discover -s tests -p test_office_text_edit_style_ranges.py \
      -k '*WordRangePreservationTests.*rendered_and_reopened' -v || failed=1
    product_check docx-selection-pixels discover -s tests -p test_docx_editor_selection.py \
      -k test_multiblock_font_and_size_save_and_render_reopened_docx -v || failed=1
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.WordFormattingTests || failed=1
    exit "$failed"
    ;;
  slides)
    product_check presentation-edit discover -s tests -p test_presentation_edit.py -v
    product_check legacy-ppt discover -s tests -p test_legacy_ppt.py -v
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.SlideLifecycleRenderingTests
    ;;
  spreadsheet)
    product_check "$suite" discover -s tests -p test_additional_formats.py -k workbook -v
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_office_formats.RealOfficeConverterContractTests.test_binary_workbook_reads_saved_values_and_merges
    ;;
  shared)
    product_check blank-documents discover -s tests -p test_blank_documents.py -v
    product_check additional-formats discover -s tests -p test_additional_formats.py -v
    isolated_check -v \
      qa.engine_contracts.office_regressions.test_word_and_slide_rendering.BlankRenderingTests
    ;;
  *) printf 'Unknown Office regression suite %s\n' "$suite" >&2; exit 2 ;;
esac
