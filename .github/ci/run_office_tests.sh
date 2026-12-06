#!/usr/bin/env bash
set -euo pipefail

suite=${1:?expected word-objects, word-docx, word-formats, word-pixels, slides, spreadsheet or shared}
case "$suite" in
  word-objects)
    python -m unittest discover -s tests -p test_document_objects.py -k WordDocumentObjectTests -v
    ;;
  word-docx)
    python -m unittest discover -s tests -p 'test_docx_*.py' -v
    ;;
  word-formats)
    python -m unittest discover -s tests -p 'test_office_*.py' -v
    ;;
  word-pixels)
    export DOCVERS_QA_RENDER_WORD=1 DOCVERS_QA_RENDER_PPTX=1
    failed=0
    python -m unittest discover -s tests -p test_office_text_edit_style_ranges.py \
      -k '*WordRangePreservationTests.*rendered_and_reopened' -v || failed=1
    python -m unittest discover -s tests -p test_docx_editor_selection.py \
      -k test_multiblock_font_and_size_save_and_render_reopened_docx -v || failed=1
    exit "$failed"
    ;;
  slides) python -m unittest discover -s tests -p test_presentation_edit.py -v ;;
  spreadsheet) python -m unittest discover -s tests -p test_additional_formats.py -k workbook -v ;;
  shared)
    python -m unittest discover -s tests -p test_blank_documents.py -v
    python -m unittest discover -s tests -p test_additional_formats.py -v
    ;;
  *) printf 'Unknown Office regression suite %s\n' "$suite" >&2; exit 2 ;;
esac
