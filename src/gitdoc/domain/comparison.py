"""Text comparison rules shared by the interfaces."""

import difflib
import re

MARKER = re.compile(r"\[슬라이드 (\d+) · ID (\d+)( · 숨김)?\]")


def text_diff(original, updated, limit=600, max_chars=120000):
    if not original or not updated:
        return [], False
    rows = difflib.unified_diff(original.splitlines(), updated.splitlines(), n=2, lineterm="")
    next(rows, None)
    next(rows, None)
    return _bounded_rows(rows, limit, max_chars)


def _anchored_diff_rows(left, right):
    # Pin matching edges so repeated body paragraphs cannot shift across an edit.
    left_keys, right_keys = list(left), list(right)
    prefix = 0
    for index, (before, after) in enumerate(zip(left, right)):
        if before != after:
            break
        left_keys[index] = right_keys[index] = (index,)
        prefix += 1
    for offset in range(1, min(len(left), len(right)) - prefix + 1):
        if left[-offset] != right[-offset]:
            break
        left_keys[-offset] = right_keys[-offset] = (-offset,)

    def span(start, end):
        count = end - start
        if count == 0:
            return f"{start},0"
        if count == 1:
            return str(start + 1)
        return f"{start + 1},{count}"

    matcher = difflib.SequenceMatcher(None, left_keys, right_keys, autojunk=False)
    for group in matcher.get_grouped_opcodes(n=2):
        _, left_start, _, right_start, _ = group[0]
        _, _, left_end, _, right_end = group[-1]
        yield f"@@ -{span(left_start, left_end)} +{span(right_start, right_end)} @@"
        for tag, first, last, begin, end in group:
            if tag == "equal":
                yield from (" " + line for line in left[first:last])
                continue
            if tag in ("delete", "replace"):
                yield from ("-" + line for line in left[first:last])
            if tag in ("insert", "replace"):
                yield from ("+" + line for line in right[begin:end])


def paragraph_diff(left, right, limit=600, max_chars=120000):
    """Compare extracted paragraphs, including a successfully read empty body."""
    return _bounded_rows(_anchored_diff_rows(left, right), limit, max_chars)


def _bounded_rows(rows, limit, max_chars):
    lines = []
    remaining = max_chars
    for line in rows:
        if len(lines) == limit or len(line) > remaining:
            return lines, True
        lines.append(line)
        remaining -= len(line)
    return lines, False


def parse_extracted(text):
    """Split extracted PPT text into slides when every block carries a slide ID."""
    slides, current = [], None
    for line in text.splitlines():
        found = MARKER.fullmatch(line)
        if found:
            current = {"number": int(found[1]), "id": int(found[2]), "hidden": bool(found[3]), "lines": []}
            slides.append(current)
        elif current is None:
            return None
        else:
            current["lines"].append(line)
    return slides or None


def aligned_comparison_text(text):
    """Order slides by stable ID so moved slides still compare with themselves."""
    slides = parse_extracted(text)
    if slides is None:
        return None
    order = " → ".join(f"ID {slide['id']}" for slide in slides)
    lines = [f"슬라이드 표시 순서: {order}"]
    for slide in sorted(slides, key=lambda item: item["id"]):
        lines.append(f"[슬라이드 ID {slide['id']}{' · 숨김' if slide['hidden'] else ''}]")
        lines.extend(slide["lines"])
    return "\n".join(lines)


def comparison_text(version):
    text = version["extracted"]
    extension = version["extension"]
    if extension == "ppt" and (aligned := aligned_comparison_text(text)) is not None:
        return aligned
    tag = "페이지" if extension == "pdf" else "슬라이드" if extension in ("pptx", "pptm", "odp") else None
    if tag is None:
        return text
    marker = re.compile(rf"\[{tag} \d+\]")
    return "\n".join(line for line in text.splitlines() if not marker.fullmatch(line))
