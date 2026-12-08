"""DocumentEditor port bound to format adapters for revision saves."""

from gitdoc.adapters.documents.editing import modify_document
from gitdoc.adapters.documents.pdf import edit_pdf
from gitdoc.domain.formats import EDIT_MODES
from uploads import MAX_FILE


class EditingAdapter:
    def mode(self, extension):
        return EDIT_MODES.get(extension)

    def edit(self, extension, content, fields, source, *, worksheet_pilot):
        if extension == "pdf":
            return edit_pdf(content, fields, source)
        return modify_document(extension, content, fields, MAX_FILE, worksheet_pilot=worksheet_pilot), None
