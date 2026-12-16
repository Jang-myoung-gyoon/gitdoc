"""Canonical blocks and a replayable comparison of two immutable snapshots."""

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
from json import dumps

SCHEMA_VERSION = 1


def encoded(value):
    return dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                 allow_nan=False).encode("utf-8")


def digest(value):
    return sha256(encoded(value)).hexdigest()


@dataclass
class Block:
    kind: str
    payload: dict
    source: dict
    native: str | None = None


@dataclass
class Extraction:
    blocks: list
    assets: dict
    coverage: dict


def canonical_blocks(extraction, scope=None):
    # Assign IDs before filtering so independent reads and all scopes agree.
    native_counts = Counter((block.kind, block.native) for block in extraction.blocks if block.native)
    occurrences = Counter()
    blocks = []
    for block in extraction.blocks:
        checksum = digest([block.kind, block.payload])
        native = block.native if native_counts[block.kind, block.native] == 1 else None
        key = digest([block.kind, "native", native]) if native else checksum
        occurrences[key] += 1
        identity = f"b-{key}-{occurrences[key]}"
        if scope and not in_scope(block.source, scope):
            continue
        blocks.append({"id": identity, "kind": block.kind, "sha256": checksum,
                       "position": {"order": len(blocks), "source": block.source},
                       "data": block.payload})
    return blocks


def in_scope(source, scope):
    value = source.get(scope["kind"])
    if scope["kind"] == "sheet":
        return value == scope["name"]
    return value is not None and scope["start"] <= value <= scope["end"]


def increasing_ids(pairs):
    """Keep a longest in-order subsequence. Inserts and deletes don't shift its members."""
    tails, indexes, previous = [], [], []
    for index, (_, old_order) in enumerate(pairs):
        slot = bisect_left(tails, old_order)
        previous.append(indexes[slot - 1] if slot else None)
        if slot == len(tails):
            tails.append(old_order)
            indexes.append(index)
        else:
            tails[slot] = old_order
            indexes[slot] = index
    keep = set()
    index = indexes[-1] if indexes else None
    while index is not None:
        keep.add(pairs[index][0])
        index = previous[index]
    return keep


def stationary_ids(after, old, previous_ids):
    positions = [(block["id"], old[previous_ids[block["id"]]]["position"]["order"])
                 for block in after if block["id"] in previous_ids]
    pdf = any(block["position"]["source"].get("coordinate_system") == "pdf_user_space_points" for block in after)
    if not pdf:
        return increasing_ids(positions)
    text_ids = {block["id"] for block in after if block["kind"] == "paragraph"
                and block["data"].get("evidence") == "pdf_text_layer"}
    text_anchors = increasing_ids([pair for pair in positions if pair[0] in text_ids])
    # PDF page graphics and unreadable regions follow their page. They may cross a
    # text line during pagination without changing the order of the digital text.
    keep = set(text_anchors)
    previous_order = -1
    gap = []
    for identity, order in chain(positions, [(None, len(old))]):
        if identity is None or identity in text_anchors:
            keep.update(increasing_ids([pair for pair in gap if previous_order < pair[1] < order]))
            previous_order = order
            gap.clear()
        elif identity not in text_ids:
            gap.append((identity, order))
    return keep


def repeated_groups(blocks):
    groups = defaultdict(list)
    for block in blocks:
        groups[block["id"].rsplit("-", 1)[0]].append(block)
    return groups


def repeat_context(blocks, stable):
    """Index each occurrence by its nearest uniquely matchable neighbors."""
    previous = None
    neighbors = []
    for block in blocks:
        neighbors.append([previous, None])
        if block["id"] in stable:
            previous = block["id"]
    following = None
    for index in range(len(blocks) - 1, -1, -1):
        neighbors[index][1] = following
        if blocks[index]["id"] in stable:
            following = blocks[index]["id"]
    return neighbors


def order_ranges(blocks):
    ranges = []
    for block in blocks:
        index = block["position"]["order"]
        if ranges and ranges[-1]["end"] == index:
            ranges[-1]["end"] += 1
        else:
            ranges.append({"start": index, "end": index + 1})
    return ranges


def ambiguity(before, after, old_groups, new_groups):
    repeated = {key for groups in (old_groups, new_groups) for key, items in groups.items() if len(items) > 1}
    stable = {block["id"] for key, items in old_groups.items()
              if key not in repeated and key in new_groups for block in items}
    neighbors = repeat_context(before, stable), repeat_context(after, stable)
    for key in sorted(repeated):
        old = old_groups.get(key, [])
        new = new_groups.get(key, [])
        if not old or not new:
            continue

        def signature(items, context):
            return [(item["position"]["source"], context[item["position"]["order"]]) for item in items]

        def interior(sequence, group):
            first = group[0]["position"]["order"]
            last = group[-1]["position"]["order"]
            return [block["id"] for block in sequence[first:last + 1]]

        if (signature(old, neighbors[0]) != signature(new, neighbors[1]) or
                interior(before, old) != interior(after, new)):
            yield old, new


def table_replacements(before, after, old, new, old_groups, new_groups):
    """Recognize a single edited table between the same uniquely matched anchors."""
    stable = {items[0]["id"] for key, items in old_groups.items()
              if len(items) == len(new_groups.get(key, ())) == 1 and items[0]["kind"] != "unreadable"}
    left, right = repeat_context(before, stable), repeat_context(after, stable)
    gaps = defaultdict(list)
    for index, block in enumerate(before):
        if block["id"] not in new:
            gaps[tuple(left[index])].append(block)
    targets = Counter(tuple(right[index]) for index, block in enumerate(after) if block["id"] not in old)
    for index, block in enumerate(after):
        if block["id"] in old or block["kind"] != "table":
            continue
        anchors = tuple(right[index])
        candidates = gaps[anchors]
        if targets[anchors] != 1 or len(candidates) != 1 or None in anchors:
            continue
        prior = candidates[0]
        if prior["kind"] != "table" or prior["position"]["source"] != block["position"]["source"]:
            continue
        before_cells = {cell["address"]: cell for cell in prior["data"]["cells"]}
        after_cells = {cell["address"]: cell for cell in block["data"]["cells"]}
        if before_cells.keys() == after_cells.keys() and any(
            cell == after_cells[address] and cell["display"] for address, cell in before_cells.items()
        ):
            yield prior["id"], block["id"]


def ambiguous_keys(before, after):
    return {left[0]["id"].rsplit("-", 1)[0]
            for left, _ in ambiguity(before, after, repeated_groups(before), repeated_groups(after))}


def changes(before, after, *, context=False, global_ambiguity=()):
    old = {block["id"]: block for block in before}
    new = {block["id"]: block for block in after}
    excluded_old, excluded_new = set(), set()
    old_groups, new_groups = repeated_groups(before), repeated_groups(after)
    local_ambiguity = ambiguous_keys(before, after)
    for key in sorted(local_ambiguity.union(global_ambiguity)):
        left, right = old_groups.get(key, []), new_groups.get(key, [])
        excluded_old.update(block["id"] for block in left)
        excluded_new.update(block["id"] for block in right)
        # Bound the records independently of the number of repeated occurrences.
        old_ranges, new_ranges = order_ranges(left), order_ranges(right)
        for side, ranges in (("before", old_ranges), ("after", new_ranges)):
            for region in ranges:
                yield {"op": "resync", "side": side, "range": region,
                       "reason": "ambiguous_repeated_content"}

    previous_ids = {key: key for key in new.keys() & old.keys() if key not in excluded_old | excluded_new}
    previous_ids.update({target: base for base, target in table_replacements(before, after, old, new, old_groups, new_groups)
                         if base not in excluded_old and target not in excluded_new})
    stationary = stationary_ids(after, old, previous_ids)
    retained = set(previous_ids.values()) | excluded_old
    for block in before:
        if block["id"] not in retained:
            yield operation("remove", block, None, False, before, after, context)
    for block in after:
        key = block["id"]
        if key in excluded_new:
            continue
        prior = old.get(previous_ids.get(key))
        if prior is None:
            yield operation("add", None, block, False, before, after, context)
            continue
        moved = key not in stationary
        if block["sha256"] != prior["sha256"]:
            yield operation("update", prior, block, moved, before, after, context)
        elif moved or block["position"]["source"] != prior["position"]["source"]:
            yield operation("move", prior, block, moved, before, after, context)


def operation(kind, old, new, moved, before, after, context):
    def reference(block):
        return None if block is None else {key: block[key] for key in ("id", "sha256", "position")}

    pdf_layout = new and new["position"]["source"].get("coordinate_system") == "pdf_user_space_points" and (
        new["kind"] != "paragraph" or new["data"].get("evidence") != "pdf_text_layer")
    result = {"op": kind, "before": reference(old), "after": reference(new), "reinsert": moved,
              "reading_order_changed": bool(moved and not pdf_layout),
              "placement_changed": bool(old and new and (old["position"]["source"] != new["position"]["source"]
                                                         or (moved and pdf_layout)))}
    if kind in ("add", "update"):
        result["block"] = new
    if context:
        def neighbors(block, sequence):
            if block is None:
                return None
            index = block["position"]["order"]
            return {"previous_id": sequence[index - 1]["id"] if index else None,
                    "next_id": sequence[index + 1]["id"] if index + 1 < len(sequence) else None}

        result["context"] = {"before": neighbors(old, before), "after": neighbors(new, after)}
    return result
