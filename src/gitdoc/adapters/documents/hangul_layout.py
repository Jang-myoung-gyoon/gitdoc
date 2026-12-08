"""Saved-version page layout through the engines/hangul-native rhwp/Skia worker."""

import hashlib
import json
import struct
from io import BytesIO
from pathlib import Path

from PIL import Image

from font_policy import font_directories, policy_key
from gitdoc.adapters.documents.hangul_worker import NativeHangul, native_worker, supported_source
from gitdoc.application.ports.layout import LayoutEngineError
from gitdoc.domain.layout import RenderedPage

ENGINE_ERRORS = (ValueError, OSError, KeyError, TypeError, struct.error)


def stamp(path):
    info = Path(path).stat()
    return [str(path), info.st_size, info.st_mtime_ns]


class NativeLayoutSession:
    def __init__(self, worker, extension, content, sha256):
        self.native = NativeHangul(str(worker))
        try:
            self.native.load(extension, content, sha256)
        except ENGINE_ERRORS as error:
            self.close()
            raise LayoutEngineError(str(error)) from error

    def render(self, number):
        try:
            frame, _, pixels = self.native.render(number, False, passive=True)
            geometry = frame["geometry"]
            width, height = frame["width"], frame["height"]
            image = Image.frombytes("RGBA", (width, height), bytes(pixels))
            png = BytesIO()
            image.convert("RGB").save(png, format="PNG")
            bbox = geometry["tree"]["bbox"]
            return RenderedPage(
                number=geometry["page"] + 1, page_count=geometry["pageCount"],
                width_pt=bbox["w"] * .75, height_pt=bbox["h"] * .75,
                width_px=width, height_px=height, png=png.getvalue(),
            )
        except ENGINE_ERRORS as error:
            raise LayoutEngineError(str(error)) from error

    def close(self):
        try:
            self.native.close()
        except OSError:
            pass

    def saved_pdf(self):
        try:
            return self.native.saved_pdf()
        except ENGINE_ERRORS as error:
            raise LayoutEngineError(str(error)) from error


class NativeLayoutEngine:
    """One worker process per resident saved version; the use case bounds how many stay open."""

    def __init__(self, worker):
        self.worker = Path(worker)

    def policy(self):
        # Include font-file changes as well as ordered search roots and the worker build.
        try:
            worker = stamp(self.worker)
        except OSError:
            worker = [str(self.worker), None, None]
        inputs = [worker, list(map(str, font_directories())), policy_key()]
        return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()[:16]

    def accepts(self, extension, content):
        try:
            return supported_source(extension, content)
        except Exception:
            # Damaged containers stay on the converter path, which reports its own error.
            return False

    def open(self, extension, content, sha256):
        try:
            return NativeLayoutSession(self.worker, extension, content, sha256)
        except OSError as error:
            raise LayoutEngineError(str(error)) from error


def native_layout_engine():
    worker = native_worker()
    return None if worker is None else NativeLayoutEngine(worker)


def content_sha256(content):
    return hashlib.sha256(content).hexdigest()
