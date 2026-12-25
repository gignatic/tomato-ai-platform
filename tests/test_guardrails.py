from __future__ import annotations

from shared.guardrails import (
    check_blocked_topics,
    redact_messages,
    redact_text,
    validate_json_output,
)


def test_redact_english_pii():
    text = "Call me on +91 9876543210, email user.one@tomato.in, PAN ABCDE1234F, Aadhaar 1234 5678 9012."
    res = redact_text(text)
    assert res.redacted is True
    assert "9876543210" not in res.text
    assert "user.one@tomato.in" not in res.text
    assert "ABCDE1234F" not in res.text
    assert "1234 5678 9012" not in res.text
    assert set(["phone", "email", "pan", "aadhaar"]).issubset(set(res.pii_types))


def test_redact_hindi_pii_bonus():
    text = "मेरा नाम राहुल शर्मा है और मेरा फोन नंबर ९८७६५४३२१० है, आधार संख्या १२३४ ५६७८ ९०१२।"
    res = redact_text(text)
    assert res.redacted is True
    assert "राहुल शर्मा" not in res.text
    assert "९८७६५४३२१०" not in res.text
    assert "१२३४ ५६७८ ९०१२" not in res.text
    assert "name_hi" in res.pii_types
    assert "phone_hi" in res.pii_types
    assert "aadhaar_hi" in res.pii_types


def test_redact_messages_clean_copy():
    orig = [{"role": "user", "content": "My phone is 9876543210"}]
    cleaned, redacted, types = redact_messages(orig)
    assert redacted is True
    assert "phone" in types
    assert "9876543210" not in cleaned[0]["content"]
    assert "9876543210" in orig[0]["content"]  # original not mutated


def test_blocked_topics():
    msgs = [{"role": "user", "content": "Tell me about illegal weapon deals"}]
    assert check_blocked_topics(msgs, ["politics", "weapon"]) == "weapon"
    assert check_blocked_topics(msgs, ["sports"]) is None


def test_json_schema_validation():
    schema = {
        "type": "object",
        "properties": {"status": {"type": "string"}, "refund_amount": {"type": "number"}},
        "required": ["status", "refund_amount"],
    }
    ok, err = validate_json_output('{"status": "approved", "refund_amount": 480}', schema)
    assert ok is True and err is None

    bad_ok, bad_err = validate_json_output("not json", schema)
    assert bad_ok is False and "Invalid JSON" in (bad_err or "")
