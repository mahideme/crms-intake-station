"""Measure the Child ID reader on photos whose right answer is known (audit T2-6).

Input: a CSV with columns path,expected_child_id (for example ABY1582), one row per
CODE photo. Output: for each confidence threshold, how many photos get digits
suggested (coverage) and how many of those digits are right (precision). Pick
the threshold that keeps precision near 100% and set MIN_DIGIT_CONFIDENCE.

  python scripts/eval_ocr.py labelled.csv
"""

import csv
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from anywhere: ai_assistant is in the repo root

import ai_assistant  # noqa: E402


def main(csv_path: str) -> None:
    rows = list(csv.DictReader(open(csv_path, newline="", encoding="utf-8")))
    reads = []
    for row in rows:
        text, conf = ai_assistant._extract_ocr_lines(row["path"])
        _, digits = ai_assistant._extract_code_and_digits(text, "")
        expected = re.sub(r"\D", "", row["expected_child_id"]).lstrip("0")
        reads.append((conf, digits.lstrip("0") == expected and bool(digits)))
    print(f"{len(rows)} labelled photos")
    for t in (0.0, 0.5, 0.6, 0.7, 0.8, 0.9):
        kept = [ok for conf, ok in reads if conf >= t]
        prec = sum(kept) / len(kept) if kept else 0.0
        print(f"threshold {t:.1f}: coverage {len(kept)}/{len(rows)}, precision {prec:.0%}")


if __name__ == "__main__":
    main(sys.argv[1])
