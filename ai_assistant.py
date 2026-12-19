from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image

try:
    from rapidocr_onnxruntime import RapidOCR  # type: ignore
except Exception:  # noqa: BLE001
    RapidOCR = None  # type: ignore


_OCR_ENGINE: Optional[Any] = None


def _get_ocr_engine() -> Optional[Any]:
    global _OCR_ENGINE
    if RapidOCR is None:
        return None
    if _OCR_ENGINE is None:
        try:
            _OCR_ENGINE = RapidOCR()
        except Exception:  # noqa: BLE001
            _OCR_ENGINE = None
    return _OCR_ENGINE


@dataclass
class AIClassificationResult:
    item_id: str
    task_name: str
    suggested_category: str
    suggested_role: str = ""  # "code" | "portrait" | ""
    extracted_digits: str = ""
    extracted_code_full: str = ""
    confidence: float = 0.0
    note: str = ""


def _extract_ocr_lines(image_path: str) -> tuple[str, float]:
    """Thread-safe OCR using PIL + numpy arrays (no QPixmap in worker threads)."""
    engine = _get_ocr_engine()
    if engine is None:
        return "", 0.0

    try:
        with Image.open(image_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            # Downscale oversized photos slightly for fast OCR while keeping printed code legible
            max_side = 1400
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                rgb = rgb.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
                w, h = rgb.size

            full_arr = np.array(rgb)
            # Crop center-upper/middle region where child holds the white code sheet
            crop_box = (int(w * 0.15), int(h * 0.15), int(w * 0.85), int(h * 0.85))
            crop_arr = np.array(rgb.crop(crop_box))
    except Exception:  # noqa: BLE001
        return "", 0.0

    texts: list[str] = []
    scores: list[float] = []

    for arr in (full_arr, crop_arr):
        try:
            result, _ = engine(arr)
        except Exception:  # noqa: BLE001
            continue
        if result:
            for entry in result:
                if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    txt = str(entry[1] or "").strip()
                    if len(entry) < 3 or entry[2] is None:
                        continue  # no score from the engine: don't invent one
                    conf = float(entry[2])
                    if txt and txt not in texts:
                        texts.append(txt)
                        scores.append(conf)

    combined = " | ".join(texts)
    avg_conf = sum(scores) / len(scores) if scores else 0.0
    return combined, round(avg_conf, 2)


# Below this OCR confidence, read digits are not suggested. Tune it with scripts/eval_ocr.py.
MIN_DIGIT_CONFIDENCE = 0.6


def _extract_code_and_digits(raw_text: str, filename: str) -> tuple[str, str]:
    """
    Extract Child ID like 'OMO1582' or 'ADG0412' and return (full_code, digits_only).
    Falls back to standalone digits in OCR text if area letters weren't read cleanly.
    """
    # Area codes are printed in capitals; mixed-case words ("No 1582") are not codes.
    # Look for 2-4 uppercase letters followed by optional space/hyphen and 2-6 digits (e.g. OMO 1582, OMO1582)
    prefixed = re.findall(r"\b([A-Z]{2,4})\s*[-_]?\s*(\d{2,6})\b", raw_text)
    for prefix, num in prefixed:
        p_up = prefix.upper()
        if p_up not in {"IMG", "DSC", "JPG", "PNG", "PDF"}:
            return f"{p_up}{num}", num

    # Otherwise look for standalone 2-6 digit numbers on the held paper
    # Bare digits are only digits: without area letters they are not a full Child ID.
    matches = re.findall(r"\b(\d{2,6})\b", raw_text) or re.findall(r"(\d{2,6})", raw_text)
    if matches:
        return "", matches[0]

    return "", ""


def classify_item_4_tasks(
    item_id: str,
    source_path: str,
    filename: str,
    use_ocr: bool = True,
) -> AIClassificationResult:
    """
    4-Task AI classifier & code reader:
      Task 1: Child Photos (code sheet vs full portrait + reading code in child's hand)
      Task 2: Application Forms
      Task 3: Account Books
      Task 4: Education Information
    """
    low_name = filename.lower()
    ocr_text = ""
    ocr_conf = 0.0

    if use_ocr and Path(source_path).exists():
        ocr_text, ocr_conf = _extract_ocr_lines(source_path)

    joined_lower = f"{low_name} {ocr_text.lower()}"
    # Read digits only count when the OCR engine is reasonably sure; otherwise a person types them.
    trusted_text = ocr_text if ocr_conf >= MIN_DIGIT_CONFIDENCE else ""

    # Task 4: Education Information
    if any(k in joined_lower for k in ("edu", "school", "grade", "report", "semester", "exam", "transcript", "class")):
        full_code, digits = _extract_code_and_digits(trusted_text, filename)
        return AIClassificationResult(
            item_id=item_id,
            task_name="Task 4: Education Information",
            suggested_category="Education Information",
            extracted_digits=digits,
            extracted_code_full=full_code,
            confidence=ocr_conf,
            note=ocr_text[:80] if ocr_text else "Matched education keywords",
        )

    # Task 3: Account Books
    if any(k in joined_lower for k in ("account", "passbook", "ledger", "balance", "deposit", "withdraw", "bank")):
        full_code, digits = _extract_code_and_digits(trusted_text, filename)
        return AIClassificationResult(
            item_id=item_id,
            task_name="Task 3: Account Books",
            suggested_category="Account Books",
            extracted_digits=digits,
            extracted_code_full=full_code,
            confidence=ocr_conf,
            note=ocr_text[:80] if ocr_text else "Matched account book keywords",
        )

    # Task 2: Application Forms
    if any(k in joined_lower for k in ("application", "form", "intake", "register", "registration", "consent", "bio")):
        full_code, digits = _extract_code_and_digits(trusted_text, filename)
        return AIClassificationResult(
            item_id=item_id,
            task_name="Task 2: Application Forms",
            suggested_category="Application Forms",
            extracted_digits=digits,
            extracted_code_full=full_code,
            confidence=ocr_conf,
            note=ocr_text[:80] if ocr_text else "Matched application form keywords",
        )

    # Task 1: Child Photos (CODE sheet held in hand vs full PORTRAIT)
    full_code, digits = _extract_code_and_digits(trusted_text, filename)
    if "portrait" in joined_lower:
        role = "portrait"
    elif "code" in joined_lower or re.search(r"\d{2,6}", ocr_text):
        role = "code"
    else:
        role = "portrait"

    return AIClassificationResult(
        item_id=item_id,
        task_name="Task 1: Child Photos",
        suggested_category="Child Photos",
        suggested_role=role,
        extracted_digits=digits,
        extracted_code_full=full_code,
        confidence=ocr_conf,
        note=(
            f"Code: {full_code} | OCR: {ocr_text[:60]}"
            if full_code
            else (f"OCR: {ocr_text[:60]}" if ocr_text else "Portrait / no code text detected")
        ),
    )
