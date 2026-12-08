"""DocumentEditor port bound to the existing file and format engines."""

from editing import MODES, edit_pdf, modify_document
from uploads import MAX_FILE


class EditingAdapter:
    def mode(self, extension):
        return MODES.get(extension)

    def edit(self, extension, content, fields, source, *, worksheet_pilot):
        if extension == "pdf":
            return edit_pdf(content, fields, source)
        return modify_document(extension, content, fields, MAX_FILE, worksheet_pilot=worksheet_pilot), None
