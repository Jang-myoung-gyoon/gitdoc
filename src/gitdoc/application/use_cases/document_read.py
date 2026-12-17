"""Read exact versions and page their canonical document structure without writes."""

import re
from itertools import groupby, islice

from gitdoc.application.use_cases import history
from gitdoc.domain.document_blocks import SCHEMA_VERSION, ambiguous_keys, canonical_blocks, changes, digest, encoded

MIN_BUDGET, MAX_BUDGET, DEFAULT_BUDGET = 1024, 512 * 1024, 128 * 1024
MAX_PAGE_ITEMS = 100
LEGACY_TEXT_FORMATS = frozenset(("doc", "hwp", "ppt"))


class ReadLimit(ValueError):
    """A requested page cannot fit the caller's byte budget."""


def exact_versions(repo, document_id, version_ids, max_source):
    if type(document_id) is not int or not 1 <= document_id < 2**63:
        raise ValueError("Invalid document ID.")
    versions = {}
    for version_id in version_ids:
        if type(version_id) is not int or not 1 <= version_id < 2**63:
            raise ValueError("Invalid version ID.")
        row = history.read_version(repo, document_id, version_id)
        if row is None:
            raise ValueError("Version does not belong to the requested document.")
        if row["size"] > max_source:
            raise ReadLimit("Version exceeds the source byte limit.")
        versions[version_id] = row
    records, originals = {}, {}
    for version_id, row in versions.items():
        key = row["extension"], row["size"], row["sha256"]
        if key not in originals:
            originals[key] = history.read_content(repo, document_id, version_id)
        record = {**row, "content": originals[key]}
        # Each legacy version can have different cached text for the same original bytes.
        if row["extension"] in LEGACY_TEXT_FORMATS:
            legacy = history.read_comparison_version(repo, document_id, version_id)
            record["extracted"] = legacy["extracted"]
        records[version_id] = record
    return [records[version_id] for version_id in version_ids]


def read_cursor(cursor, request):
    if cursor is None:
        return 0
    if not re.fullmatch(r"[1-9][0-9]{0,8}\.[0-9a-f]{64}", cursor):
        raise ValueError("Invalid document read cursor.")
    offset = int(cursor.split(".", 1)[0])
    if cursor != next_cursor(offset, request):
        raise ValueError("Cursor does not match this document, version or selection.")
    return offset


def next_cursor(offset, request):
    return f"{offset}.{digest([request, offset])}"


def fits(response, budget):
    return len(encoded(response)) <= budget


def validate_page(limit, max_bytes):
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_ITEMS:
        raise ValueError("Invalid page item limit.")
    if type(max_bytes) is not int or not MIN_BUDGET <= max_bytes <= MAX_BUDGET:
        raise ValueError("Invalid response byte budget.")


def normalize_scope(scope):
    if scope is None:
        return None
    kind = scope.get("kind")
    if kind == "sheet":
        name = scope.get("name")
        if isinstance(name, str) and 1 <= len(name) <= 255:
            return {"kind": kind, "name": name}
    elif kind in ("page", "section", "slide"):
        start = scope.get("start")
        end = start if scope.get("end") is None else scope["end"]
        if type(start) is int and type(end) is int and 1 <= start <= end <= 1048576:
            return {"kind": kind, "start": start, "end": end}
    raise ValueError("Invalid document read scope.")


def item_page(items, key, base, request, cursor, limit, budget):
    start = read_cursor(cursor, request)
    if start > len(items) or (cursor and start == len(items)):
        raise ValueError("Cursor is outside the selected result.")
    stop = min(start + limit, len(items))
    response = {**base, key: [], "image_refs": {}, "next_cursor": None}
    if not fits(response, budget):
        raise ReadLimit("The byte budget cannot hold the response metadata.")
    for index in range(start, stop):
        item, refs = items[index]
        next_value = next_cursor(index + 1, request) if index + 1 < len(items) else None
        response[key].append(item)
        response["image_refs"].update(refs)
        previous_cursor, response["next_cursor"] = response["next_cursor"], next_value
        if not fits(response, budget):
            response[key].pop()
            for identity in refs:
                response["image_refs"].pop(identity)
            response["next_cursor"] = previous_cursor
            if index == start:
                raise ReadLimit(f"Result item {index} exceeds max_bytes; increase the budget or select a smaller range.")
            break
    return response


def block_text(block):
    payload = block["data"]
    if "text" in payload:
        return payload["text"]
    if block["kind"] == "table":
        rows = {number: "\t".join(entry["display"] if entry["display"] is not None else
                                   str(entry["value"] if entry["value"] is not None else "") for entry in row)
                for number, row in groupby(payload["cells"], key=lambda entry: entry["row"])}
        if "row_count" in payload:
            return "\n".join(rows.get(number, "") for number in range(1, payload["row_count"] + 1))
        return "\n".join(rows.values())
    if block["kind"] == "diagram":
        labels = [node.get("label") for node in payload["nodes"]] + payload["confirmed_labels"]
        return "\n".join(label for label in labels if label) if any(labels) else None
    return None


def text_parts(blocks):
    first = True
    for block in blocks:
        value = block_text(block)
        if value is not None:
            yield block, value if first else "\n" + value
            first = False


def text_page(blocks, base, request, cursor, limit, budget, include_locations):
    start = read_cursor(cursor, request)
    offset = start
    parts = list(text_parts(blocks))
    total = sum(len(value) for _, value in parts)
    if start > total or (cursor and start == total):
        raise ValueError("Cursor is outside the selected text.")
    response = {**base, "text": "", "encoding": "utf-8", "next_cursor": None}
    if include_locations:
        response["locations"] = []
    if not fits(response, budget):
        raise ReadLimit("The byte budget cannot hold the response metadata.")
    consumed = 0
    for block, value in parts:
        end = consumed + len(value)
        if offset >= end:
            consumed = end
            continue
        if limit <= 0:
            break
        begin = offset - consumed
        prefix = response["text"]

        def segment(length):
            updated = {**response, "text": prefix + value[begin:begin + length],
                       "next_cursor": next_cursor(offset + length, request) if offset + length < total else None}
            if include_locations:
                updated["locations"] = [*response["locations"], {
                    "id": block["id"], "position": block["position"],
                    "start": len(prefix), "end": len(prefix) + length}]
            return updated

        length = len(value) - begin
        chosen = segment(length)
        if not fits(chosen, budget):
            low, high = 0, length
            while high - low > 1:
                middle = (low + high) // 2
                if fits(segment(middle), budget):
                    low = middle
                else:
                    high = middle
            if not low:
                if offset == start:
                    raise ReadLimit("The byte budget cannot hold a single character and its metadata.")
                break
            response = segment(low)
            break
        response = chosen
        offset += length
        consumed = end
        limit -= 1
    return response


def image_reference(block, document_id, version_id, original_sha):
    if block["kind"] != "image":
        return {}
    identity = block["id"]
    bound = digest([SCHEMA_VERSION, document_id, version_id, original_sha,
                    identity, block["data"]["asset_sha256"]])
    return {identity: f"{identity}.{bound}"}


def selected_blocks(extraction, scope):
    if scope and scope["kind"] not in extraction.coverage["scopes"]:
        raise ValueError("The selected source location type is unavailable for this version.")
    return canonical_blocks(extraction, scope)


class DocumentReads:
    def __init__(self, repo, extract, max_source, max_image):
        self.repo = repo
        self.extract = extract
        self.max_source = max_source
        self.max_image = max_image

    def snapshot(self, document_id, version_id, *, mode, scope, include_locations, block_start, block_end,
                 cursor, limit, max_bytes):
        validate_page(limit, max_bytes)
        scope = normalize_scope(scope)
        if mode not in ("text", "structure"):
            raise ValueError("Invalid document read mode.")
        if block_start < 0 or (block_end is not None and block_end < block_start):
            raise ValueError("Invalid document block window.")
        record, = exact_versions(self.repo, document_id, [version_id], self.max_source)
        extraction = self.extract(record)
        blocks = selected_blocks(extraction, scope)
        stop = len(blocks) if block_end is None else min(block_end, len(blocks))
        selected = list(islice(blocks, min(block_start, stop), stop))
        base = {"schema_version": SCHEMA_VERSION, "document_id": document_id, "version_id": version_id,
                "extension": record["extension"], "coverage": extraction.coverage,
                "total_blocks": len(blocks), "selected_blocks": len(selected)}
        request = ["snapshot", base, record["sha256"], scope, mode, include_locations, block_start, block_end]
        if mode == "text":
            return text_page(selected, base, request, cursor, limit, max_bytes, include_locations)
        items = [(block, image_reference(block, document_id, version_id, record["sha256"])) for block in selected]
        return item_page(items, "blocks", base, request, cursor, limit, max_bytes)

    def delta(self, document_id, base_version_id, target_version_id, *, scope, include_context,
              cursor, limit, max_bytes):
        validate_page(limit, max_bytes)
        scope = normalize_scope(scope)
        left, right = exact_versions(self.repo, document_id, [base_version_id, target_version_id], self.max_source)
        before = self.extract(left)
        same_source = (left["content"] is right["content"] and
                       left["extension"] == right["extension"] and left.get("extracted") == right.get("extracted"))
        after = before if same_source else self.extract(right)
        original = selected_blocks(before, scope)
        updated = original if before is after else selected_blocks(after, scope)
        base = {"schema_version": SCHEMA_VERSION, "document_id": document_id,
                "base_version_id": base_version_id, "target_version_id": target_version_id,
                "base_coverage": before.coverage, "target_coverage": after.coverage,
                "base_blocks": len(original), "target_blocks": len(updated)}
        request = ["delta", SCHEMA_VERSION, document_id, base_version_id, target_version_id,
                   left["sha256"], right["sha256"], scope, include_context]
        items = []
        cross_scope = (ambiguous_keys(canonical_blocks(before), canonical_blocks(after))
                       if scope and before is not after else ())
        if original != updated or cross_scope:
            for change in changes(original, updated, context=include_context, global_ambiguity=cross_scope):
                block = change.get("block")
                refs = image_reference(block, document_id, target_version_id, right["sha256"]) if block else {}
                items.append((change, refs))
        return item_page(items, "operations", base, request, cursor, limit, max_bytes)

    def image(self, document_id, version_id, image_ref, max_bytes):
        if not re.fullmatch(r"b-[0-9a-f]{64}-[1-9][0-9]{0,4}\.[0-9a-f]{64}", image_ref):
            raise ValueError("Invalid document image reference.")
        if type(max_bytes) is not int or not 1 <= max_bytes <= self.max_image:
            raise ValueError("Invalid image byte budget.")
        record, = exact_versions(self.repo, document_id, [version_id], self.max_source)
        identity = image_ref.split(".", 1)[0]
        extraction = self.extract(record)
        for block in canonical_blocks(extraction):
            if block["id"] != identity:
                continue
            if image_reference(block, document_id, version_id, record["sha256"]).get(identity) == image_ref:
                media_type, data = extraction.assets[block["data"]["asset_sha256"]]
                if len(data) > max_bytes:
                    raise ReadLimit("Image exceeds max_bytes.")
                metadata = {"schema_version": SCHEMA_VERSION, "document_id": document_id, "version_id": version_id,
                            "id": identity, "position": block["position"], **block["data"]}
                return metadata, media_type, data
        raise ValueError("Image reference does not belong to the requested document and version.")
