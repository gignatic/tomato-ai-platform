from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any

try:
    from jsonschema import ValidationError, validate as jsonschema_validate
except ImportError:
    ValidationError = Exception  # type: ignore
    jsonschema_validate = None  # type: ignore

# Devanagari digit translation table (०-९ -> 0-9) for Hindi PII detection (Bonus!)
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
AADHAAR_RE = re.compile(r"(?<!\d)(?:\d{4}[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)")
PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s\-]?|91[\s\-]?|0)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")

# Hindi PII contextual patterns (e.g., "मेरा नाम राहुल शर्मा है", "फ़ोन नंबर ...", "आधार संख्या ...")
HINDI_PHONE_CUE_RE = re.compile(
    r"(?:फोन|फ़ोन|मोबाइल|नंबर|नम्बर|संपर्क)\s*(?:नंबर|नम्बर|संख्या)?\s*[:\-]?\s*([०-९0-9\+\-\s]{10,16})"
)
HINDI_AADHAAR_CUE_RE = re.compile(
    r"(?:आधार|आधार कार्ड)\s*(?:नंबर|नम्बर|संख्या)?\s*[:\-]?\s*([०-९0-9\-\s]{12,16})"
)
HINDI_NAME_CUE_RE = re.compile(
    r"(मेरा\s+नाम\s+)([^\s,।.!?]+(?:\s+[^\s,।.!?]+)?)\s+(है|हैं)"
)


@dataclass
class RedactionResult:
    text: str
    redacted: bool = False
    pii_types: list[str] = field(default_factory=list)


def _normalize_digits_for_match(text: str) -> str:
    return text.translate(DEVANAGARI_DIGITS)


def redact_text(text: str) -> RedactionResult:
    """Redact English and Hindi PII (phone, email, Aadhaar, PAN, Hindi name cues)."""
    if not text:
        return RedactionResult(text=text)

    found: set[str] = set()
    out = text

    # 1. Hindi contextual phone & Aadhaar (supports Devanagari digits ०-९)
    def _replace_hindi_aadhaar(m: re.Match[str]) -> str:
        raw = m.group(1)
        digits = re.sub(r"\D", "", _normalize_digits_for_match(raw))
        if len(digits) == 12:
            found.add("aadhaar_hi")
            return m.group(0).replace(raw, "[REDACTED_AADHAAR]")
        return m.group(0)

    out = HINDI_AADHAAR_CUE_RE.sub(_replace_hindi_aadhaar, out)

    def _replace_hindi_phone(m: re.Match[str]) -> str:
        raw = m.group(1)
        digits = re.sub(r"\D", "", _normalize_digits_for_match(raw))
        if 10 <= len(digits) <= 12:
            found.add("phone_hi")
            return m.group(0).replace(raw, "[REDACTED_PHONE]")
        return m.group(0)

    out = HINDI_PHONE_CUE_RE.sub(_replace_hindi_phone, out)

    # 2. Direct Devanagari 12-digit Aadhaar or 10-digit phone standalone
    if any("\u0966" <= ch <= "\u096f" for ch in out):
        deva_aadhaar = re.compile(r"(?<![०-९0-9])[०-९]{4}[\s\-]?[०-९]{4}[\s\-]?[०-९]{4}(?![०-९0-9])")
        if deva_aadhaar.search(out):
            out = deva_aadhaar.sub("[REDACTED_AADHAAR]", out)
            found.add("aadhaar_hi")
        deva_phone = re.compile(r"(?<![०-९0-9])[६-९][०-९]{4}[\s\-]?[०-९]{5}(?![०-९0-9])")
        if deva_phone.search(out):
            out = deva_phone.sub("[REDACTED_PHONE]", out)
            found.add("phone_hi")

    # 3. Hindi name cue
    if HINDI_NAME_CUE_RE.search(out):
        out = HINDI_NAME_CUE_RE.sub(r"\1[REDACTED_NAME] \3", out)
        found.add("name_hi")

    # 4. Email
    if EMAIL_RE.search(out):
        out = EMAIL_RE.sub("[REDACTED_EMAIL]", out)
        found.add("email")

    # 5. PAN (must run before generic numeric regexes)
    if PAN_RE.search(out):
        out = PAN_RE.sub("[REDACTED_PAN]", out)
        found.add("pan")

    # 6. Aadhaar (12 digits, optional spaces/hyphens)
    if AADHAAR_RE.search(out):
        out = AADHAAR_RE.sub("[REDACTED_AADHAAR]", out)
        found.add("aadhaar")

    # 7. Indian phone numbers (10 digits starting with 6-9, optional +91/0)
    if PHONE_RE.search(out):
        out = PHONE_RE.sub("[REDACTED_PHONE]", out)
        found.add("phone")

    return RedactionResult(text=out, redacted=bool(found), pii_types=sorted(found))


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, list[str]]:
    """Return a deep-copied list of messages with PII redacted from all string contents."""
    cleaned = copy.deepcopy(messages)
    any_redacted = False
    all_types: set[str] = set()

    for msg in cleaned:
        content = msg.get("content")
        if isinstance(content, str):
            res = redact_text(content)
            msg["content"] = res.text
            if res.redacted:
                any_redacted = True
                all_types.update(res.pii_types)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    res = redact_text(part["text"])
                    part["text"] = res.text
                    if res.redacted:
                        any_redacted = True
                        all_types.update(res.pii_types)

    return cleaned, any_redacted, sorted(all_types)


def check_blocked_topics(messages: list[dict[str, Any]], blocked_topics: list[str]) -> str | None:
    """Return the matched blocked topic string if any message violates policy, else None."""
    if not blocked_topics:
        return None
    combined_parts: list[str] = []
    for msg in messages:
        if msg.get("role") == "system":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            combined_parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    combined_parts.append(part["text"])
    haystack = " ".join(combined_parts).lower()
    for topic in blocked_topics:
        t = topic.strip().lower()
        if not t:
            continue
        if t in haystack:
            return topic
    return None


def extract_json_schema(response_format: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract JSON schema from OpenAI-style response_format."""
    if not response_format or not isinstance(response_format, dict):
        return None
    fmt_type = response_format.get("type")
    if fmt_type == "json_schema":
        js = response_format.get("json_schema") or {}
        schema = js.get("schema")
        if isinstance(schema, dict):
            return schema
    return None


def validate_json_output(content: str, schema: dict[str, Any]) -> tuple[bool, str | None]:
    """Validate text content as JSON matching the given JSON schema."""
    text = (content or "").strip()
    # Strip markdown fences if model wrapped JSON
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return False, f"Invalid JSON: {exc.msg}"

    if jsonschema_validate is not None:
        try:
            jsonschema_validate(instance=parsed, schema=schema)
        except ValidationError as exc:
            return False, f"Schema validation failed: {getattr(exc, 'message', str(exc))}"
    return True, None


def build_schema_repair_messages(
    original_messages: list[dict[str, Any]],
    bad_output: str,
    error_reason: str,
    schema: dict[str, Any],
) -> list[dict[str, Any]]:
    """Create a single repair retry prompt asking the model to return strictly valid JSON."""
    repaired = copy.deepcopy(original_messages)
    repaired.append({"role": "assistant", "content": bad_output})
    repaired.append(
        {
            "role": "user",
            "content": (
                f"Your previous response did not match the required JSON schema ({error_reason}). "
                f"Respond ONLY with valid JSON conforming strictly to this schema:\n"
                f"{json.dumps(schema)}"
            ),
        }
    )
    return repaired
