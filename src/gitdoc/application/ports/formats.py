"""Boundaries for document data and engine calls."""

from pathlib import Path
from typing import Protocol


class FormatEditor(Protocol):
    def __call__(self, extension: str, content: bytes, fields: dict, max_file: int, *,
                 worksheet_pilot: bool, metrics: dict | None) -> bytes: ...


class PreviewRenderer(Protocol):
    def __call__(self, extension: str, content: bytes, destination: Path, *,
                 hangul_editor: bool, writer: "WriterSession | None") -> None: ...


class WriterSession(Protocol):
    def convert(self, source: Path, destination: Path) -> bool: ...


class FormatConverter(Protocol):
    def __call__(self, extension: str, target: str, content: bytes) -> bytes: ...


class ExportWriter(Protocol):
    def __call__(self, path: str | Path, content: bytes, *, overwrite: bool) -> None: ...
