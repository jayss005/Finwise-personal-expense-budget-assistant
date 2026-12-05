from __future__ import annotations

import math
import re

_SCALE_FACTORS: dict[str, int] = {
    "crore": 10_000_000,
    "crores": 10_000_000,
    "cr": 10_000_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "lac": 100_000,
    "lacs": 100_000,
    "million": 1_000_000,
    "millions": 1_000_000,
    "mn": 1_000_000,
    "billion": 1_000_000_000,
    "billions": 1_000_000_000,
    "bn": 1_000_000_000,
    "thousand": 1_000,
    "thousands": 1_000,
    "k": 1_000,
    "hundred": 100,
    "hundreds": 100,
}

_VALID_NUMBER_PATTERNS = (
    re.compile(r"^\d+(?:\.\d+)?$"),
    re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$"),
    re.compile(r"^\d{1,2}(?:,\d{2})*,\d{3}(?:\.\d+)?$"),
)

_CURRENCY_PREFIX = r"(?:₹|rs\.?|inr)"
_UNIT_PATTERN = (
    r"(?:crores?|cr|lakhs?|lacs?|millions?|mn|billions?|bn|thousands?|hundreds?|k)"
)
_MONEY_TERM_RE = re.compile(
    rf"(?<![a-zA-Z0-9.])(?:{_CURRENCY_PREFIX}\s*)?(?P<num>\d[\d,]*(?:\.\d+)?)"
    rf"(?:\s*(?P<unit>{_UNIT_PATTERN}))?(?![a-zA-Z0-9%])",
    re.IGNORECASE,
)

_DATE_RE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_SUSPICIOUS_NUMBER_RE = re.compile(
    r"(?<![a-zA-Z0-9])[\d.,]+(?:/-)?(?![a-zA-Z0-9])"
)
_NEGATIVE_RE = re.compile(
    rf"(?:^\s*-\s*(?:{_CURRENCY_PREFIX}\s*)?\d"
    rf"|(?<![a-zA-Z0-9])-(?:{_CURRENCY_PREFIX}\s*)?\d"
    rf"|{_CURRENCY_PREFIX}\s*-\s*\d"
    rf"|\b(?:minus|negative)\s+(?:{_CURRENCY_PREFIX}\s*)?\d)",
    re.IGNORECASE,
)
_RANGE_BETWEEN_RE = re.compile(r"\bbetween\b.+\band\b", re.IGNORECASE)

_EXPLICIT_WRITE_KEYWORDS_RE = re.compile(
    r"\b(?:spent|spend|spending|paid|pay|paying|bought|buy|buying|purchased|purchase|"
    r"earned|earn|received|receive|income|expense|expenses|saving|savings|saved|save|"
    r"refund|refunded|transfer|transferred|salary|record|add|log|logged|emi|"
    r"deposited|credited|debited|cost\s+me)\b",
    re.IGNORECASE,
)

_QUESTION_OR_PLAN_KEYWORDS_RE = re.compile(
    r"\b(?:afford|affordable|affordability|what\s+if|what\s+happens|budget|budgets|"
    r"goal|goals|analyze|analysis|recurring|can\s+i|could\s+i|should\s+i|"
    r"how\s+much|how\s+many|display|show|tell\s+me)\b",
    re.IGNORECASE,
)

_BARE_AMOUNT_WRAPPER_RE = re.compile(
    r"^(?:about|around|approx(?:imately)?|roughly|maybe|just|only|for|"
    r"rs\.?|inr|rupees?|₹|\s|[.,!:/-])+$",
    re.IGNORECASE,
)

_PRICE_CLARIFICATION_RE = re.compile(
    r"^(?:"
    r"(?:the\s+)?(?:price|cost|amount|value|rate|mrp)"
    r"(?:\s+of\s+(?:the\s+|a\s+|an\s+|this\s+|that\s+|my\s+)?[a-z0-9][a-z0-9\s-]{0,40})?"
    r"\s*(?:is|was|would\s+be|will\s+be|:|=)?"
    r"|(?:it's|that's|its|thats)\s*"
    r"|(?:it|that|this|(?:(?:the|a|an|my|this|that)\s+)?[a-z0-9][a-z0-9\s-]{0,40}?)\s+"
    r"(?:costs|is\s+priced\s+at|is\s+worth|is\s+around|is\s+about|is)"
    r")\s*(?:around|about|approx(?:imately)?|roughly|just|only)?\s*"
    r"__AMOUNT__\s*(?:rupees?|rs\.?|inr|only|/-|[.!])*\s*$",
    re.IGNORECASE,
)

_AFFORDABILITY_ITEM_RE = re.compile(
    r"\bafford(?:\s+(?:to\s+buy|buying|getting|purchasing))?\s+(.+?)(?:[.?!,;]|$)",
    re.IGNORECASE,
)

_ITEM_TRAILING_STOP_RE = re.compile(
    r"\b(?:right\s+now|this\s+month|next\s+month|today|currently|with|without|"
    r"and\s+(?:display|show|tell|include|check|give)|display|show|tell|include|"
    r"if\s+i|when|for\s+₹?\d|worth\s+₹?\d|costing|priced)\b.*$",
    re.IGNORECASE,
)

_CONTEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("budget", re.compile(r"\bbudgets?\b|\bbudgeting\b", re.IGNORECASE)),
    ("savings", re.compile(r"\bsavings?\b|\bsaved\b", re.IGNORECASE)),
    ("income", re.compile(r"\bincome\b|\bearnings?\b|\bsalary\b", re.IGNORECASE)),
    ("goals", re.compile(r"\bgoals?\b|\btargets?\b", re.IGNORECASE)),
)


def _is_valid_number_format(token: str) -> bool:
    return any(pattern.match(token) for pattern in _VALID_NUMBER_PATTERNS)


def _clean_suspicious_token(raw: str, end_pos: int, full_text: str) -> str:
    token = raw
    if token.endswith("/-"):
        token = token[:-2]
    if token.endswith(".") and (
        end_pos == len(full_text) or full_text[end_pos].isspace()
    ):
        token = token[:-1]
    if token.endswith(",") and (
        end_pos == len(full_text) or full_text[end_pos].isspace()
    ):
        token = token[:-1]
    return token


def _find_money_expressions(text: str) -> tuple[list[tuple[int, int, float]], bool]:
    """Return parsed money spans ``(start, end, amount)`` and validity flag."""
    cleaned = text.strip()
    if not cleaned:
        return [], False

    if re.search(r"\b(?:nan|inf|infinity)\b", cleaned, re.IGNORECASE):
        return [], False

    if re.search(r"\d[eE][+-]?\d", cleaned):
        return [], False

    if _NEGATIVE_RE.search(cleaned):
        return [], False

    if _RANGE_BETWEEN_RE.search(cleaned):
        return [], False

    sanitized = _DATE_RE.sub(lambda m: " " * len(m.group(0)), cleaned)

    for match in _SUSPICIOUS_NUMBER_RE.finditer(sanitized):
        token = _clean_suspicious_token(match.group(0), match.end(), sanitized)
        if not token or not _is_valid_number_format(token):
            return [], False

    raw_terms: list[tuple[int, int, str, float, int]] = []
    for match in _MONEY_TERM_RE.finditer(sanitized):
        num_str = match.group("num")
        unit = (match.group("unit") or "").lower()
        if not _is_valid_number_format(num_str):
            return [], False

        base_val = float(num_str.replace(",", ""))
        scale = _SCALE_FACTORS.get(unit, 1)
        if base_val <= 0:
            return [], False

        raw_terms.append((match.start(), match.end(), num_str, base_val, scale))

    if not raw_terms:
        return [], False

    merged: list[tuple[int, int, float]] = []
    idx = 0
    while idx < len(raw_terms):
        start, end, num_str, base_val, scale = raw_terms[idx]
        total = base_val * scale
        prev_scale = scale
        prev_num_str = num_str
        prev_base = base_val

        while idx + 1 < len(raw_terms):
            next_start, next_end, next_num_str, next_base, next_scale = raw_terms[idx + 1]
            between = sanitized[end:next_start].strip().lower()
            is_compound_join = between in {"", "and"}
            valid_compound = (
                is_compound_join
                and prev_scale > 1
                and next_scale < prev_scale
                and "." not in prev_num_str
                and "," not in prev_num_str
                and prev_base < 1000
                and (next_scale > 1 or next_base < prev_scale)
            )
            if not valid_compound:
                break

            total += next_base * next_scale
            end = next_end
            prev_scale = next_scale
            prev_num_str = next_num_str
            prev_base = next_base
            idx += 1

        if not math.isfinite(total) or total <= 0:
            return [], False

        merged.append((start, end, round(total, 2)))
        idx += 1

    return merged, True


def parse_money_amount(text: str) -> float | None:
    """Deterministically parse a single positive finite monetary amount.

    Supports plain numbers, Indian/Western comma grouping, ``₹``/``Rs``/``INR``,
    and Indian/English scale words including compound forms like
    ``1 lakh 50 thousand``. Rejects zero, negative, non-finite, malformed, and
    ambiguous multi-amount inputs.
    """
    if not isinstance(text, str):
        return None

    expressions, valid = _find_money_expressions(text)
    if not valid or len(expressions) != 1:
        return None

    amount = expressions[0][2]
    if not math.isfinite(amount) or amount <= 0:
        return None
    return amount


def has_transaction_write_intent(text: str) -> bool:
    """Return True when text explicitly asks to record/log a financial write."""
    if not isinstance(text, str):
        return False
    if is_price_or_bare_amount_message(text):
        return False
    return bool(_EXPLICIT_WRITE_KEYWORDS_RE.search(text))


def is_price_or_bare_amount_message(text: str) -> bool:
    """Return True for a bare amount or price clarification without write intent."""
    if not isinstance(text, str):
        return False

    cleaned = text.strip()
    if not cleaned or "?" in cleaned:
        return False

    if _EXPLICIT_WRITE_KEYWORDS_RE.search(cleaned):
        return False

    if _QUESTION_OR_PLAN_KEYWORDS_RE.search(cleaned):
        return False

    expressions, valid = _find_money_expressions(cleaned)
    if not valid or len(expressions) != 1:
        return False

    start, end, _ = expressions[0]
    around_amount = f"{cleaned[:start]} {cleaned[end:]}"
    if _BARE_AMOUNT_WRAPPER_RE.match(around_amount):
        return True

    placeholder_text = f"{cleaned[:start]}__AMOUNT__{cleaned[end:]}"
    return bool(_PRICE_CLARIFICATION_RE.match(placeholder_text))


def extract_purchase_item(text: str) -> str | None:
    """Extract a concise purchase item description from an affordability or price message."""
    if not isinstance(text, str):
        return None

    cleaned = text.strip()
    if not cleaned:
        return None

    match = _AFFORDABILITY_ITEM_RE.search(cleaned)
    candidate = match.group(1) if match else None

    if candidate is None:
        price_of_match = re.search(
            r"\b(?:price|cost)\s+of\s+(?:the\s+|a\s+|an\s+|this\s+|that\s+|my\s+)?([a-z0-9][a-z0-9\s-]{0,50}?)\s+(?:is|was)\b",
            cleaned,
            re.IGNORECASE,
        )
        if price_of_match:
            candidate = price_of_match.group(1)

    if not candidate:
        return None

    candidate = _ITEM_TRAILING_STOP_RE.sub("", candidate).strip()
    candidate = _MONEY_TERM_RE.sub("", candidate).strip()
    candidate = re.sub(r"^(?:a|an|the|this|that|my|some)\s+", "", candidate, flags=re.IGNORECASE).strip()
    candidate = re.sub(r"\s+(?:for|at|around|about|worth)$", "", candidate, flags=re.IGNORECASE).strip()
    candidate = candidate.strip(" .?!,:;-")

    if not candidate or candidate.lower() in {"it", "this", "that", "one", "something", "item", "product"}:
        return None

    return candidate


def extract_requested_context(text: str) -> list[str]:
    """Detect extra financial context requested in a user message."""
    if not isinstance(text, str):
        return []

    found: list[str] = []
    for name, pattern in _CONTEXT_PATTERNS:
        if pattern.search(text) and name not in found:
            found.append(name)
    return found
