#!/usr/bin/env bash
set -euo pipefail

suite=${1:?expected word-objects-tables-shapes, word-objects-bridge, word-docx, word-formats, word-pixels, slides, spreadsheet or shared}
case "$suite" in
  word-objects-*)
    # The fixture skips when LibreOffice is missing. A selected CI shard must run its tests.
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

case "$suite" in
  word-objects-tables-shapes)
    PYTHONPATH="tests${PYTHONPATH:+:$PYTHONPATH}" product_check "$suite" -v \
      test_document_objects.WordDocumentObjectTests.test_adjacent_tables_stay_distinct_in_saved_doc \
      test_document_objects.WordDocumentObjectTests.test_docx_table_width_options_round_trip_as_native_properties \
      test_document_objects.WordDocumentObjectTests.test_existing_adjacent_shapes_are_edited_by_source_address \
      test_document_objects.WordDocumentObjectTests.test_native_objects_save_reopen_and_render
    ;;
  word-objects-bridge)
    PYTHONPATH="tests${PYTHONPATH:+:$PYTHONPATH}" product_check "$suite" -v \
      test_document_objects.WordDocumentObjectTests.test_delete_selected_existing_table \
      test_document_objects.WordDocumentObjectTests.test_move_existing_objects_to_text_and_resize_through_the_bridge \
      test_document_objects.WordDocumentObjectTests.test_move_existing_page_objects_through_the_bridge \
      test_document_objects.WordDocumentObjectTests.test_paged_canvas_find_and_replace_keep_pending_text_and_undo
    ;;
  word-docx)
    product_check "$suite" discover -s tests -p 'test_docx_*.py' -v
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
    product_check docx-page-pixels discover -s tests -p test_paged_editor_rendering.py \
      -k test_word_format_preserves_other_page_and_persists -v || failed=1
    exit "$failed"
    ;;
  slides)
    product_check presentation-edit discover -s tests -p test_presentation_edit.py -v
    product_check legacy-ppt discover -s tests -p test_legacy_ppt.py -v
    ;;
  spreadsheet) product_check "$suite" discover -s tests -p test_additional_formats.py -k workbook -v ;;
  shared)
    product_check blank-documents discover -s tests -p test_blank_documents.py -v
    product_check additional-formats discover -s tests -p test_additional_formats.py -v
    ;;
  *) printf 'Unknown Office regression suite %s\n' "$suite" >&2; exit 2 ;;
esac
