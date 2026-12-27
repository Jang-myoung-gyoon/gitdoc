"""File families shared by uploads, previews, and comparisons."""

ODF_MIMETYPES = {
    "odt": b"application/vnd.oasis.opendocument.text",
    "ods": b"application/vnd.oasis.opendocument.spreadsheet",
    "odp": b"application/vnd.oasis.opendocument.presentation",
}
MACRO_CONTENT_TYPES = {
    "docm": "application/vnd.ms-word.document.macroEnabled.main+xml",
    "xlsm": "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    "pptm": "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
}
DELIMITED_EXTENSIONS = ("csv", "tsv")
OFFICE_EDIT_FORMATS = {"ppt": "pptx", "odp": "pptx", "xls": "xlsx", "ods": "xlsx"}
WORD_OOXML_EXTENSIONS = ("docx", "docm")
OFFICE_TEXT_EXTENSIONS = ("docx", "pptx", "docm", "pptm", "ppt", "odt", "odp")
WORKBOOK_EXTENSIONS = ("xls", "xlsx", "xlsm", "ods", *DELIMITED_EXTENSIONS)
EXTENSIONS = ("hwp", "hwpx", "doc", "docx", "pdf", "ppt", "pptx", *WORKBOOK_EXTENSIONS,
              "odt", "odp", "docm", "pptm")

FORMAT_FAMILIES = {
    "word": ("doc", *WORD_OOXML_EXTENSIONS),
    "hangul": ("hwp", "hwpx"),
    "presentation": ("ppt", "pptx", "pptm"),
    "spreadsheet": ("xls", "xlsx", "xlsm", *DELIMITED_EXTENSIONS),
    "pdf": ("pdf",),
    "odf": tuple(ODF_MIMETYPES),
}
FORMAT_FAMILY = {
    extension: family for family, extensions in FORMAT_FAMILIES.items() for extension in extensions
}
REFLOW_COMPARE_EXTENSIONS = ("pdf", "odt", *FORMAT_FAMILIES["word"], *FORMAT_FAMILIES["hangul"])

EDIT_MODES = {**dict.fromkeys((*FORMAT_FAMILIES["hangul"], *OFFICE_TEXT_EXTENSIONS), "replace"),
              **dict.fromkeys(WORKBOOK_EXTENSIONS, "cell"), "pdf": "page"}

COMPATIBLE_EXPORTS = {
    "doc": ("docx", "odt"),
    "docx": ("odt", "doc"),
    "odt": ("docx",),
    "ods": ("xlsx",),
    "odp": ("pptx",),
    "ppt": ("pptx", "odp"),
    "pptx": ("ppt", "odp"),
    "xls": ("xlsx", "ods"),
    "xlsx": ("xls", "ods"),
    "hwp": ("hwpx",),
    "hwpx": ("hwp",),
}


def export_formats(extension):
    if extension == "pdf":
        return [extension, "txt"]
    compatible = COMPATIBLE_EXPORTS.get(extension, ())
    return [extension, "pdf", *compatible]
