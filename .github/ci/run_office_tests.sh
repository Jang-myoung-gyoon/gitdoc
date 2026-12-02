#!/usr/bin/env bash
set -euo pipefail

suite=${1:?expected word, slides, spreadsheet or shared}
case "$suite" in
  word)
    python -m unittest discover -s tests -p test_document_objects.py -k WordDocumentObjectTests -v
    python -m unittest discover -s tests -p 'test_docx_*.py' -v
    python -m unittest discover -s tests -p 'test_office_*.py' -v
    ;;
  slides) python -m unittest discover -s tests -p test_presentation_edit.py -v ;;
  spreadsheet) python -m unittest discover -s tests -p test_additional_formats.py -k workbook -v ;;
  shared)
    python -m unittest discover -s tests -p test_blank_documents.py -v
    python -m unittest discover -s tests -p test_additional_formats.py -v
    ;;
  *) printf 'Unknown Office regression suite %s\n' "$suite" >&2; exit 2 ;;
esac
