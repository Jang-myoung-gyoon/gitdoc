"""File and cell operations at the office_oxide Rust binding boundary."""

from office_oxide import Document, OfficeOxideError, ParseOptions


def doc_body_text(data):
    """Read the Word 97–2003 main text without altering its whitespace."""
    with Document.from_bytes(data, "doc", options=ParseOptions(strict=True)) as document:
        if document.format != "doc":
            raise OfficeOxideError("Expected a binary DOC document")
        return document.plain_text()


def doc_body_lines(data):
    """Read the Word 97–2003 main text in source order."""
    text = doc_body_text(data)
    return [] if text == "\n" else text.splitlines()


def replace_package(data, extension, find, replacement, count, *, opener):
    document = opener(data, extension)
    try:
        if document.replace_text(find, replacement) == count:
            return document.to_bytes()
        return None
    finally:
        document.close()


def worksheet_package(data, edits, *, opener):
    with opener(data, "xlsx") as workbook:
        for address, kind, value, _, _ in edits:
            workbook.set_cell(0, address, float(value) if kind == "number" else value)
        return workbook.to_bytes()
