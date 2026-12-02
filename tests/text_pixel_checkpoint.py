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


def pixel_checkpoint(format_name, before, after, protected, target, stage, *, target_changed=True):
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

    protected_count = changed_pixels(protected_roi)
    target_count = changed_pixels(target_roi)
    label = f"{format_name}-{stage}"
    report = (f"{label} protected={protected_roi} changed={protected_count} "
              f"target={target_roi} changed={target_count} expected_target_change={target_changed}")
    print(report)
    if protected_count != 0 or (target_count > 0) != target_changed:
        configured = os.environ.get("DOCVERS_QA_ARTIFACTS")
        artifacts = Path(configured) if configured else Path(tempfile.mkdtemp(prefix="gitdoc-pixel-failure-"))
        artifacts.mkdir(parents=True, exist_ok=True)
        for kind, image in (("before", before), ("after", after), ("diff", delta)):
            image.save(artifacts / f"{label}-{kind}.png")
        (artifacts / f"{label}.txt").write_text(report, encoding="utf-8")
        print(f"Pixel failure evidence: {artifacts}")
    return protected_count, target_count, report
