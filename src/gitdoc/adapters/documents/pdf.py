"""PDF editing and page metadata across the Python and native engines."""

import io

from pypdf import PdfReader

from gitdoc.adapters.documents.pdf_worker import edit_pdf_bytes
from gitdoc.domain.editing import valid_text
from pdf_objects import edit_objects
from pdf_ocr import searchable_pdf, searchable_pdf_pages
from pdf_text_edit import recolor_pdf_text, recolor_pdf_text_range, replace_pdf_text


def read_pdf_notes(data, page_number):
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted or not 1 <= page_number <= len(reader.pages):
        return []
    notes = []
    for reference in reader.pages[page_number - 1].get("/Annots", []):
        annotation = reference.get_object()
        if hasattr(annotation, "get") and annotation.get("/Subtype") == "/Text":
            contents = str(annotation.get("/Contents", "")).strip()
            if contents:
                notes.append(contents[:2000])
                if len(notes) == 100:
                    break
    return notes


def edit_pdf(data, fields, source=None):
    operation = fields.get("operation")
    if operation == "move":
        return edit_pdf_bytes(data, fields.get("page"), operation, "", destination=fields.get("destination"))
    try:
        page_number = int(fields.get("page", ""))
    except (ValueError, TypeError):
        page_number = 0
    if operation in ("replace_text_object", "replace_text_paragraph"):
        return replace_pdf_text(data, page_number, fields.get("index"), fields.get("original"),
                                fields.get("replacement"), paragraph=operation == "replace_text_paragraph"), None
    if operation == "recolor_text_object":
        return recolor_pdf_text(data, page_number, fields.get("index"), fields.get("original"),
                                fields.get("color")), None
    if operation == "recolor_text_range":
        return recolor_pdf_text_range(data, page_number, fields.get("index"), fields.get("original"),
                                      fields.get("color"), fields.get("start"), fields.get("end")), None
    if operation == "ocr_page":
        return searchable_pdf(data, page_number), None
    if operation == "ocr_pages":
        return searchable_pdf_pages(data, fields.get("pages")), None
    if operation == "edit_page_objects":
        return edit_objects(data, page_number, fields.get("objects")), None
    return edit_pdf_bytes(data, page_number, operation,
                          valid_text(fields.get("note", ""), 1000, multiline=True), source)
