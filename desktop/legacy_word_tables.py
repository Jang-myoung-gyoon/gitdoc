"""Table commands for the DOC canvas's temporary WordprocessingML package."""

from copy import deepcopy
import csv
from decimal import Decimal, InvalidOperation
import io
import re
import unicodedata

from lxml import etree

from desktop.document_objects import WORD_TAG as W, word, word_body_tables
from editing import XML_SPACE, office_parts, open_package, parse_part, rewrite_package, valid_text

PART = "word/document.xml"
UNSAFE = "지원하는 Word 표 셀과 범위를 다시 선택하세요."
ROUND_TRIP = "DOC로 다시 열었을 때 표 또는 주변 내용이 달라져 저장하지 않았습니다."
COMMANDS = {"edit_table_cell", "edit_table_grid", "edit_table_span", "doc_table"}


def prop(parent, name):
    target = parent.find(W + name)
    return word(parent, name) if target is None else target


def attr(node, path, name="val"):
    child = node.find("/".join(W + item for item in path.split("/")))
    return None if child is None else child.get(W + name, "1" if name == "val" else None)


def enabled(node, path):
    return attr(node, path) not in (None, "0", "false", "off")


def plain_cell(cell):
    paragraphs = cell.findall(W + "p")
    if len(paragraphs) != 1 or any(n.tag not in (W + "p", W + "tcPr") for n in cell):
        return None
    paragraph, = paragraphs
    if any(n.tag not in (W + "pPr", W + "r") for n in paragraph):
        return None
    runs = paragraph.findall(W + "r")
    if any(n.tag not in (W + "rPr", W + "t") for run in runs for n in run):
        return None
    return "".join(node.text or "" for run in runs for node in run.findall(W + "t"))


class Grid:
    def __init__(self, table):
        self.table = table
        self.rows = table.findall(W + "tr")
        self.columns = table.findall(f"{W}tblGrid/{W}gridCol")
        self.cells = {}
        self.spans = {}
        if not self.rows or not self.columns or len(self.rows) * len(self.columns) > 10000:
            raise ValueError(UNSAFE)
        if any(n.tag not in (W + "tblPr", W + "tblGrid", W + "tr") for n in table):
            raise ValueError(UNSAFE)
        active = {}
        for r, row in enumerate(self.rows):
            if (row.find(f"{W}trPr/{W}gridBefore") is not None
                    or row.find(f"{W}trPr/{W}gridAfter") is not None
                    or any(n.tag not in (W + "trPr", W + "tblPrEx", W + "tc") for n in row)):
                raise ValueError(UNSAFE)
            c = 0
            following = {}
            for cell in row.findall(W + "tc"):
                span = attr(cell, "tcPr/gridSpan") or "1"
                if not span.isascii() or not span.isdecimal() or len(span) > 3:
                    raise ValueError(UNSAFE)
                width = int(span)
                marker = cell.find(f"{W}tcPr/{W}vMerge")
                if width < 1 or c + width > len(self.columns) or cell.find(f"{W}tcPr/{W}hMerge") is not None:
                    raise ValueError(UNSAFE)
                if marker is not None and marker.get(W + "val", "continue") == "continue":
                    if (c, width) not in active or plain_cell(cell) != "":
                        raise ValueError(UNSAFE)
                    master = active[c, width]
                    self.spans[master][0] += 1
                    following[c, width] = master
                else:
                    master = r, c
                    self.spans[master] = [1, width]
                    if marker is not None:
                        if marker.get(W + "val") != "restart":
                            raise ValueError(UNSAFE)
                        following[c, width] = master
                self.cells[r, c] = cell
                c += width
            if c != len(self.columns):
                raise ValueError(UNSAFE)
            active = following

    @property
    def rectangular(self):
        return len(self.spans) == len(self.rows) * len(self.columns)

    def widths(self):
        widths = [int(node.get(W + "w", "0")) for node in self.columns]
        if min(widths) <= 0:
            raise ValueError(UNSAFE)
        return widths

    def set_widths(self, widths):
        properties = self.table.find(W + "tblPr")
        if properties is None:
            properties = etree.Element(W + "tblPr")
            self.table.insert(0, properties)
        layout = prop(properties, "tblLayout")
        layout.set(W + "type", "fixed")
        prop(properties, "tblW").attrib.update({W + "type": "dxa", W + "w": str(sum(widths))})
        for column, width in zip(self.columns, widths):
            column.set(W + "w", str(width))
        for (_, c), cell in self.cells.items():
            span = int(attr(cell, "tcPr/gridSpan") or "1")
            set_cell_width(cell, sum(widths[c:c + span]))


def cell_properties(cell):
    props = cell.find(W + "tcPr")
    if props is None:
        props = etree.Element(W + "tcPr")
        cell.insert(0, props)
    return props


def set_cell_width(cell, width):
    prop(cell_properties(cell), "tcW").attrib.update({W + "type": "dxa", W + "w": str(width)})


def cell_text(cell, value):
    if not isinstance(value, str) or plain_cell(cell) is None:
        raise ValueError(UNSAFE)
    value = valid_text(value, 4000)
    paragraph = cell.find(W + "p")
    # Keep the original text run's formatting when replacing its text.
    runs = paragraph.findall(W + "r")
    if value == plain_cell(cell):
        return
    first = next((run for run in runs if run.find(W + "t") is not None), None)
    if first is None:
        first = runs[0] if runs else word(paragraph, "r")
    for run in runs:
        for node in run.findall(W + "t"):
            run.remove(node)
    if value:
        node = word(first, "t")
        node.set(XML_SPACE, "preserve")
        node.text = value


def catalog(data, tables):
    with open_package(data) as archive:
        for item, table in zip(tables, word_body_tables(parse_part(archive, PART))):
            try:
                grid = Grid(table)
            except ValueError:
                continue
            item["editable_grid"] = grid.rectangular
            item["cells"] = []
            for coordinate, span in grid.spans.items():
                entry = {"coordinate": list(coordinate), "text": plain_cell(grid.cells[coordinate])}
                if span != [1, 1]:
                    entry.update(span=span, split=True)
                item["cells"].append(entry)
    return tables


def coordinate(value):
    if isinstance(value, list) and len(value) == 2 and all(type(i) is int and i >= 0 for i in value):
        return tuple(value)
    raise ValueError(UNSAFE)


def blank_cell(row, index, width):
    cell = etree.Element(W + "tc")
    set_cell_width(cell, width)
    word(cell, "p")
    cells = row.findall(W + "tc")
    if index == len(cells):
        row.append(cell)
    else:
        cells[index].addprevious(cell)
    return cell


def edit_grid(grid, r, c, change):
    if change in ("row_above", "row_below"):
        index = r + (change == "row_below")
        if len(grid.rows) >= 500 or any(row < index < row + span[0]
                                       for (row, _), span in grid.spans.items()):
            raise ValueError(UNSAFE)
        row = etree.Element(W + "tr")
        for width in grid.widths():
            blank_cell(row, len(row), width)
        if index == len(grid.rows):
            grid.rows[-1].addnext(row)
        else:
            grid.rows[index].addprevious(row)
        # Keep repeatable headings contiguous when inserting within the heading prefix.
        if index < len(grid.rows) and enabled(grid.rows[index], "trPr/tblHeader"):
            trpr = etree.Element(W + "trPr")
            row.insert(0, trpr)
            word(trpr, "tblHeader")
        return
    if not grid.rectangular:
        raise ValueError(UNSAFE)
    if change == "row_delete" and len(grid.rows) > 1:
        grid.table.remove(grid.rows[r])
    elif change == "col_delete" and len(grid.columns) > 1:
        grid.columns[c].getparent().remove(grid.columns[c])
        for i, row in enumerate(grid.rows):
            row.remove(grid.cells[i, c])
    elif change in ("col_left", "col_right") and len(grid.columns) < 63:
        index = c + (change == "col_right")
        width = grid.widths()[c]
        new = deepcopy(grid.columns[c])
        if index == len(grid.columns):
            grid.columns[-1].addnext(new)
        else:
            grid.columns[index].addprevious(new)
        for row in grid.rows:
            blank_cell(row, index, width)
    else:
        raise ValueError(UNSAFE)


def edit_span(grid, r, c, value):
    first = grid.cells[r, c]
    if value.get("change") == "merge":
        rr, cc = coordinate(value.get("end"))
        top, bottom = sorted((r, rr))
        left, right = sorted((c, cc))
        area = [(y, x) for y in range(top, bottom + 1) for x in range(left, right + 1)
                ] if (bottom < len(grid.rows) and right < len(grid.columns)) else []
        if len(area) < 2 or any(grid.spans.get(key) != [1, 1] or plain_cell(grid.cells[key]) is None
                                for key in area):
            raise ValueError(UNSAFE)
        first = grid.cells[top, left]
        for key in area[1:]:
            cell = grid.cells[key]
            if plain_cell(cell):
                first.append(cell.find(W + "p"))
            if key[1] != left:
                cell.getparent().remove(cell)
            else:
                if not cell.findall(W + "p"):
                    word(cell, "p")
        for y in range(top, bottom + 1):
            cell = grid.cells[y, left]
            set_cell_width(cell, sum(grid.widths()[left:right + 1]))
            props = cell.find(W + "tcPr")
            if right > left:
                word(props, "gridSpan", val=right - left + 1)
            if bottom > top:
                word(props, "vMerge", val="restart" if y == top else "continue")
    elif value.get("change") == "split" and grid.spans[r, c] != [1, 1]:
        rows, columns = grid.spans[r, c]
        widths = grid.widths()
        for y in range(r, r + rows):
            cell = grid.cells[y, c]
            props = cell.find(W + "tcPr")
            for name in ("gridSpan", "vMerge"):
                node = props.find(W + name)
                if node is not None:
                    props.remove(node)
            set_cell_width(cell, widths[c])
            row = grid.rows[y]
            index = row.findall(W + "tc").index(cell)
            for offset in range(1, columns):
                blank_cell(row, index + offset, widths[c + offset])
    else:
        raise ValueError(UNSAFE)


def available_width(table, default):
    for sibling in table.itersiblings():
        section = sibling if sibling.tag == W + "sectPr" else sibling.find(f"{W}pPr/{W}sectPr")
        if section is None:
            continue
        width = int(attr(section, "pgSz", "w") or 0)
        if width <= 0 or int(attr(section, "cols", "num") or 1) != 1:
            break
        margins = sum(int(attr(section, "pgMar", edge) or fallback)
                      for edge, fallback in (("left", 1440), ("right", 1440), ("gutter", 0)))
        if width > margins:
            return width - margins
        break
    return default


def contents_widths(grid):
    """Materialize content-fit widths because the binary filter can freeze auto layout."""
    nominal = [360] * len(grid.columns)
    for (r, c), (_, columns) in grid.spans.items():
        cell = grid.cells[r, c]
        # Estimate normal-font advance in twips, measuring the longest paragraph in each cell.
        for paragraph in cell.findall(W + "p"):
            text = "".join(paragraph.itertext(tag=W + "t"))
            count = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                        for ch in text if not unicodedata.combining(ch))
            size = max([22] + [int(n.get(W + "val", "22"))
                               for n in paragraph.iter(W + "sz")])
            width = min(9000, (240 + count * size * 5 + columns - 1) // columns)
            for x in range(c, c + columns):
                nominal[x] = max(nominal[x], width)
    available = available_width(grid.table, sum(grid.widths()))
    scale = min(1, available / sum(nominal))
    return [max(1, round(width * scale)) for width in nominal]


def table_command(grid, r, c, value):
    change = value.get("change")
    if change == "paste":
        clipboard = value.get("text")
        if not isinstance(clipboard, str) or not clipboard or len(clipboard) > 40000:
            raise ValueError(UNSAFE)
        try:
            rows = list(csv.reader(io.StringIO(clipboard, newline=""), delimiter="\t", strict=True))
        except csv.Error as error:
            raise ValueError(UNSAFE) from error
        if not rows or sum(map(len, rows)) > 1000 or not all(len(row) == len(rows[0]) > 0 for row in rows):
            raise ValueError(UNSAFE)
        for dy, row in enumerate(rows):
            for dx, content in enumerate(row):
                key = r + dy, c + dx
                if grid.spans.get(key) != [1, 1]:
                    raise ValueError(UNSAFE)
                cell_text(grid.cells[key], content)
    elif change == "sort":
        if not grid.rectangular:
            raise ValueError(UNSAFE)
        header_rows = 0
        while header_rows < len(grid.rows) and enabled(grid.rows[header_rows], "trPr/tblHeader"):
            header_rows += 1
        populated, empty = [], []
        for index, row in enumerate(grid.rows[header_rows:], header_rows):
            text = plain_cell(grid.cells[index, c])
            if text is None:
                raise ValueError(UNSAFE)
            text = text.strip()
            if not text:
                empty.append(row)
                continue
            try:
                number = Decimal(text)
            except InvalidOperation:
                number = None
            key = (0, number) if number is not None and number.is_finite() else (1, text.casefold())
            populated.append((key, row))
        for _, row in sorted(populated, key=lambda item: item[0]):
            grid.table.append(row)
        for row in empty:
            grid.table.append(row)
    elif change == "split_table":
        if not r or any(row < r < row + span[0] for (row, _), span in grid.spans.items()):
            raise ValueError(UNSAFE)
        separator = etree.Element(W + "p")
        grid.table.addnext(separator)
        new_table = etree.Element(W + "tbl")
        separator.addnext(new_table)
        for node in grid.table:
            if node.tag in (W + "tblPr", W + "tblGrid"):
                new_table.append(deepcopy(node))
        for row in grid.rows[r:]:
            new_table.append(row)
    elif change in ("fit_contents", "distribute"):
        if not grid.rectangular:
            raise ValueError(UNSAFE)
        if change == "distribute":
            width, remainder = divmod(sum(grid.widths()), len(grid.columns))
            widths = [width + (i < remainder) for i in range(len(grid.columns))]
        else:
            widths = contents_widths(grid)
        grid.set_widths(widths)
    elif change in ("repeat_headers", "keep_row"):
        flag = value.get("enabled")
        if type(flag) is not bool:
            raise ValueError(UNSAFE)
        rows = grid.rows[:r + 1] if change == "repeat_headers" else [grid.rows[r]]
        if change == "repeat_headers" and not flag:
            rows = grid.rows[r:]
        for row in rows:
            trpr = row.find(W + "trPr")
            if trpr is None:
                trpr = etree.Element(W + "trPr")
                row.insert(0, trpr)
            prop(trpr, "tblHeader" if change == "repeat_headers" else "cantSplit").set(W + "val", str(int(flag)))
    elif change == "shade":
        color = value.get("color")
        if not isinstance(color, str) or not re.fullmatch("[0-9a-fA-F]{6}", color):
            raise ValueError(UNSAFE)
        cell = grid.cells[r, c]
        if grid.spans[r, c] != [1, 1]:
            raise ValueError(UNSAFE)
        shade = prop(cell_properties(cell), "shd")
        shade.attrib.clear()
        shade.attrib.update({W + "val": "clear", W + "color": "auto", W + "fill": color.upper()})
    else:
        raise ValueError(UNSAFE)


def apply(data, operation, value):
    address = value.get("address")
    if not isinstance(address, list) or len(address) != 1 or type(address[0]) is not int:
        raise ValueError(UNSAFE)
    with open_package(data) as archive:
        office_parts(archive, "docx")
        root = parse_part(archive, PART)
        tables = word_body_tables(root)
        if not 0 <= address[0] < len(tables):
            raise ValueError(UNSAFE)
        grid = Grid(tables[address[0]])
        r, c = coordinate(value.get("coordinate"))
        if (r, c) not in grid.spans:
            raise ValueError(UNSAFE)
        if operation == "edit_table_cell":
            cell_text(grid.cells[r, c], value.get("text"))
        elif operation == "edit_table_grid":
            edit_grid(grid, r, c, value.get("change"))
        elif operation == "edit_table_span":
            edit_span(grid, r, c, value)
        else:
            table_command(grid, r, c, value)
        return rewrite_package(archive, {PART: root})


def paragraph_text(paragraph):
    substitutions = {W + "tab": "\t", W + "br": "\n", W + "cr": "\n"}
    return "".join(n.text or "" if n.tag == W + "t" else substitutions.get(n.tag, "") for n in paragraph.iter())


def fingerprint(node):
    if node.tag == W + "p":
        return paragraph_text(node)
    if node.tag == W + "tbl":
        return tuple(fingerprint(row) for row in node.findall(W + "tr"))
    if node.tag == W + "tr":
        return (enabled(node, "trPr/tblHeader"), enabled(node, "trPr/cantSplit"),
                tuple(fingerprint(cell) for cell in node.findall(W + "tc")))
    if node.tag == W + "tc":
        merge = node.find(f"{W}tcPr/{W}vMerge")
        shade = attr(node, "tcPr/shd", "fill")
        return (attr(node, "tcPr/gridSpan") or "1",
                None if merge is None else merge.get(W + "val", "continue"),
                None if not shade or shade.lower() == "auto" else shade.upper(),
                tuple(fingerprint(child) for child in node if child.tag in (W + "p", W + "tbl")))
    raise ValueError(ROUND_TRIP)


def verify(expected, reopened, *, widths=False):
    with open_package(expected) as source, open_package(reopened) as saved:
        bodies = [parse_part(package, PART).find(W + "body") for package in (source, saved)]
        contents = [tuple(fingerprint(node) for node in body if node.tag in (W + "p", W + "tbl"))
                    for body in bodies]
        if contents[0] != contents[1]:
            raise ValueError(ROUND_TRIP)
        if widths:
            for before, after in zip(*(body.findall(W + "tbl") for body in bodies)):
                if attr(before, "tblPr/tblLayout", "type") != "fixed":
                    continue
                original = [int(n.get(W + "w", "0")) for n in before.findall(f"{W}tblGrid/{W}gridCol")]
                result = [int(n.get(W + "w", "0")) for n in after.findall(f"{W}tblGrid/{W}gridCol")]
                if len(original) != len(result) or any(abs(a - b) > 5 for a, b in zip(original, result)):
                    raise ValueError(ROUND_TRIP)
