"""Revision-scoped Word geometry and immutable rasters for the editor."""

import json
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from desktop import docx_layout
from font_policy import policy_key
from preview import PreviewError, render_docx_layout


def font_policy(worker, fonts):
    paths = (worker, *(Path(font["path"]) for font in fonts))
    stamps = []
    for path in paths:
        info = path.stat()
        stamps.append((path, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino))
    faces = tuple((font["index"], font["slant"]) for font in fonts)
    return policy_key(), tuple(stamps), faces


@dataclass
class Revision:
    directory: tempfile.TemporaryDirectory
    policy: tuple
    fonts: list
    size: tuple
    locations: list
    page_keys: dict = field(default_factory=dict)

    @property
    def path(self):
        return Path(self.directory.name)


class DocxFrames:
    def __init__(self, page_limit):
        self.page_limit = page_limit
        self.directory = tempfile.TemporaryDirectory(prefix="gitdoc-docx-frames-")
        self.revisions = OrderedDict()
        self.images = OrderedDict()

    def close(self):
        for revision in self.revisions.values():
            revision.directory.cleanup()
        self.revisions.clear()
        self.images.clear()
        self.directory.cleanup()

    def keep_revision(self, digest):
        for key in list(self.revisions):
            if key != digest:
                self.revisions.pop(key).directory.cleanup()

    def revision(self, worker, data, digest):
        cached = self.revisions.get(digest)
        if cached is not None and cached.policy == font_policy(worker, cached.fonts):
            self.revisions.move_to_end(digest)
            return cached
        model, items = docx_layout.model(data)
        fonts = model["fonts"]
        policy = font_policy(worker, fonts)
        directory = tempfile.TemporaryDirectory(dir=self.directory.name)
        try:
            manifest = Path(directory.name) / "locations.json"
            receipt = render_docx_layout(worker, dict(model, number=1), manifest)
            with manifest.open(encoding="utf-8") as stream:
                pages = json.load(stream)
            if not pages or len(pages) != receipt["count"] or policy != font_policy(worker, fonts):
                raise PreviewError("DOCX 조판 정보가 변경되었습니다.")
            by_id = {item["id"]: item for item in items}
            locations = [[by_id[placement["id"]] | placement for placement in page] for page in pages]
        except BaseException:
            directory.cleanup()
            raise
        if previous := self.revisions.pop(digest, None):
            previous.directory.cleanup()
        revision = Revision(directory, policy, fonts, (model["width"], model["height"]), locations)
        self.revisions[digest] = revision
        if len(self.revisions) > 3:
            _, evicted = self.revisions.popitem(last=False)
            evicted.directory.cleanup()
        return revision

    def page(self, worker, revision, number):
        plan = revision.path / f"{number}.json"
        # The new revision supplies its own geometry. Reuse paint only when
        # the page plan and its glyph positions are identical.
        key = revision.page_keys.get(number)
        if key is None:
            # The editor adds selection marks to locations after painting. The
            # native plan already contains the formatting used for the raster.
            geometry = [{name: value for name, value in item.items() if name != "text_marks"}
                        for item in revision.locations[number - 1]]
            key = (revision.policy, number, sha256(plan.read_bytes()).digest(),
                   sha256(json.dumps(geometry).encode()).digest())
            revision.page_keys[number] = key
        if cached := self.images.get(key):
            self.images.move_to_end(key)
            return cached
        image = Path(self.directory.name) / f"{uuid4().hex}.png"
        try:
            render_docx_layout(worker, revision.fonts, image, page_plan=plan)
            if revision.policy != font_policy(worker, revision.fonts):
                raise PreviewError("DOCX 조판 글꼴이 변경되었습니다.")
        except BaseException:
            image.unlink(missing_ok=True)
            raise
        self.images[key] = image
        if len(self.images) > self.page_limit:
            _, evicted = self.images.popitem(last=False)
            evicted.unlink(missing_ok=True)
        return image
