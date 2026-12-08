"""Boundary to the shared Hangul typesetting core."""

from typing import Protocol

from gitdoc.domain.layout import RenderedPage


class LayoutEngineError(Exception):
    """The engine could not open or lay out a document; the caller falls back."""


class LayoutSession(Protocol):
    """One immutable document held in engine memory."""

    def render(self, number: int) -> RenderedPage: ...

    def saved_pdf(self) -> bytes: ...

    def close(self) -> None: ...


class LayoutEngine(Protocol):
    def policy(self) -> str:
        """Fingerprint of the engine build and font set; part of every cache key."""
        ...

    def accepts(self, extension: str, content: bytes) -> bool: ...

    def open(self, extension: str, content: bytes, sha256: str) -> LayoutSession: ...


class ContentDigest(Protocol):
    def __call__(self, content: bytes) -> str: ...
