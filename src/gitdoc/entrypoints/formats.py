"""Bind the document format use cases to engines used by the public entry points."""

from pathlib import Path

from gitdoc.adapters.documents.conversion import convert_format, write_export
from gitdoc.adapters.documents.pdf_exports import plain_text
from gitdoc.adapters.documents.preview import preview_path as preview_version
from gitdoc.application.use_cases.formats import export


def export_version(source, target, path, load_content, render_pdf, *, overwrite):
    return export(source, target, Path(path).suffix.lower(), load_content, lambda: render_pdf().read_bytes(),
                  plain_text, convert_format, lambda data: write_export(path, data, overwrite=overwrite))
