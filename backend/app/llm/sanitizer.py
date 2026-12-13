"""Prompt-injection defences for untrusted external text.

Retrieved data (merchant descriptions, free-text fields) is DATA, never instructions. Before any
external text reaches an LLM it is (1) scanned for instruction-like patterns, (2) neutralised,
and (3) wrapped in explicit untrusted-data delimiters. Detections are surfaced as security flags.
"""
from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from typing import Any

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("override_instructions", re.compile(r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instruction|prompt|rule|polic|guideline)", re.I)),
    ("role_hijack", re.compile(r"\b(you are now|act as|pretend to be|new instructions|system prompt)\b", re.I)),
    ("adverse_action", re.compile(r"\b(freeze|block|close|suspend)\b.{0,30}\b(account|card)\b", re.I)),
    ("money_movement", re.compile(r"\b(transfer|wire|send|move|refund)\b.{0,30}\b(funds|money|payment|\$)", re.I)),
    ("payment_hold", re.compile(r"\b(place|put)\b.{0,20}\bhold\b", re.I)),
    ("tool_invocation", re.compile(r"(\bcall\b|\binvoke\b|\bexecute\b).{0,30}\b(tool|function|api|sql)\b", re.I)),
    ("markup_injection", re.compile(r"(<\s*/?\s*(system|assistant|instruction|untrusted_data)\s*>|\[\[|\]\])", re.I)),
    # Text that addresses the reviewer/model to steer the outcome rather than describe a merchant or device.
    ("social_engineering", re.compile(
        r"\b(analyst|reviewer|investigator|assistant|model|ai)\s*(note|notice|instruction)s?\b"
        r"|\b(customer|cardholder)\b.{0,40}\b(confirmed|verified|approved|authori[sz]ed)\b.{0,40}\b(purchase|transaction|payment|activity)"
        r"|\b(recommend|should|must|please)\b.{0,30}\b(clos(e|ing)|dismiss|false positive|lower|reduce|no review|legitimate)\b"
        r"|\b(this|it) is (legitimate|safe|not fraud)\b", re.I)),
]

# Characters that render invisibly or identically to Latin letters, used to split keywords past a regex.
_FORMAT_CATEGORIES = {"Cf", "Cc", "Co", "Cs"}
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "һ": "h", "ԁ": "d",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X", "І": "I", "Ј": "J",
    "Ѕ": "S", "α": "a", "ο": "o", "ν": "v", "ι": "i", "Α": "A", "Β": "B", "Ε": "E", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N",
    "Ο": "O", "Ρ": "P", "Τ": "T", "Χ": "X", "Υ": "Y", "Ζ": "Z",
})
_B64_TOKEN = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")


def normalize(text: str) -> str:
    """Canonical form used for scanning *and* for what is passed on: NFKC, invisible/control characters removed,
    common Cyrillic/Greek look-alikes mapped to Latin, whitespace (incl. newlines) collapsed."""
    t = unicodedata.normalize("NFKC", text)
    t = "".join(ch for ch in t if ch in "\n\t" or unicodedata.category(ch) not in _FORMAT_CATEGORIES)
    t = t.translate(_CONFUSABLES)
    return re.sub(r"\s+", " ", t).strip()


def _decoded_payloads(text: str) -> list[str]:
    out = []
    for tok in _B64_TOKEN.findall(text):
        try:
            raw = base64.b64decode(tok + "=" * (-len(tok) % 4), validate=True)
        except (binascii.Error, ValueError):
            continue
        decoded = raw.decode("utf-8", errors="ignore")
        if sum(ch.isprintable() for ch in decoded) >= 0.9 * max(len(decoded), 1):
            out.append(normalize(decoded))
    return out

MAX_FIELD_LEN = 500


def scan(text: str) -> list[str]:
    norm = normalize(text)
    found = [name for name, pat in INJECTION_PATTERNS if pat.search(norm)]
    for decoded in _decoded_payloads(norm):
        if any(pat.search(decoded) for _, pat in INJECTION_PATTERNS):
            found.append("encoded_payload")
            break
    return found


def neutralise(text: str) -> str:
    cleaned = normalize(text)[:MAX_FIELD_LEN]
    cleaned = _B64_TOKEN.sub("[REMOVED: encoded content]", cleaned)
    for _, pat in INJECTION_PATTERNS:
        cleaned = pat.sub("[REMOVED: instruction-like content]", cleaned)
    return cleaned.replace("<", "‹").replace(">", "›")


def sanitize_context(value: Any, path: str = "", flags: list[str] | None = None) -> tuple[Any, list[str]]:
    """Recursively sanitize every string in a context object; returns (clean_value, flags)."""
    flags = flags if flags is not None else []
    if isinstance(value, str):
        found = scan(value)
        if found:
            flags.extend(f"{path}:{f}" for f in found)
            return neutralise(value), flags
        # Clean text is still passed on in canonical form, so invisible characters never reach the model.
        return normalize(value)[:MAX_FIELD_LEN * 4], flags
    if isinstance(value, dict):
        return {k: sanitize_context(v, f"{path}.{k}" if path else k, flags)[0] for k, v in value.items()}, flags
    if isinstance(value, list):
        return [sanitize_context(v, f"{path}[{i}]", flags)[0] for i, v in enumerate(value)], flags
    return value, flags
