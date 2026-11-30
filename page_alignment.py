"""Pair pages in order using fingerprints of their rendered content."""

import gzip
import io
import json
import tempfile
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
from math import ceil
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from defusedxml import DefusedXmlException

from pypdfium2 import PDFIUM_INFO, PdfDocument, PdfiumError

from extract import ZIP_MARKERS, ordered_parts
from preview import PDFIUM_LOCK
from store import ANCESTORS, database, find_version


def thumbnail(page, width, height):
    bitmap = page.render(scale=min(72 / max(width, height), 1), grayscale=True,
                         may_draw_forms=False, draw_annots=True)
    try:
        tiles = bytes(bitmap.buffer)
        return b"".join(tiles[row:row + bitmap.width]
                        for row in range(0, bitmap.stride * bitmap.height, bitmap.stride))
    finally:
        bitmap.close()


def render_fingerprints(path):
    with PDFIUM_LOCK, PdfDocument(path) as document:
        result = []
        for page in document:
            try:
                width, height = page.get_size()
                if width <= 0 or height <= 0:
                    result.append((None, None))
                    continue
                bitmap = page.render(scale=min(240 / max(width, height), 1),
                                     may_draw_forms=False, draw_annots=True, prefer_bgrx=True)
                try:
                    key = (round(width, 2), round(height, 2), sha256(bitmap.buffer).digest())
                finally:
                    bitmap.close()
                result.append((key, thumbnail(page, width, height)))
            except (PdfiumError, ValueError, OverflowError):
                result.append((None, None))
            finally:
                page.close()
        return tuple(result)


def fingerprints(path):
    return cached_fingerprints(Path(path))


@lru_cache(maxsize=48)
def cached_fingerprints(path):
    # Preview paths are content-addressed and already include the font policy.
    cached = path.with_suffix(f".pages-v1-{PDFIUM_INFO.build}.json.gz")
    try:
        with gzip.open(cached, "rt", encoding="ascii") as stream:
            return tuple(((width, height, bytes.fromhex(key)), bytes.fromhex(image))
                         for width, height, key, image in json.load(stream))
    except (OSError, EOFError, TypeError, ValueError):
        pass

    pages = render_fingerprints(path)
    store_fingerprints(path, pages)
    return pages


def store_fingerprints(path, pages):
    if any(key is None for key, _ in pages):
        return
    cached = path.with_suffix(f".pages-v1-{PDFIUM_INFO.build}.json.gz")
    try:
        with tempfile.TemporaryDirectory(dir=cached.parent) as folder:
            temporary = Path(folder) / cached.name
            with gzip.open(temporary, "wt", encoding="ascii", compresslevel=1) as stream:
                json.dump([(width, height, key.hex(), image.hex())
                           for (width, height, key), image in pages], stream)
            temporary.replace(cached)
    except OSError:
        pass


def reuse_fingerprints(base, draft, pages):
    values = list(fingerprints(base))
    for index, (path, page) in pages.items():
        values[index] = fingerprints(path)[page - 1]
    store_fingerprints(draft, values)
    record = {"base": base.name, "changed": sorted(pages)}
    marker = draft.with_suffix(".reused-pages.json")
    with tempfile.TemporaryDirectory(dir=marker.parent) as folder:
        temporary = Path(folder) / marker.name
        temporary.write_text(json.dumps(record), encoding="ascii")
        temporary.replace(marker)


def reused_pages(paths, pairs):
    if len(paths) != 2 or not all(paths):
        return [False] * len(pairs)
    left, right = map(Path, paths)
    for base, draft in ((left, right), (right, left)):
        try:
            record = json.loads(draft.with_suffix(".reused-pages.json").read_text(encoding="ascii"))
            if record["base"] == base.name:
                changed = set(record["changed"])
                return [a is not None and a == b and a - 1 not in changed for a, b in pairs]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [False] * len(pairs)


def positional_pages(counts):
    return [[number if number <= count else None for count in counts]
            for number in range(1, max(counts, default=0) + 1)]


def inserted_pages(shorter, longer):
    if len(shorter) >= len(longer):
        return None
    result = []
    position = 0
    for number, key in enumerate(longer, 1):
        if position < len(shorter) and key == shorter[position]:
            position += 1
            result.append([position, number])
        else:
            result.append([None, number])
    return result if position == len(shorter) else None


def near_page_keys(before, after, left, a, right, b):
    """Find one-to-one visual matches within a gap between exact matches."""
    left_keys = [("left", i) for i in range(left, a)]
    right_keys = [("right", j) for j in range(right, b)]
    window = abs((a - left) - (b - right)) + 8
    candidates = [[] for _ in left_keys]
    reverse = [[] for _ in right_keys]
    for i, (before_key, image) in enumerate(before[left:a]):
        if image is None:
            continue
        for j in range(max(0, i - window), min(len(right_keys), i + window + 1)):
            after_key, other = after[right + j]
            if other is None or before_key[:2] != after_key[:2] or len(image) != len(other):
                continue
            # A small printed page number can move without changing the page's identity.
            limit = len(image) * 0.24
            difference = 0
            for x, y in zip(image, other):
                difference += abs(x - y)
                if difference > limit:
                    break
            else:
                candidates[i].append(j)
                reverse[j].append(i)
    for i, options in enumerate(candidates):
        if len(options) == 1 and len(reverse[options[0]]) == 1:
            right_keys[options[0]] = left_keys[i]
    return left_keys, right_keys


def matching_blocks(before, after):
    if len(before) * len(after) > 250_000:
        yield from SequenceMatcher(None, before, after, autojunk=False).get_matching_blocks()
        return
    width = len(after)
    lengths = [[0] * (width + 1) for _ in range(len(before) + 1)]
    for i in range(len(before) - 1, -1, -1):
        row, below = lengths[i], lengths[i + 1]
        for j in range(width - 1, -1, -1):
            row[j] = 1 + below[j + 1] if before[i] == after[j] else max(below[j], row[j + 1])
    i = j = 0
    while i < len(before) and j < width:
        if before[i] == after[j]:
            left, right = i, j
            while i < len(before) and j < width and before[i] == after[j]:
                i += 1
                j += 1
            yield left, right, i - left
        elif lengths[i + 1][j] >= lengths[i][j + 1]:
            i += 1
        else:
            j += 1
    yield len(before), width, 0


def match_pages(before, after, *, renders=None):
    # Give unreadable pages unique keys so they never anchor an alignment.
    keys = [[key if key is not None else (side, index) for index, key in enumerate(versions)]
            for side, versions in enumerate((before, after))]
    inserted = inserted_pages(*keys)
    if inserted is not None:
        return inserted
    deleted = inserted_pages(*reversed(keys))
    if deleted is not None:
        return [[after, before] for before, after in deleted]
    pairs = []
    left = right = 0
    for a, b, size in matching_blocks(*keys):
        # Without an unchanged anchor inside a gap, compare its common span as edits.
        if renders and a > left and b > right:
            gap = match_pages(*near_page_keys(*renders, left, a, right, b))
            pairs.extend([left + i if i else None, right + j if j else None] for i, j in gap)
        else:
            pairs.extend([left + offset + 1 if left + offset < a else None,
                          right + offset + 1 if right + offset < b else None]
                         for offset in range(max(a - left, b - right)))
        pairs.extend([a + offset + 1, b + offset + 1] for offset in range(size))
        left, right = a + size, b + size
    return pairs


def aligned_pages(paths, counts, *, keep=None):
    fallback = counts if keep is None else list(map(len, keep))
    if len(paths) != 2 or not all(paths) or (paths[0] == paths[1] and keep is None):
        return positional_pages(fallback)
    try:
        before, after = (fingerprints(path) for path in paths)
    except (PdfiumError, OSError, ValueError):
        return positional_pages(fallback)
    if [len(before), len(after)] != list(counts):
        return positional_pages(fallback)
    if keep is not None:
        before, after = (tuple(pages[i - 1] for i in selected)
                         for pages, selected in zip((before, after), keep))
    return match_pages([key for key, _ in before], [key for key, _ in after], renders=(before, after))


def compact_footer(before, after):
    key, left = before
    other_key, right = after
    if not key or not other_key or key[:2] != other_key[:2] or left == right or len(left) != len(right):
        return None
    width, height = key[:2]
    columns = ceil(width * min(72 / max(width, height), 1))
    if columns < 1 or len(left) % columns:
        return None
    lines = len(left) // columns
    changed = [divmod(i, columns) for i, (a, b) in enumerate(zip(left, right)) if abs(a - b) >= 7]
    if not changed:
        return None
    first_y, last_y = changed[0][0], changed[-1][0]
    first_x = min(x for _, x in changed)
    last_x = max(x for _, x in changed)
    if first_y < lines * 0.89 or last_y - first_y + 1 > lines * 0.06 or last_x - first_x + 1 > columns * 0.09:
        return None
    return (first_x / columns, first_y / lines, (last_x + 1) / columns, (last_y + 1) / lines)


def recurring_footers(before, after, pairs):
    candidates = []
    for left, right in pairs:
        box = compact_footer(before[left - 1], after[right - 1]) if left and right and left != right else None
        candidates.append((right - left, box) if box else None)
    masks = []
    for i, candidate in enumerate(candidates):
        if candidate is None:
            masks.append(None)
            continue
        offset, box = candidate
        nearby = sum(peer is not None and peer[0] == offset and all(
            abs((box[axis] + box[axis + 2]) - (peer[1][axis] + peer[1][axis + 2])) <= 0.08
            for axis in (0, 1)
        ) for peer in candidates[max(0, i - 4):i + 5])
        # Use this hint only for a repeated footer at the same position after a page shift.
        # The renderer still checks the full-resolution difference against the hint.
        masks.append((max(0, box[0] - 0.035), max(0.88, box[1] - 0.045),
                      min(1, box[2] + 0.035), min(1, box[3] + 0.045)) if nearby >= 3 else None)
    return masks


def footer_regions(paths, pairs):
    if len(paths) == 2 and all(paths) and any(a and b and a != b for a, b in pairs):
        try:
            before, after = (fingerprints(path) for path in paths)
            if all((a is None or a <= len(before)) and (b is None or b <= len(after)) for a, b in pairs):
                return recurring_footers(before, after, pairs)
        except (PdfiumError, OSError, ValueError):
            pass
    return [None] * len(pairs)


def page_lineage(db, document_id, version_id, count):
    steps = []
    fields = ("id, sha256, base_id, restored_from, merge_parent_id, page_base_count, "
              "page_insert_before, page_insert_count, page_delete_at")
    current = find_version(db, document_id, version_id, fields)
    while current:
        parent = None
        base, inserted = current["page_base_count"], current["page_insert_count"]
        start = current["page_insert_before"]
        deleted = current["page_delete_at"]
        if (base and inserted is not None and count == base + inserted - bool(deleted)
                and (inserted == 0 or start and 1 <= start <= base + 1)
                and (not deleted or inserted == 0 and 1 <= deleted <= base)):
            parent = find_version(db, document_id, current["base_id"], fields)
            if parent:
                if inserted:
                    steps.append((current["id"], start, inserted))
                elif deleted:
                    steps.append((current["id"], deleted, 0))
                count = base
        if parent is None:
            for candidate in (current["restored_from"], current["base_id"], current["merge_parent_id"]):
                old = find_version(db, document_id, candidate, fields) if candidate else None
                if old and old["sha256"] == current["sha256"]:
                    parent = old
                    break
        if parent is None:
            break
        current = parent
    root = (current["id"] if current else version_id, count)
    pages = [(root[0], i) for i in range(1, count + 1)]
    for version, start, inserted in reversed(steps):
        if inserted:
            pages[start - 1:start - 1] = [(version, i) for i in range(1, inserted + 1)]
        else:
            pages.pop(start - 1)
    return root, pages


def with_recorded_gaps(pairs, keep, counts):
    result = []
    source = []
    next_page = [1, 1]
    for pair in [*pairs, [len(keep[0]) + 1, len(keep[1]) + 1]]:
        mapped = [keep[side][i - 1] if i and i <= len(keep[side]) else None for side, i in enumerate(pair)]
        for side, index in enumerate(pair):
            if index is None:
                continue
            stop = mapped[side] or counts[side] + 1
            for number in range(next_page[side], stop):
                result.append([number, None] if side == 0 else [None, number])
                source.append("recorded")
            next_page[side] = stop + 1
        if any(mapped):
            result.append(mapped)
            source.append("inferred" if None in mapped else None)
    return result, source


def reordered_slides(db, document_id, ids, paths, counts):
    if counts[0] != counts[1] or counts[0] < 2 or paths[0] == paths[1]:
        return None
    versions = [find_version(db, document_id, number, "extension") for number in ids]
    if any(version is None or version["extension"] != "pptx" for version in versions):
        return None
    orders = []
    try:
        for number in ids:
            record = find_version(db, document_id, number, "content")
            with ZipFile(io.BytesIO(record["content"])) as package:
                orders.append([slide for (slide,), _ in ordered_parts(
                    package, ZIP_MARKERS["pptx"], "sldId", ("id",))])
        before, after = orders
        if (len(before) != counts[0] or len(after) != counts[1] or before == after or
                len(set(before)) != len(before) or None in before or set(before) != set(after)):
            return None
        before_positions = {identity: index for index, identity in enumerate(before, 1)}
        pairs = [[before_positions[identity], index] for index, identity in enumerate(after, 1)]
        left, right = (fingerprints(path) for path in paths)
        # The same slide IDs can be issued by unrelated PPTX packages. Require
        # exact rendered matches before treating non-monotonic pairs as moves.
        if len(left) != len(before) or len(right) != len(after) or any(
                left[a - 1][0] is None or left[a - 1][0] != right[b - 1][0] for a, b in pairs):
            return None
    except (BadZipFile, DefusedXmlException, KeyError, OSError, PdfiumError, SyntaxError, ValueError):
        return None
    return pairs, ["reordered" if a != b else None for a, b in pairs]


def comparison_pages(document_id, ids, paths, counts):
    if len(ids) != 2 or not all(paths):
        pairs = aligned_pages(paths, counts)
        return pairs, [None] * len(pairs)
    with database(readonly=True) as db:
        slides = reordered_slides(db, document_id, ids, paths, counts)
        if slides is not None:
            return slides
        (left, before), (right, after) = [page_lineage(db, document_id, version, count)
                                         for version, count in zip(ids, counts)]
        if left == right:
            pairs, previous_left, previous_right = [], 0, 0
            # Page identities from the same source stay ordered through recorded edits.
            right_positions = {key: i for i, key in enumerate(after)}
            shared = [(i, right_positions[key]) for i, key in enumerate(before) if key in right_positions]
            for i, j in [*shared, (len(before), len(after))]:
                pairs.extend([page + 1, None] for page in range(previous_left, i))
                pairs.extend([None, page + 1] for page in range(previous_right, j))
                if i < len(before):
                    pairs.append([i + 1, j + 1])
                previous_left, previous_right = i + 1, j + 1
            return pairs, ["recorded" if None in pair else None for pair in pairs]
        keep = []
        for side, (root, pages) in enumerate(((left, before), (right, after))):
            opposite = ids[1 - side]
            inserted = {version for version, _ in pages if version != root[0]}
            forced = {version for version in inserted if db.execute(
                ANCESTORS + "SELECT 1 FROM ancestors WHERE id = ?", (version, opposite)).fetchone()}
            keep.append([i for i, (version, _) in enumerate(pages, 1) if version not in forced])
    if list(map(len, keep)) == list(counts):
        pairs = aligned_pages(paths, counts)
        return pairs, ["inferred" if None in pair else None for pair in pairs]
    pairs = aligned_pages(paths, counts, keep=keep)
    return with_recorded_gaps(pairs, keep, counts)
