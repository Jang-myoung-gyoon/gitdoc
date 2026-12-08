"""File and cell operations at the office_oxide Rust binding boundary."""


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
