"""Opt-in office_oxide pilot for plain text-box edits on the active slide.

The canvas editor always computes its python-pptx result first. The Rust
package is used only when office_oxide reproduces that result part for part.
Every other case keeps the python-pptx bytes, and the #112 isolated-slide
LibreOffice render handles the preview.
"""

import os
from zipfile import BadZipFile

from lxml import etree
from office_oxide import EditableDocument, OfficeOxideError

from gitdoc.adapters.documents.editing import open_package, parse_part
from gitdoc.adapters.documents.oxide import replace_package
from uploads import MAX_FILE

RUST_TEXT_ENV = "DOCVERS_PPTX_RUST_TEXT"


def rust_text_enabled():
    return os.environ.get(RUST_TEXT_ENV) == "1"


def text_change_blocker(change, target):
    """Return why this text edit is outside the pilot's scope, or None."""
    if not rust_text_enabled():
        return "disabled"
    if change is None:
        return "no-change"
    if "cell" in target:
        return "table-cell"
    if change.get("sized"):
        return "size-runs"
    before, after = change["before"], change["after"]
    if len(before) != len(after):
        return "paragraph-count"
    changed = [number for number, (old, new) in enumerate(zip(before, after)) if old != new]
    if len(changed) != 1:
        return "paragraph-scope"
    old = before[changed[0]]
    if not old.strip() or change.get("runs", 0) != 1:
        return "run-structure"
    return None


def changed_paragraph(change):
    for old, new in zip(change["before"], change["after"]):
        if old != new:
            return old, new
    raise ValueError("no changed paragraph")


def same_packages(reference, candidate):
    """Accept the candidate only when every part matches GitDoc's output."""
    with open_package(reference) as left, open_package(candidate) as right:
        names = left.namelist()
        if sorted(names) != sorted(right.namelist()):
            return False
        for name in names:
            first, second = left.read(name), right.read(name)
            if first == second:
                continue
            if not name.endswith((".xml", ".rels")):
                return False
            if (etree.tostring(parse_part(left, name), method="c14n") !=
                    etree.tostring(parse_part(right, name), method="c14n")):
                return False
    return True


def rust_text_package(source, reference, change, target):
    """Return (bytes, None) from office_oxide or (None, reason) to keep ``reference``."""
    reason = text_change_blocker(change, target)
    if reason:
        return None, reason
    old, new = changed_paragraph(change)
    try:
        # A deck-wide replacement is only unambiguous for a unique paragraph.
        candidate = replace_package(source, "pptx", old, new, 1, opener=EditableDocument.from_bytes)
        if candidate is None:
            return None, "not-unique"
        edited = bytes(candidate)
        if len(edited) > MAX_FILE:
            return None, "size"
        if not same_packages(reference, edited):
            return None, "mismatch"
        return edited, None
    except (OfficeOxideError, BadZipFile, KeyError, ValueError, OSError, RuntimeError, TypeError,
            etree.LxmlError):
        return None, "error"
