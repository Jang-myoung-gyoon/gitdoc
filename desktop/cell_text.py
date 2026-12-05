"""Validated character-range edits for a rendered, single-paragraph table cell."""

from editing import replace_run_span, valid_text

UNSAFE_CELL = "표 셀의 위치 또는 내용을 확인할 수 없어 변경을 적용하지 않았습니다."


def validate_edits(original, text, changes):
    if not isinstance(text, str):
        raise ValueError(UNSAFE_CELL)
    valid_text(text, 20000)
    if not isinstance(changes, list) or not 1 <= len(changes) <= 2000:
        raise ValueError(UNSAFE_CELL)
    current = original
    combined = []
    for change in changes:
        if not isinstance(change, list) or len(change) != 3:
            raise ValueError(UNSAFE_CELL)
        start, end, inserted = change
        if (type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(current)
                or not isinstance(inserted, str)):
            raise ValueError(UNSAFE_CELL)
        current = current[:start] + valid_text(inserted, 20000) + current[end:]
        valid_text(current, 20000)
        if (start == end and combined and combined[-1][0] == combined[-1][1]
                and start == combined[-1][0] + len(combined[-1][2])):
            previous, _, accumulated = combined[-1]
            combined[-1] = previous, previous, accumulated + inserted
        else:
            combined.append((start, end, inserted))
    if current != text:
        raise ValueError(UNSAFE_CELL)
    return combined


def apply_run_edits(runs, original, edits):
    if "".join(node.text or "" for node in runs) != original:
        raise ValueError(UNSAFE_CELL)
    for start, end, inserted in edits:
        starts = [0]
        for node in runs:
            starts.append(starts[-1] + len(node.text or ""))
        replace_run_span(runs, starts, start, end, inserted)
