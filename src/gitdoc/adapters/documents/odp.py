"""Native ODP text replacement that keeps every untouched package component.

Only one edit combination is handled here: document-wide replacement of a phrase
whose every occurrence lies inside one ODF text node of a slide, so the
formatting of the replaced text is unchanged. Only ``content.xml`` is rewritten.
Every other input or edit returns ``None`` so the caller keeps the existing path.
"""

import os
from zipfile import ZIP_STORED

from lxml import etree

from formats import ODF_MIMETYPES
from gitdoc.adapters.documents.odt import CONTENT, MANIFEST, PARAGRAPHS, inline_groups, q

NATIVE_ENV = "GITDOC_ODP_NATIVE_EDIT"
# Input and edit combinations enabled by default. Each one needs the installed-editor
# release evidence ``odp/native-text-replace`` on both macOS and Windows.
DEFAULT_COMBINATIONS = frozenset({"replace_text"})
MAX_MATCHES = 10000
NOTES = "{urn:oasis:names:tc:opendocument:xmlns:presentation:1.0}notes"


def native_enabled(combination):
    setting = os.environ.get(NATIVE_ENV, "").strip().lower()
    if setting in ("0", "false", "off", "no"):
        return False
    return combination in DEFAULT_COMBINATIONS


def supported_package(package):
    """Return True when the package can be rewritten without touching other parts."""
    entries = package.infolist()
    if not entries or entries[0].filename != "mimetype" or entries[0].compress_type != ZIP_STORED:
        return False
    if package.read("mimetype") != ODF_MIMETYPES["odp"]:
        return False
    names = {entry.filename for entry in entries}
    if CONTENT not in names or MANIFEST not in names:
        return False
    if any(name.startswith(("Basic/", "Scripts/")) or
           name.lower().startswith("meta-inf/") and "signature" in name.lower() for name in names):
        return False
    return True


def slide_paragraphs(presentation):
    """Paragraphs on slides; speaker notes are outside this edit combination."""
    for page in presentation.iterchildren(q("draw:page")):
        for node in page.iter(*PARAGRAPHS):
            if not any(ancestor.tag == NOTES for ancestor in node.iterancestors()):
                yield node


def collapsed_safe(old, new):
    """ODF collapses whitespace in text nodes; keep the rendered spacing unchanged."""
    if "  " in new and "  " not in old:
        return False
    return old.startswith(" ") == new.startswith(" ") and old.endswith(" ") == new.endswith(" ")


def page_signature(presentation):
    """Slide order, names, hidden state and element structure outside text values."""
    return [
        (dict(page.attrib), [(node.tag, dict(node.attrib)) for node in page.iter() if isinstance(node.tag, str)])
        for page in presentation.iterchildren(q("draw:page"))
    ]


def replace_odp_text(data, find, replacement, open_package, parse_part, rewrite_package, max_file, metrics=None):
    """Return the edited ODP bytes, or None when the edit needs the existing path."""
    if not native_enabled("replace_text") or not find or find == replacement:
        return None
    with open_package(data) as package:
        if not supported_package(package):
            return None
        content = parse_part(package, CONTENT)
        manifest = parse_part(package, MANIFEST)
        if (content.tag != q("office:document-content") or manifest.tag != q("manifest:manifest") or
                any(manifest.iter(q("manifest:encryption-data")))):
            return None
        presentation = content.find(f"{q('office:body')}/{q('office:presentation')}")
        if presentation is None:
            return None
        before = page_signature(presentation)
        paragraphs = list(slide_paragraphs(presentation))
        if any(any(child.tag in PARAGRAPHS for child in node.iterdescendants()) for node in paragraphs):
            return None
        edits = []
        for paragraph in paragraphs:
            groups = inline_groups(paragraph)
            joined = "".join(slot.text for group in groups for slot in group)
            expected = joined.count(find)
            found = 0
            for group in groups:
                for slot in group:
                    if slot.field is None:
                        continue
                    old = slot.text
                    count = old.count(find)
                    if not count:
                        continue
                    new = old.replace(find, replacement)
                    if not collapsed_safe(old, new):
                        return None
                    edits.append((slot, new))
                    found += count
            # Occurrences that cross formatting, links or whitespace elements stay on the existing path.
            if found != expected:
                return None
        total = sum(slot.text.count(find) for slot, _ in edits)
        if not edits or total > MAX_MATCHES:
            return None
        for slot, new in edits:
            setattr(slot.node, slot.field, new or None)
        if page_signature(presentation) != before:
            return None
        part = etree.tostring(content, encoding="UTF-8", xml_declaration=True)
        if len(part) > 16 * 1024 * 1024:
            return None
        result = rewrite_package(package, {CONTENT: part})
    if len(result) > max_file:
        raise ValueError("문서가 최대 파일 크기를 초과했습니다.")
    if metrics is not None:
        metrics.update({"odp_backend": "native", "converter_called": False, "replacements": total})
    return result
