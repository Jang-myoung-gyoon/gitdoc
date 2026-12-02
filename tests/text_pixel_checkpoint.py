"""Compare a rendered edit against regions located in its reference frame."""

import math
import os
from pathlib import Path
import tempfile

from PIL import ImageChops


def region(boxes, size):
    width, height = size
    return (math.floor(min(box[0] for box in boxes) * width),
            math.floor(min(box[1] for box in boxes) * height),
            math.ceil(max(box[2] for box in boxes) * width),
            math.ceil(max(box[3] for box in boxes) * height))


def pixel_checkpoint(format_name, before, after, protected, target, stage, *,
                     target_changed=True, protected_offset=(0, 0), geometry_error=None):
    if before.mode != "RGB" or after.mode != "RGB" or before.size != after.size:
        raise AssertionError("Pixel checkpoint requires matching RGB rasters")
    delta = ImageChops.difference(before, after)
    protected_roi = region(protected, before.size)
    target_roi = region(target, before.size)

    def changed_pixels(roi):
        left, top, right, bottom = roi
        if not (0 <= left < right <= before.width and 0 <= top < bottom <= before.height):
            raise AssertionError(f"ROI outside reference frame: {roi}")
        return sum(pixel != (0, 0, 0) for pixel in delta.crop(roi).get_flattened_data())

    target_count = changed_pixels(target_roi)
    if protected_offset != (0, 0):
        # The caller has measured one translation from the rendered line.
        # Compare the target on the original page grid and never resample.
        dx, dy = protected_offset
        l, t, r, b = protected_roi
        moved = (l + dx, t + dy, r + dx, b + dy)
        if 0 <= moved[0] < moved[2] <= before.width and 0 <= moved[1] < moved[3] <= before.height:
            protected_delta = ImageChops.difference(before.crop(protected_roi), after.crop(moved))
            delta.paste(protected_delta, (l, t))
        else:
            geometry_error = f"Moved protected ROI outside frame: {moved}"
    protected_count = changed_pixels(protected_roi)
    label = f"{format_name}-{stage}"
    report = (f"{label} protected={protected_roi} changed={protected_count} "
              f"target={target_roi} changed={target_count} expected_target_change={target_changed}")
    if protected_offset != (0, 0):
        report += f" protected_offset={protected_offset}"
    if geometry_error:
        report += f" geometry_error={geometry_error}"
    print(report)
    if geometry_error or protected_count != 0 or (target_count > 0) != target_changed:
        configured = os.environ.get("DOCVERS_QA_ARTIFACTS")
        artifacts = Path(configured) if configured else Path(tempfile.mkdtemp(prefix="gitdoc-pixel-failure-"))
        artifacts.mkdir(parents=True, exist_ok=True)
        for kind, image in (("before", before), ("after", after), ("diff", delta)):
            image.save(artifacts / f"{label}-{kind}.png")
        (artifacts / f"{label}.txt").write_text(report, encoding="utf-8")
        print(f"Pixel failure evidence: {artifacts}")
    return protected_count, target_count, report


def centered_line_offset(before, after, size):
    """Measure one translation for the preserved glyphs of centered Enter."""
    def offsets(old, new):
        return tuple(b - a for a, b in zip(old, new, strict=True))

    def styled_text(line):
        return [(letter, style) for letter, _, style, _ in line]

    if not before or styled_text(before) != styled_text(after):
        raise ValueError("Centered line glyphs or rendered styles changed")
    origin = before[0][3]
    moved_origin = after[0][3]
    if origin is None or moved_origin is None:
        raise ValueError("Centered line has no rendered origin")
    dx, dy = offsets(origin, moved_origin)
    for old, new in zip(before, after, strict=True):
        for a, b, expected in ((old[1], new[1], (dx, dy, dx, dy)),
                               (old[3], new[3], (dx, dy))):
            # embedded_text reports page coordinates on a 10,000-unit grid.
            if a is None or b is None or any(abs(value - shift) > 0.00010001
                                              for value, shift in zip(offsets(a, b), expected)):
                raise ValueError(f"Centered line changed relative glyph geometry: {old[0]!r}")
    return round(dx * size[0]), round(dy * size[1])
