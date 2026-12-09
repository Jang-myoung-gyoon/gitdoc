"""Lay out saved Hangul versions once through the shared typesetting core.

Saved versions are cached by content SHA-256, format and engine policy. Engine sessions stay in
memory so later pages of the same version reuse the loaded document. The original bytes are only
read: a digest mismatch, an unsupported file or an engine failure returns a fallback reason and the
caller keeps its converter path.
"""

from collections import OrderedDict
from collections.abc import Callable

from gitdoc.application.ports.layout import ContentDigest, LayoutEngine, LayoutEngineError, LayoutSession
from gitdoc.domain.layout import (
    NATIVE_ENGINE, LayoutFallback, LayoutOutcome, RenderedPage, SavedLayoutKey, fallback, geometry_matches,
    page_in_range, uses_hangul_layout,
)


class SavedPageLayouts:
    def __init__(self, engine: LayoutEngine | None, digest: ContentDigest, *,
                 max_sessions: int = 2, max_pages: int = 64):
        self.engine = engine
        self.digest = digest
        self.max_sessions = max_sessions
        self.max_pages = max_pages
        self.sessions: OrderedDict[SavedLayoutKey, LayoutSession] = OrderedDict()
        self.pages: OrderedDict[tuple[SavedLayoutKey, int], RenderedPage] = OrderedDict()
        self.page_counts: OrderedDict[SavedLayoutKey, int] = OrderedDict()
        self.stats = {"open": 0, "render": 0, "cache_hit": 0, "close": 0}
        self.fallbacks: dict[str, int] = {}

    def _fallback(self, reason: LayoutFallback, detail: str = "") -> LayoutOutcome:
        self.fallbacks[reason.value] = self.fallbacks.get(reason.value, 0) + 1
        return fallback(reason, detail)

    def _drop(self, key: SavedLayoutKey) -> None:
        session = self.sessions.pop(key, None)
        if session is not None:
            self.stats["close"] += 1
            session.close()

    def _session(self, key: SavedLayoutKey, load_content: Callable[[], bytes]) -> LayoutSession | LayoutOutcome:
        session = self.sessions.get(key)
        if session is not None:
            self.sessions.move_to_end(key)
            return session
        content = load_content()
        if self.digest(content) != key.sha256:
            return self._fallback(LayoutFallback.DIGEST_MISMATCH)
        if not self.engine.accepts(key.extension, content):
            return self._fallback(LayoutFallback.OUTSIDE_LIMITS)
        try:
            session = self.engine.open(key.extension, content, key.sha256)
        except LayoutEngineError as error:
            return self._fallback(LayoutFallback.ENGINE_FAILED, str(error))
        self.stats["open"] += 1
        self.sessions[key] = session
        while len(self.sessions) > self.max_sessions:
            self._drop(next(iter(self.sessions)))
        return session

    def render_page(self, extension: str, sha256: str, load_content: Callable[[], bytes],
                    number: int) -> LayoutOutcome:
        """Return the page from the shared layout, or the reason the converter path must be used."""
        return self._render(extension, sha256, load_content, number, None)

    def export_pdf(self, extension: str, sha256: str, load_content: Callable[[], bytes],
                   *, policy: str | None = None) -> LayoutOutcome:
        if not uses_hangul_layout(extension):
            return fallback(LayoutFallback.NOT_HANGUL)
        if self.engine is None:
            return self._fallback(LayoutFallback.ENGINE_UNAVAILABLE)
        key = SavedLayoutKey(sha256, extension, self.engine.policy() if policy is None else policy)
        session = self._session(key, load_content)
        if isinstance(session, LayoutOutcome):
            return session
        try:
            return LayoutOutcome(NATIVE_ENGINE, pdf=session.saved_pdf())
        except LayoutEngineError as error:
            self._drop(key)
            return self._fallback(LayoutFallback.ENGINE_FAILED, str(error))

    def render_matching_page(self, extension: str, sha256: str, load_content: Callable[[], bytes],
                             number: int, dimensions: tuple | list) -> LayoutOutcome:
        """Use the shared layout only where it agrees with the page list the caller already published."""
        return self._render(extension, sha256, load_content, number, dimensions)

    def _out_of_range(self, count: int, dimensions: tuple | list | None) -> LayoutOutcome:
        if dimensions is None:
            raise ValueError(f"페이지 위치는 1~{count} 범위에서 선택하세요.")
        return self._fallback(LayoutFallback.GEOMETRY_MISMATCH,
                              f"engine {count} pages, export {len(dimensions)} pages")

    def _render(self, extension: str, sha256: str, load_content: Callable[[], bytes], number: int,
                dimensions: tuple | list | None) -> LayoutOutcome:
        if not uses_hangul_layout(extension):
            return fallback(LayoutFallback.NOT_HANGUL)
        if self.engine is None:
            return self._fallback(LayoutFallback.ENGINE_UNAVAILABLE)
        key = SavedLayoutKey(sha256, extension, self.engine.policy())
        count = self.page_counts.get(key)
        if count is not None:
            self.page_counts.move_to_end(key)
        if count is not None and not page_in_range(number, count):
            return self._out_of_range(count, dimensions)
        cached = self.pages.get((key, number))
        if cached is not None:
            self.pages.move_to_end((key, number))
            self.stats["cache_hit"] += 1
            return self._checked(cached, dimensions)
        session = self._session(key, load_content)
        if isinstance(session, LayoutOutcome):
            return session
        try:
            page = session.render(number)
        except LayoutEngineError as error:
            self._drop(key)
            return self._fallback(LayoutFallback.ENGINE_FAILED, str(error))
        self.stats["render"] += 1
        self.page_counts[key] = page.page_count
        while len(self.page_counts) > self.max_pages:
            self.page_counts.popitem(last=False)
        if not page_in_range(number, page.page_count) or page.number != number:
            return self._out_of_range(page.page_count, dimensions)
        self.pages[(key, number)] = page
        while len(self.pages) > self.max_pages:
            self.pages.popitem(last=False)
        return self._checked(page, dimensions)

    def _checked(self, page: RenderedPage, dimensions: tuple | list | None) -> LayoutOutcome:
        if dimensions is not None and not geometry_matches(page, dimensions):
            return self._fallback(
                LayoutFallback.GEOMETRY_MISMATCH,
                f"engine {page.page_count} pages {page.width_pt:.1f}x{page.height_pt:.1f}pt, "
                f"export {len(dimensions)} pages")
        return LayoutOutcome(NATIVE_ENGINE, page=page)

    def close(self) -> None:
        for key in list(self.sessions):
            self._drop(key)
