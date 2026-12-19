"""OCR suggestions report real confidence and never invent IDs (audit T2-6)."""

import ai_assistant


def test_bare_digits_are_not_a_child_id():
    assert ai_assistant._extract_code_and_digits("child no 1582", "") == ("", "1582")
    assert ai_assistant._extract_code_and_digits("OMO 1582", "") == ("OMO1582", "1582")


def test_no_ocr_means_zero_confidence_and_no_digits():
    r = ai_assistant.classify_item_4_tasks("i", "/missing.jpg", "ABY1582_code.jpg", use_ocr=False)
    assert r.confidence == 0.0 and r.extracted_digits == ""


def test_low_confidence_read_is_not_suggested(monkeypatch, tmp_path):
    img = tmp_path / "x.jpg"
    img.write_bytes(b"x")
    monkeypatch.setattr(ai_assistant, "_extract_ocr_lines", lambda _: ("ABY 1582", 0.3))
    low = ai_assistant.classify_item_4_tasks("i", str(img), "x.jpg")
    assert low.confidence == 0.3 and low.extracted_digits == "" and low.suggested_role == "code"
    monkeypatch.setattr(ai_assistant, "_extract_ocr_lines", lambda _: ("ABY 1582", 0.9))
    assert ai_assistant.classify_item_4_tasks("i", str(img), "x.jpg").extracted_digits == "1582"
