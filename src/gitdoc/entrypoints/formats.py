"""Bind the document format use cases to engines used by the public entry points."""

from gitdoc.adapters.documents.conversion import convert_format, write_export
from gitdoc.adapters.documents.pdf_exports import plain_text
from gitdoc.adapters.documents.preview import preview_path as preview_version
from gitdoc.application.use_cases.formats import export


def export_version(source, target, path, load_content, render_pdf, *, overwrite):
    return export(source, target, path, load_content, render_pdf, plain_text, convert_format, write_export,
                  overwrite=overwrite)
