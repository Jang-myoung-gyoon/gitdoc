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
