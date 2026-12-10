"""Page layout identity and fallback rules for the shared Hangul typesetting core.

A saved version is immutable, so its layout is identified by the content SHA-256, the format and
the engine policy (worker build and font set). Live editing state never enters this key.
"""

from dataclasses import dataclass
from enum import Enum

HANGUL_LAYOUT_EXTENSIONS = frozenset({"hwp", "hwpx"})
NATIVE_ENGINE = "hangul-native"
CONVERTER_ENGINE = "rhwp-pdf"
# Page sizes from the engine and from the exported PDF may differ by rounding only.
PAGE_SIZE_TOLERANCE_PT = 1.0


class LayoutFallback(str, Enum):
    """Why a request used the converter path instead of the shared layout core."""

    NOT_HANGUL = "not_hangul"
    ENGINE_UNAVAILABLE = "engine_unavailable"
    OUTSIDE_LIMITS = "outside_engine_limits"
    DIGEST_MISMATCH = "content_digest_mismatch"
    ENGINE_FAILED = "engine_failed"
    GEOMETRY_MISMATCH = "page_geometry_mismatch"
    COMPARISON = "aligned_comparison"
    RENDERER_REQUESTED = "renderer_requested"


@dataclass(frozen=True)
class SavedLayoutKey:
    sha256: str
    extension: str
    policy: str


@dataclass(frozen=True)
class RenderedPage:
    """One page raster and its size, produced from a single layout pass."""

    number: int
    page_count: int
    width_pt: float
    height_pt: float
    width_px: int
    height_px: int
    png: bytes


@dataclass(frozen=True)
class LayoutOutcome:
    engine: str
    page: RenderedPage | None = None
    fallback: LayoutFallback | None = None
    detail: str = ""
    pdf: bytes | None = None

    def describe(self) -> dict:
        info = {"engine": self.engine}
        if self.page is not None:
            info["page_count"] = self.page.page_count
        if self.fallback is not None:
            info["fallback_reason"] = self.fallback.value
        if self.detail:
            info["fallback_detail"] = self.detail
        return info


def uses_hangul_layout(extension: str) -> bool:
    return extension in HANGUL_LAYOUT_EXTENSIONS


def fallback(reason: LayoutFallback, detail: str = "") -> LayoutOutcome:
    return LayoutOutcome(CONVERTER_ENGINE, fallback=reason, detail=detail[:200])


def page_in_range(number: int, count: int) -> bool:
    return 1 <= number <= count


def geometry_matches(page: RenderedPage, dimensions: tuple | list) -> bool:
    """The engine page agrees with the exported page list: same count and page size."""
    if page.page_count != len(dimensions) or not page_in_range(page.number, len(dimensions)):
        return False
    width, height = dimensions[page.number - 1]
    return (abs(page.width_pt - width) <= PAGE_SIZE_TOLERANCE_PT
            and abs(page.height_pt - height) <= PAGE_SIZE_TOLERANCE_PT)
