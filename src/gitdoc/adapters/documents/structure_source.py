"""Bounded extraction primitives shared by the original-format readers."""

import hashlib
import io
import json
import posixpath
import re
from zipfile import ZipFile

from PIL import Image

from extract import read_xml
from gitdoc.domain.document_blocks import Block, Extraction

MAX_SOURCE = 24 * 1024 * 1024
MAX_IMAGE = 2 * 1024 * 1024
MAX_PIXELS = 8_000_000
MAX_BLOCKS = 5000
MAX_CELLS = 25000
MAX_UNPACKED = 64 * 1024 * 1024
MIME_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}
MEASURE = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class ExtractionLimit(ValueError):
    """The version exceeds this reader's resource limits."""


def tag(node):
    return node.tag.rsplit("}", 1)[-1]


def embedded_path(part, target):
    if not target or target.startswith("//") or any(char in target for char in ":\\?#"):
        return None
    location = (target.lstrip("/") if target.startswith("/") else
                posixpath.normpath(posixpath.join(posixpath.dirname(part), target)))
    return None if location in ("", ".", "..") or location.startswith("../") else location


class Package(ZipFile):
    def __init__(self, data):
        super().__init__(io.BytesIO(data))
        try:
            parts = self.infolist()
            if (len(parts) > 2500 or len({p.filename for p in parts}) != len(parts) or
                    sum(p.file_size for p in parts) > MAX_UNPACKED or
                    any(p.file_size > 16 * 1024 * 1024 or p.flag_bits & 1 for p in parts)):
                raise ExtractionLimit("Document package exceeds the part, expansion or encryption limit.")
            self.names = frozenset(p.filename for p in parts)
            self.node_count = 0
            self.raster_parts = {}
        except BaseException:
            self.close()
            raise

    def xml(self, part):
        root = read_xml(self, part)
        pending = [(root, 0)]
        while pending:
            node, depth = pending.pop()
            self.node_count += 1
            if depth > 64 or self.node_count > 450000:
                raise ExtractionLimit("Document XML exceeds the element or depth limit.")
            pending.extend((child, depth + 1) for child in reversed(node))
        return root

    def relationships(self, part):
        folder, filename = posixpath.split(part)
        rels = posixpath.join(folder, "_rels", filename + ".rels")
        if rels not in self.names:
            return {}
        targets = {}
        for rel in self.xml(rels):
            key = rel.get("Id")
            target = embedded_path(part, rel.get("Target")) if rel.get("TargetMode") != "External" else None
            targets[key] = None if key in targets else target
        return targets

    def image(self, part, collector, source, **metadata):
        if part not in self.names:
            collector.unreadable(source, "image", "local_image_unavailable", **metadata)
        elif self.getinfo(part).file_size > MAX_IMAGE:
            collector.unreadable(source, "image", "image_byte_limit", **metadata)
        else:
            if part not in self.raster_parts:
                pixels = self.read(part)
                self.raster_parts[part] = pixels, hashlib.sha256(pixels).hexdigest()
            pixels, checksum = self.raster_parts[part]
            collector.image(pixels, {**source, "image_part": part}, checksum=checksum, **metadata)


class Collector:
    def __init__(self, coverage):
        self.result = Extraction([], {}, coverage)
        self.payload_size = 0
        self.asset_size = 0
        self.decoded = {}
        self.decoded_pixels = 0
        self.cells = 0

    def emit(self, kind, source, *, native=None, **data):
        self.cells += len(data.get("cells", ()))
        if len(self.result.blocks) >= MAX_BLOCKS or self.cells > MAX_CELLS:
            raise ExtractionLimit("Document exceeds the structure block, cell or content limit.")
        # Measure incrementally before creating an encoded table with repeated cell values.
        for fragment in MEASURE.iterencode([data, source]):
            self.payload_size += len(fragment.encode("utf-8"))
            if self.payload_size > 20 * 1024 * 1024:
                raise ExtractionLimit("Document exceeds the structure block, cell or content limit.")
        self.result.blocks.append(Block(kind, data, source, native))

    def unreadable(self, source, content_type, reason, *, native=None, **data):
        self.emit("unreadable", source, native=native, content_type=content_type, reason=reason, **data)

    def image(self, data, source, *, native=None, alt_text=None, title=None, caption=None,
              evidence="embedded", labels=(),
              checksum=None):
        if len(data) > MAX_IMAGE:
            self.unreadable(source, "image", "image_byte_limit", native=native,
                            alt_text=alt_text, title=title, caption=caption)
            return
        checksum = checksum or hashlib.sha256(data).hexdigest()
        if checksum not in self.decoded:
            self.decoded[checksum] = self.decode_image(data, checksum)
        decoded = self.decoded[checksum]
        if isinstance(decoded, str):
            self.unreadable(source, "image", decoded, native=native, alt_text=alt_text, title=title, caption=caption)
            return
        width, height, media_type = decoded
        self.emit("image", source, native=native, media_type=media_type, width=width, height=height,
                  byte_length=len(data), asset_sha256=checksum, alt_text=alt_text, title=title, caption=caption,
                  evidence=evidence, relationship_support="unsupported", confirmed_labels=list(labels))

    def decode_image(self, data, checksum):
        try:
            with Image.open(io.BytesIO(data), formats=list(MIME_TYPES)) as image:
                width, height = image.size
                media_type = MIME_TYPES[image.format]
                pixels = width * height
                if pixels > MAX_PIXELS or getattr(image, "is_animated", False):
                    return "image_pixel_or_frame_limit"
                self.decoded_pixels += pixels
                if self.decoded_pixels > 48_000_000:
                    return "total_image_pixel_budget"
                image.verify()
            # verify() checks the container. Also require a decodable frame.
            with Image.open(io.BytesIO(data), formats=list(MIME_TYPES)) as image:
                image.load()
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            return "unsupported_or_invalid_image"
        self.asset_size += len(data)
        if self.asset_size > 20 * 1024 * 1024:
            raise ExtractionLimit("Document exceeds the total extracted image limit.")
        self.result.assets[checksum] = (media_type, data)
        return width, height, media_type


def cell(address, row, column, value, display, **metadata):
    return {"address": address, "row": row, "column": column,
            "value": value, "display": display, **metadata}


def small_int(value, default=1, *, limit=16384):
    if not value or not re.fullmatch(r"[0-9]{1,7}", value):
        return default
    parsed = int(value)
    if parsed > limit:
        raise ExtractionLimit("Table coordinate or repeat count exceeds the limit.")
    return parsed
