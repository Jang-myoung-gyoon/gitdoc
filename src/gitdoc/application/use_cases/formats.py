"""Select a document format route without depending on its engine."""

from collections.abc import Callable, Mapping

from gitdoc.application.ports.formats import (
    ExportWriter, FormatConverter, FormatEditor, PreviewRenderer, RenderTarget, WriterSession,
)
from gitdoc.application.ports.revisions import PageEdit
from gitdoc.domain.formats import FORMAT_FAMILY, export_formats


def edit(editors: Mapping[str, FormatEditor], extension: str, content: bytes, fields: dict, max_file: int, *,
         worksheet_pilot: bool, metrics: dict | None, source: bytes | None = None) -> tuple[bytes, PageEdit | None]:
    try:
        editor = editors[FORMAT_FAMILY[extension]]
    except KeyError:
        raise ValueError("이 형식의 내장 편집을 지원하지 않습니다.") from None
    return editor(extension, content, fields, max_file, worksheet_pilot=worksheet_pilot, metrics=metrics,
                  source=source)


def render_preview(renderers: Mapping[str, PreviewRenderer[RenderTarget]], extension: str, content: bytes,
                   destination: RenderTarget, *, hangul_editor: bool,
                   writer: WriterSession[RenderTarget] | None) -> None:
    renderers[FORMAT_FAMILY[extension]](extension, content, destination, hangul_editor=hangul_editor, writer=writer)


def export(source: str, target: str, destination_suffix: str, load_content: Callable[[], bytes],
           render_pdf: Callable[[], bytes], extract_text: Callable[[bytes], bytes],
           convert: FormatConverter, write: ExportWriter) -> str:
    if target not in export_formats(source) or destination_suffix != f".{target}":
        raise ValueError("저장 형식과 파일 확장자를 확인하세요.")
    if target == source:
        data = load_content()
    elif target == "pdf":
        data = render_pdf()
    elif target == "txt" and source == "pdf":
        data = extract_text(load_content())
    else:
        data = convert(source, target, load_content())
    write(data)
    return target
