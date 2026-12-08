"""Boundaries for document data and engine calls."""

from typing import Protocol, TypeVar

from gitdoc.application.ports.revisions import PageEdit

RenderTarget = TypeVar("RenderTarget")
WriterTarget = TypeVar("WriterTarget", contravariant=True)


class FormatEditor(Protocol):
    def __call__(self, extension: str, content: bytes, fields: dict, max_file: int, *,
                 worksheet_pilot: bool, metrics: dict | None,
                 source: bytes | None) -> tuple[bytes, PageEdit | None]: ...


class PreviewRenderer(Protocol[RenderTarget]):
    def __call__(self, extension: str, content: bytes, destination: RenderTarget, *,
                 hangul_editor: bool, writer: "WriterSession[RenderTarget] | None") -> None: ...


class WriterSession(Protocol[WriterTarget]):
    def convert(self, source: WriterTarget, destination: WriterTarget) -> bool: ...


class FormatConverter(Protocol):
    def __call__(self, extension: str, target: str, content: bytes) -> bytes: ...


class ExportWriter(Protocol):
    def __call__(self, content: bytes) -> None: ...
