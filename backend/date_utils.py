from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
MAX_CHAT_TRANSACTION_AGE_DAYS = 365

_CHAT_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
)


def today_ist() -> date:
    """Return the current calendar date in IST using a fixed UTC+05:30 offset."""
    return datetime.now(IST).date()


def now_ist_iso() -> str:
    """Return the current timestamp as an ISO-8601 string in IST (+05:30)."""
    return datetime.now(IST).isoformat()


def parse_chat_date_input(raw_value: str) -> date | None:
    """Parse YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY, 'today', or 'yesterday'."""
    text = str(raw_value or "").strip()
    if not text:
        return None

    lowered = text.lower()
    today = today_ist()
    if lowered == "today":
        return today
    if lowered == "yesterday":
        return today - timedelta(days=1)

    for fmt in _CHAT_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    return None


def validate_chat_transaction_date(raw_value: str | None) -> tuple[str | None, str | None]:
    """Validate and normalize a chat transaction date (not future, <= 365 days old)."""
    parsed = parse_chat_date_input(raw_value or "")
    if parsed is None:
        return None, (
            "That doesn't look like a valid date. "
            "Please reply with YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY, 'today', 'yesterday', or 'cancel'."
        )

    today = today_ist()
    if parsed > today:
        return None, (
            f"Transaction date ({parsed.isoformat()}) cannot be in the future. "
            "Please reply with a valid date up to today, or 'cancel'."
        )
    if (today - parsed).days > MAX_CHAT_TRANSACTION_AGE_DAYS:
        return None, (
            f"Transaction date ({parsed.isoformat()}) cannot be more than "
            f"{MAX_CHAT_TRANSACTION_AGE_DAYS} days old. "
            "Please reply with a more recent date, or 'cancel'."
        )

    return parsed.isoformat(), None


def validate_goal_deadline(raw_value: str | None) -> tuple[str | None, str | None]:
    """Validate and normalize a goal deadline (today or later, or None if omitted)."""
    text = str(raw_value or "").strip()
    if not text:
        return None, None

    parsed = parse_chat_date_input(text)
    if parsed is None:
        return None, (
            "That goal deadline is not a valid date. "
            "Please resend your goal with a valid date (for example YYYY-MM-DD) that is today or later."
        )

    today = today_ist()
    if parsed < today:
        return None, (
            f"Goal deadline ({parsed.isoformat()}) cannot be in the past. "
            "Please resend your goal with today's date or a future date."
        )

    return parsed.isoformat(), None
