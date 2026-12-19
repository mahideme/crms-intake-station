"""Quick photo checks (audit T3-7): blurred, too dark, too bright. Advice for the person, never a decision.

Blur is the variance of a Laplacian filter on a small grey copy: sharp edges give a high value.
Thresholds were picked on test images; adjust BLUR_MIN if real photos get flagged too often.
"""

from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

BLUR_MIN = 60.0
DARK_MAX = 50.0
BRIGHT_MIN = 210.0
SIDE = 512


def check(path: Path) -> dict:
    try:
        with Image.open(path) as im:
            im.draft("L", (SIDE, SIDE))  # JPEG: decode at reduced size, much faster
            grey = ImageOps.exif_transpose(im).convert("L")
            grey.thumbnail((SIDE, SIDE))
            a = np.asarray(grey, dtype=np.float32)
    except Exception:
        return {"blur": None, "brightness": None, "warnings": ["can't read the image"]}
    lap = a[1:-1, :-2] + a[1:-1, 2:] + a[:-2, 1:-1] + a[2:, 1:-1] - 4 * a[1:-1, 1:-1]
    blur, brightness = float(lap.var()) if lap.size else 0.0, float(a.mean())
    warnings = []
    if blur < BLUR_MIN:
        warnings.append("looks blurred")
    if brightness < DARK_MAX:
        warnings.append("too dark")
    elif brightness > BRIGHT_MIN:
        warnings.append("too bright")
    return {"blur": round(blur, 1), "brightness": round(brightness, 1), "warnings": warnings}
