"""DocumentEditor port bound to format adapters for revision saves."""

from gitdoc.adapters.documents.editing import FORMAT_EDITORS, modify_document
from gitdoc.application.use_cases.formats import edit as edit_format
from gitdoc.domain.formats import EDIT_MODES
from uploads import MAX_FILE


class EditingAdapter:
    def mode(self, extension):
        return EDIT_MODES.get(extension)

    def edit(self, extension, content, fields, source, *, worksheet_pilot):
        if extension == "pdf":
            return edit_format(FORMAT_EDITORS, extension, content, fields, MAX_FILE,
                               worksheet_pilot=worksheet_pilot, metrics=None, source=source)
        return modify_document(extension, content, fields, MAX_FILE, worksheet_pilot=worksheet_pilot), None
