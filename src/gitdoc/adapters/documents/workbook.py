"""Read sparse worksheet previews while keeping the original file untouched."""

import io
import os
from zipfile import BadZipFile, ZipFile

import xlrd
from defusedxml import DefusedXmlException

from delimited import sheet as delimited_sheet, table_rows
from extract import ZIP_MARKERS, ordered_parts, read_xml
from gitdoc.adapters.documents.conversion import convert_for_edit, convert_format
from gitdoc.adapters.documents.external_tools import PreviewError
from gitdoc.domain.formats import DELIMITED_EXTENSIONS, ODF_MIMETYPES

MAX_CELLS = 25000


def xlsx_sheets(data, *, for_edit=False, visible_only=False):
    with ZipFile(io.BytesIO(data)) as package:
        names = package.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = ["".join(t.text or "" for t in node.findall(".//{*}t"))
                      for node in read_xml(package, "xl/sharedStrings.xml")]
        styles = []
        if "xl/styles.xml" in names:
            root = read_xml(package, "xl/styles.xml")
            formats = {node.get("numFmtId"): node.get("formatCode")
                       for node in root.findall("./{*}numFmts/{*}numFmt")}
            fonts = root.findall("./{*}fonts/{*}font")
            fills = root.findall("./{*}fills/{*}fill")
            borders = root.findall("./{*}borders/{*}border")
            for style in root.findall("./{*}cellXfs/{*}xf"):
                font = fonts[int(style.get("fontId", 0))] if fonts else None
                fill = fills[int(style.get("fillId", 0))] if fills else None
                border = borders[int(style.get("borderId", 0))] if borders else None
                number = style.get("numFmtId", "0")
                align = style.find("{*}alignment")
                styles.append({
                    "bold": font is not None and font.find("{*}b") is not None,
                    "italic": font is not None and font.find("{*}i") is not None,
                    "color": rgb(font.find("{*}color")) if font is not None else None,
                    "fill": rgb(fill.find("./{*}patternFill/{*}fgColor")) if fill is not None else None,
                    "align": align.get("horizontal") if align is not None else None,
                    "format": formats.get(number, number),
                    "signature": [signature(node) for node in (font, fill, border, align)],
                })
        for (name, state), path in ordered_parts(package, ZIP_MARKERS["xlsx"], "sheet", ("name", "state")):
            if visible_only and state in ("hidden", "veryHidden"):
                continue
            root = read_xml(package, path)
            if root.tag.rsplit("}", 1)[-1] != "worksheet":
                continue
            merges = [node.get("ref") for node in root.findall("./{*}mergeCells/{*}mergeCell")]
            cells = {}
            for node in root.findall("./{*}sheetData/{*}row/{*}c"):
                address, kind = node.get("r"), node.get("t")
                value = node.findtext("{*}v")
                formula = node.findtext("{*}f", default=None)
                if formula is not None and value == "":
                    value = None
                if kind == "inlineStr":
                    value = "".join(t.text or "" for t in node.findall("./{*}is//{*}t"))
                elif kind == "s" and value is not None:
                    value = shared[int(value)]
                elif kind == "b":
                    value = "TRUE" if value == "1" else "FALSE"
                style_index = int(node.get("s", 0))
                if address and (value is not None or formula is not None or style_index):
                    value_kind = "number" if kind in (None, "n") and value is not None else "text"
                    cells[address] = [value, formula, styles[style_index] if styles else {}, value_kind]
                    if len(cells) > MAX_CELLS:
                        raise ValueError("시트 미리보기의 셀 한도를 초과했습니다.")
            sheet = {"name": name, "cells": cells, "merges": merges}
            if for_edit:
                sheet["protected"] = root.find("{*}sheetProtection") is not None
                sheet["formula_ranges"] = [
                    formula.get("ref") for formula in root.findall("./{*}sheetData//{*}f")
                    if formula.get("t") in ("array", "shared", "dataTable") and ":" in formula.get("ref", "")
                ]
            yield sheet


def active_sheet(extension, data):
    """Return the visible sheet the workbook stores as active, or None for other formats."""
    if extension not in ("xlsx", "xlsm"):
        return None
    try:
        with ZipFile(io.BytesIO(data)) as package:
            workbook = read_xml(package, ZIP_MARKERS["xlsx"])
            sheets = list(ordered_parts(package, ZIP_MARKERS["xlsx"], "sheet", ("name", "state")))
    except (BadZipFile, KeyError, ValueError, SyntaxError, DefusedXmlException):
        return None
    view = workbook.find("./{*}bookViews/{*}workbookView")
    tab = view.get("activeTab", "0") if view is not None else "0"
    index = int(tab) if tab.isdigit() else 0
    visible = [name for (name, state), _ in sheets if state not in ("hidden", "veryHidden")]
    if not visible:
        return None
    if index < len(sheets):
        (name, state), _ = sheets[index]
        if state not in ("hidden", "veryHidden"):
            return name
    # A hidden active tab falls back to the first visible sheet, as Excel does.
    return visible[0]


def rgb(node):
    value = node.get("rgb", "") if node is not None else ""
    return value[-6:] if len(value) in (6, 8) else None


def signature(node):
    if node is None:
        return None
    return (node.tag.rsplit("}", 1)[-1], sorted(node.attrib.items()),
            [signature(child) for child in node])


def xls_sheets(data):
    book = xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=True,
                              ragged_rows=True)
    try:
        styles = []
        for xf in book.xf_list:
            font = book.font_list[xf.font_index]
            foreground = book.colour_map.get(font.colour_index)
            background = book.colour_map.get(xf.background.pattern_colour_index)
            border = xf.border
            styles.append({
                "bold": bool(font.bold), "italic": bool(font.italic),
                "color": "%02x%02x%02x" % foreground if foreground else None,
                "fill": "%02x%02x%02x" % background if background and xf.background.fill_pattern else None,
                "align": {1: "left", 2: "center", 3: "right"}.get(xf.alignment.hor_align),
                "format": book.format_map[xf.format_key].format_str,
                "signature": [font.name, font.height, border.left_line_style, border.right_line_style,
                              border.top_line_style, border.bottom_line_style],
            })
        for name in book.sheet_names():
            sheet = book.sheet_by_name(name)
            cells = {}
            for row in range(sheet.nrows):
                for col, cell in enumerate(sheet.row(row)):
                    if cell.ctype == xlrd.XL_CELL_EMPTY:
                        continue
                    value = cell.value
                    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value = "TRUE" if value else "FALSE"
                    elif cell.ctype == xlrd.XL_CELL_ERROR:
                        value = xlrd.error_text_from_code.get(value, str(value))
                    elif cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, book.datemode).isoformat(sep=" ")
                    cell_type = "number" if cell.ctype == xlrd.XL_CELL_NUMBER else "text"
                    cells[xlrd.cellname(row, col)] = [str(value), None, styles[cell.xf_index], cell_type]
                    if len(cells) > MAX_CELLS:
                        raise ValueError("시트 미리보기의 셀 한도를 초과했습니다.")
            merges = [f"{xlrd.cellname(r0, c0)}:{xlrd.cellname(r1 - 1, c1 - 1)}"
                      for r0, r1, c0, c1 in sheet.merged_cells]
            yield {"name": sheet.name, "cells": cells, "merges": merges}
    finally:
        book.release_resources()


ODS_DIRECT_READ_ENV = "GITDOC_ODS_DIRECT_READ"
ODF_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
ODF_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
ODS_MAX_ROWS, ODS_MAX_COLUMNS = 1048576, 16384
ODS_ROW_CONTAINERS = {ODF_TABLE + name for name in ("table-rows", "table-row-group", "table-header-rows")}
ODS_COLUMN_CONTAINERS = {ODF_TABLE + name for name in ("table-columns", "table-column-group",
                                                       "table-header-columns")}
ODS_IGNORED_SHEET_PARTS = {ODF_TABLE + "shapes", ODF_TABLE + "named-expressions", ODF_OFFICE + "forms",
                           ODF_TABLE + "title", ODF_TABLE + "desc"}


class UnsupportedSpreadsheet(Exception):
    """The direct reader cannot represent this input exactly; use the existing converter."""


def ods_direct_read_enabled():
    """Opt-in until installed macOS and Windows builds both pass the open→view acceptance."""
    return os.environ.get(ODS_DIRECT_READ_ENV) == "1"


def ods_count(node, name):
    try:
        count = int(node.get(ODF_TABLE + name, "1"))
    except ValueError as error:
        raise UnsupportedSpreadsheet(name) from error
    if count < 1:
        raise UnsupportedSpreadsheet(name)
    return count


def ods_unstyled(node, attribute="style-name"):
    if node.get(ODF_TABLE + attribute, "Default") != "Default":
        raise UnsupportedSpreadsheet("cell style")


def ods_inline_text(node):
    parts = [node.text or ""]
    for child in node:
        tag = child.tag
        if tag in (ODF_TEXT + "span", ODF_TEXT + "a"):
            parts.append(ods_inline_text(child))
        elif tag == ODF_TEXT + "s":
            try:
                parts.append(" " * int(child.get(ODF_TEXT + "c", "1")))
            except ValueError as error:
                raise UnsupportedSpreadsheet("space count") from error
        elif tag == ODF_TEXT + "tab":
            parts.append("\t")
        elif tag == ODF_TEXT + "line-break":
            parts.append("\n")
        else:
            raise UnsupportedSpreadsheet(tag)
        parts.append(child.tail or "")
    return "".join(parts)


def ods_cell_value(cell):
    """Return (value, kind) for a simple cell, None for an empty one."""
    if cell.get(ODF_TABLE + "formula") is not None:
        raise UnsupportedSpreadsheet("formula")
    paragraphs = []
    for child in cell:
        if child.tag == ODF_TEXT + "p":
            paragraphs.append(ods_inline_text(child))
        elif child.tag in (ODF_TABLE + "table", ODF_TEXT + "h", ODF_TEXT + "list"):
            raise UnsupportedSpreadsheet(child.tag)
    kind = cell.get(ODF_OFFICE + "value-type")
    if kind is None:
        if paragraphs:
            raise UnsupportedSpreadsheet("untyped text")
        return None
    if kind == "string":
        value = cell.get(ODF_OFFICE + "string-value")
        return ("\n".join(paragraphs) if value is None else value), "text"
    if kind == "float":
        value = cell.get(ODF_OFFICE + "value")
        try:
            float(value)
        except (TypeError, ValueError) as error:
            raise UnsupportedSpreadsheet("number") from error
        return value, "number"
    if kind == "boolean":
        value = cell.get(ODF_OFFICE + "boolean-value")
        if value not in ("true", "false"):
            raise UnsupportedSpreadsheet("boolean")
        return value.upper(), "text"
    raise UnsupportedSpreadsheet(kind)


def ods_rows(parent):
    for child in parent:
        if child.tag == ODF_TABLE + "table-row":
            yield child
        elif child.tag in ODS_ROW_CONTAINERS:
            yield from ods_rows(child)


def ods_table(table):
    for child in table:
        tag = child.tag
        if tag == ODF_TABLE + "table-column" or tag in ODS_COLUMN_CONTAINERS:
            columns = [child] if tag == ODF_TABLE + "table-column" else child.iter(ODF_TABLE + "table-column")
            for column in columns:
                ods_unstyled(column, "default-cell-style-name")
        elif not (tag == ODF_TABLE + "table-row" or tag in ODS_ROW_CONTAINERS or tag in ODS_IGNORED_SHEET_PARTS):
            raise UnsupportedSpreadsheet(tag)
    cells, merges, row = {}, [], 0
    for node in ods_rows(table):
        ods_unstyled(node, "default-cell-style-name")
        row_repeat = ods_count(node, "number-rows-repeated")
        entries, merged, column = [], [], 0
        for cell in node:
            if cell.tag not in (ODF_TABLE + "table-cell", ODF_TABLE + "covered-table-cell"):
                raise UnsupportedSpreadsheet(cell.tag)
            repeat = ods_count(cell, "number-columns-repeated")
            ods_unstyled(cell)
            value = ods_cell_value(cell)
            if cell.tag == ODF_TABLE + "covered-table-cell":
                if value is not None:
                    raise UnsupportedSpreadsheet("covered value")
            else:
                spans = ods_count(cell, "number-rows-spanned"), ods_count(cell, "number-columns-spanned")
                if spans != (1, 1):
                    if repeat > 1 or row_repeat > 1:
                        raise UnsupportedSpreadsheet("repeated merge")
                    merged.append((column, *spans))
                if value is not None:
                    if len(entries) + repeat > MAX_CELLS:
                        raise ValueError("시트 미리보기의 셀 한도를 초과했습니다.")
                    entries.extend((column + offset, value) for offset in range(repeat))
            column += repeat
        if entries or merged:
            last_column = max([col for col, _ in entries] + [col + width - 1 for col, _, width in merged])
            last_row = max([row + row_repeat - 1] + [row + height - 1 for _, height, _ in merged])
            if last_column >= ODS_MAX_COLUMNS or last_row >= ODS_MAX_ROWS:
                raise UnsupportedSpreadsheet("cell range")
            if len(cells) + len(entries) * row_repeat > MAX_CELLS:
                raise ValueError("시트 미리보기의 셀 한도를 초과했습니다.")
            for offset in range(row_repeat if entries else 0):
                for col, (value, kind) in entries:
                    cells[xlrd.cellname(row + offset, col)] = [value, None, {}, kind]
            merges.extend(f"{xlrd.cellname(row, col)}:{xlrd.cellname(row + height - 1, col + width - 1)}"
                          for col, height, width in merged)
        row += row_repeat
    return {"name": table.get(ODF_TABLE + "name"), "cells": cells, "merges": merges}


def ods_sheets(data):
    """Read simple ODS sheets, values and merges directly into the workbook contract.

    Formulas, cell styles and other content the direct reader cannot represent raise
    UnsupportedSpreadsheet so the caller keeps using the existing converter.
    """
    try:
        with ZipFile(io.BytesIO(data)) as package:
            if package.read("mimetype").strip() != ODF_MIMETYPES["ods"]:
                raise UnsupportedSpreadsheet("mimetype")
            root = read_xml(package, "content.xml")
    except (OSError, KeyError, ValueError, SyntaxError, DefusedXmlException, BadZipFile) as error:
        raise UnsupportedSpreadsheet("package") from error
    spreadsheet = root.find(f"./{ODF_OFFICE}body/{ODF_OFFICE}spreadsheet")
    if spreadsheet is None:
        raise UnsupportedSpreadsheet("body")
    tables = spreadsheet.findall(ODF_TABLE + "table")
    if not tables:
        raise UnsupportedSpreadsheet("tables")
    return [ods_table(table) for table in tables]


def read_workbook(extension, data, *, for_edit=False, visible_only=False):
    if extension in DELIMITED_EXTENSIONS:
        return [delimited_sheet(table_rows(extension, data))]
    visible_only = visible_only and extension in ("xlsx", "xlsm")
    if for_edit and extension in ("xls", "ods"):
        data = convert_for_edit(extension, "xlsx", data)
        extension = "xlsx"
    source = None
    if extension == "ods":
        try:
            if not ods_direct_read_enabled():
                raise UnsupportedSpreadsheet("direct read disabled")
            source = ods_sheets(data)
        except UnsupportedSpreadsheet:
            try:
                data = convert_format("ods", "xlsx", data)
            except PreviewError as error:
                raise ValueError("ODS를 셀 보기로 열 수 없습니다. LibreOffice 설치와 원본 파일을 확인하세요.") from error
    if source is None:
        source = (xls_sheets(data) if extension == "xls"
                  else xlsx_sheets(data, for_edit=for_edit, visible_only=visible_only))
    sheets = []
    budget = MAX_CELLS
    for sheet in source:
        budget -= len(sheet["cells"]) + len(sheet["merges"]) + 1
        if budget < 0:
            raise ValueError("통합 문서 미리보기의 셀 한도를 초과했습니다.")
        sheets.append(sheet)
    return sheets
