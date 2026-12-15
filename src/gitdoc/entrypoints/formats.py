"""Bind the document format use cases to engines used by the public entry points."""

from pathlib import Path

from gitdoc.adapters.documents.conversion import convert_format, write_export
from gitdoc.adapters.documents.pdf_exports import plain_text
from gitdoc.adapters.documents.preview import docx_reader_preview, preview_path
from gitdoc.application.use_cases.formats import export
from gitdoc.domain.formats import WORD_OOXML_EXTENSIONS
from gitdoc.domain.layout import uses_hangul_layout


def preview_version(extension, digest, load_content):
    return preview_version_with_layout(extension, digest, load_content)[0]


def preview_version_with_layout(extension, digest, load_content):
    if not uses_hangul_layout(extension):
        # Web, MCP, CLI printing and PDF export use the desktop reader's Word pages when it supports them.
        native = (docx_reader_preview(extension, digest, load_content)
                  if extension in WORD_OOXML_EXTENSIONS else None)
        return native or preview_path(extension, digest, load_content), None

    from gitdoc.bootstrap import saved_hangul_preview_pdf

    path, layout = saved_hangul_preview_pdf(extension, digest, load_content)
    return path or preview_path(extension, digest, load_content), layout


def export_version(source, target, path, load_content, render_pdf, *, overwrite):
    return export(source, target, Path(path).suffix.lower(), load_content, lambda: render_pdf().read_bytes(),
                  plain_text, convert_format, lambda data: write_export(path, data, overwrite=overwrite))
