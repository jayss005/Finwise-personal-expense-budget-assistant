from __future__ import annotations

import calendar
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from date_utils import now_ist_iso, today_ist
from .db import get_db
from .operations import clean_goal_name, normalize_goal_name

ALLOWED_TYPES = frozenset({"expense", "income", "saving"})
ALLOWED_FREQUENCIES = frozenset({"weekly", "monthly", "yearly"})
ALLOWED_STATUSES = frozenset({"active", "paused", "ended"})
MAX_DESCRIPTION_LEN = 100
MAX_START_AGE_DAYS = 365


class DuplicateRecurringRule(Exception):
    """Raised when a non-ended recurring rule with the same key already exists."""


def _parse_iso_date(raw_value: date | str, field_name: str) -> date:
    if isinstance(raw_value, date) and not isinstance(raw_value, datetime):
        return raw_value
    if isinstance(raw_value, str):
        text = raw_value.strip()
        try:
            return datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError(f"Invalid {field_name}: expected YYYY-MM-DD.") from exc
    raise ValueError(f"Invalid {field_name}: expected YYYY-MM-DD.")


def _coerce_today(today: date | str | None) -> date:
    if today is None:
        return today_ist()
    return _parse_iso_date(today, "today")


def _validate_amount(amount: Any) -> float:
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        raise ValueError("Amount must be a positive number.")
    rounded = round(float(amount), 2)
    if rounded <= 0:
        raise ValueError("Amount must be greater than zero.")
    return rounded


def _clean_category(category: str | None) -> str | None:
    if category is None:
        return None
    text = str(category).strip()
    return text if text else None


def next_due_after(
    current_due: date | str,
    frequency: str,
    anchor_day: int,
) -> date | str:
    """Return the next due date after current_due without day-of-month drift."""
    if frequency not in ALLOWED_FREQUENCIES:
        raise ValueError(f"Unsupported frequency: {frequency!r}")

    is_str = isinstance(current_due, str)
    cur = _parse_iso_date(current_due, "current_due")

    if frequency == "weekly":
        nxt = cur + timedelta(days=7)
    elif frequency == "monthly":
        year = cur.year + (cur.month // 12)
        month = (cur.month % 12) + 1
        last_day = calendar.monthrange(year, month)[1]
        nxt = date(year, month, min(anchor_day, last_day))
    else:  # yearly
        year = cur.year + 1
        month = cur.month
        last_day = calendar.monthrange(year, month)[1]
        nxt = date(year, month, min(anchor_day, last_day))

    return nxt.isoformat() if is_str else nxt


def add_recurring_rule(
    description: str,
    amount: float,
    type: str,
    category: str | None,
    frequency: str,
    start_date: date | str,
    end_date: date | str | None = None,
    is_variable: bool = False,
) -> int:
    """Validate and insert a new recurring rule, returning its id."""
    if not isinstance(description, str):
        raise ValueError("Description must be a non-empty string.")
    cleaned_desc = clean_goal_name(description)
    if not cleaned_desc:
        raise ValueError("Description must not be empty.")
    if len(cleaned_desc) > MAX_DESCRIPTION_LEN:
        raise ValueError(f"Description must be at most {MAX_DESCRIPTION_LEN} characters.")
    norm_desc = normalize_goal_name(cleaned_desc)

    rounded_amount = _validate_amount(amount)

    if type not in ALLOWED_TYPES:
        raise ValueError(f"Invalid type: {type!r}. Expected one of {sorted(ALLOWED_TYPES)}.")
    if frequency not in ALLOWED_FREQUENCIES:
        raise ValueError(
            f"Invalid frequency: {frequency!r}. Expected one of {sorted(ALLOWED_FREQUENCIES)}."
        )

    start_d = _parse_iso_date(start_date, "start_date")
    today_d = today_ist()
    if (today_d - start_d).days > MAX_START_AGE_DAYS:
        raise ValueError(
            f"start_date ({start_d.isoformat()}) cannot be more than {MAX_START_AGE_DAYS} days in the past."
        )

    end_d = _parse_iso_date(end_date, "end_date") if end_date is not None else None
    if end_d is not None and end_d < start_d:
        raise ValueError("end_date cannot be before start_date.")

    clean_cat = _clean_category(category)
    anchor_day = start_d.day
    start_str = start_d.isoformat()
    end_str = end_d.isoformat() if end_d is not None else None
    is_var_int = 1 if is_variable else 0
    created_at = now_ist_iso()

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            """
            SELECT id FROM recurring_rules
            WHERE normalized_description = ? AND frequency = ? AND type = ? AND status != 'ended'
            LIMIT 1
            """,
            (norm_desc, frequency, type),
        ).fetchone()
        if existing is not None:
            db.rollback()
            raise DuplicateRecurringRule(
                f"An active or paused {frequency} {type} rule for {cleaned_desc!r} already exists."
            )

        try:
            cursor = db.execute(
                """
                INSERT INTO recurring_rules (
                    description, normalized_description, amount, type, category,
                    frequency, anchor_day, start_date, end_date, next_due_date,
                    status, is_variable, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    cleaned_desc,
                    norm_desc,
                    rounded_amount,
                    type,
                    clean_cat,
                    frequency,
                    anchor_day,
                    start_str,
                    end_str,
                    start_str,
                    is_var_int,
                    created_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            db.rollback()
            raise DuplicateRecurringRule(
                f"An active or paused {frequency} {type} rule for {cleaned_desc!r} already exists."
            ) from exc

        db.commit()
        return int(cursor.lastrowid)
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def _row_to_rule_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": row[0],
        "description": row[1],
        "normalized_description": row[2],
        "amount": row[3],
        "type": row[4],
        "category": row[5],
        "frequency": row[6],
        "anchor_day": row[7],
        "start_date": row[8],
        "end_date": row[9],
        "next_due_date": row[10],
        "status": row[11],
        "is_variable": bool(row[12]),
        "created_at": row[13],
    }


def get_recurring_rule(rule_id: int) -> dict[str, Any] | None:
    """Return a single recurring rule by id, or None if not found."""
    db = get_db()
    try:
        row = db.execute(
            """
            SELECT id, description, normalized_description, amount, type, category,
                   frequency, anchor_day, start_date, end_date, next_due_date,
                   status, is_variable, created_at
            FROM recurring_rules
            WHERE id = ?
            """,
            (rule_id,),
        ).fetchone()
        return _row_to_rule_dict(row) if row is not None else None
    finally:
        db.close()


def get_recurring_rules(status: str | None = None) -> list[dict[str, Any]]:
    """Return recurring rules, optionally filtered by status."""
    if status is not None and status not in ALLOWED_STATUSES:
        raise ValueError(f"Invalid status: {status!r}.")

    db = get_db()
    try:
        if status is not None:
            rows = db.execute(
                """
                SELECT id, description, normalized_description, amount, type, category,
                       frequency, anchor_day, start_date, end_date, next_due_date,
                       status, is_variable, created_at
                FROM recurring_rules
                WHERE status = ?
                ORDER BY id ASC
                """,
                (status,),
            ).fetchall()
        else:
            rows = db.execute(
                """
                SELECT id, description, normalized_description, amount, type, category,
                       frequency, anchor_day, start_date, end_date, next_due_date,
                       status, is_variable, created_at
                FROM recurring_rules
                ORDER BY id ASC
                """
            ).fetchall()
        return [_row_to_rule_dict(row) for row in rows]
    finally:
        db.close()


def update_recurring_rule(
    rule_id: int,
    amount: float | None = None,
    category: str | None = None,
    end_date: date | str | None = None,
) -> bool:
    """Update mutable fields on a recurring rule without altering posted transactions."""
    updates: dict[str, Any] = {}
    if amount is not None:
        updates["amount"] = _validate_amount(amount)
    if category is not None:
        updates["category"] = _clean_category(category)
    parsed_end: date | None = None
    if end_date is not None:
        parsed_end = _parse_iso_date(end_date, "end_date")
        updates["end_date"] = parsed_end.isoformat()

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT start_date FROM recurring_rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        if row is None:
            db.rollback()
            return False

        if parsed_end is not None:
            start_d = _parse_iso_date(row[0], "start_date")
            if parsed_end < start_d:
                db.rollback()
                raise ValueError("end_date cannot be before start_date.")

        if updates:
            assignments = ", ".join(f"{col} = ?" for col in updates)
            values = [*updates.values(), rule_id]
            db.execute(
                f"UPDATE recurring_rules SET {assignments} WHERE id = ?",
                values,
            )

        db.commit()
        return True
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def pause_recurring_rule(rule_id: int) -> bool:
    """Pause an active recurring rule."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT status FROM recurring_rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        if row is None:
            db.rollback()
            return False
        if row[0] == "ended":
            db.rollback()
            raise ValueError("Cannot pause an ended recurring rule.")

        db.execute(
            "UPDATE recurring_rules SET status = 'paused' WHERE id = ?",
            (rule_id,),
        )
        db.commit()
        return True
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def resume_recurring_rule(rule_id: int, today: date | str | None = None) -> bool:
    """Resume a paused recurring rule, skipping missed occurrences prior to today."""
    today_d = _coerce_today(today)
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """
            SELECT frequency, anchor_day, next_due_date, end_date, status
            FROM recurring_rules
            WHERE id = ?
            """,
            (rule_id,),
        ).fetchone()
        if row is None:
            db.rollback()
            return False

        frequency, anchor_day, next_due_str, end_date_str, status = row
        if status == "ended":
            db.rollback()
            raise ValueError("Cannot resume an ended recurring rule.")

        cur = _parse_iso_date(next_due_str, "next_due_date")
        while cur < today_d:
            cur = next_due_after(cur, frequency, anchor_day)

        end_d = _parse_iso_date(end_date_str, "end_date") if end_date_str else None
        new_status = "ended" if (end_d is not None and cur > end_d) else "active"

        db.execute(
            "UPDATE recurring_rules SET status = ?, next_due_date = ? WHERE id = ?",
            (new_status, cur.isoformat(), rule_id),
        )
        db.commit()
        return True
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def end_recurring_rule(rule_id: int, end_date: date | str | None = None) -> bool:
    """Mark a recurring rule as ended, optionally setting end_date."""
    parsed_end = _parse_iso_date(end_date, "end_date") if end_date is not None else None
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT start_date FROM recurring_rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        if row is None:
            db.rollback()
            return False

        if parsed_end is not None:
            start_d = _parse_iso_date(row[0], "start_date")
            if parsed_end < start_d:
                db.rollback()
                raise ValueError("end_date cannot be before start_date.")
            db.execute(
                "UPDATE recurring_rules SET status = 'ended', end_date = ? WHERE id = ?",
                (parsed_end.isoformat(), rule_id),
            )
        else:
            db.execute(
                "UPDATE recurring_rules SET status = 'ended' WHERE id = ?",
                (rule_id,),
            )

        db.commit()
        return True
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def delete_recurring_rule(rule_id: int) -> bool:
    """Delete a recurring rule and clear rule_id on its posted transactions."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            "DELETE FROM recurring_rules WHERE id = ?",
            (rule_id,),
        )
        if cursor.rowcount == 0:
            db.rollback()
            return False

        db.execute(
            "UPDATE transactions SET rule_id = NULL WHERE rule_id = ?",
            (rule_id,),
        )
        db.commit()
        return True
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def ensure_recurring_posted(today: date | str | None = None) -> int:
    """Run one cheap SELECT to check if any active non-variable rule is due, and materialize if so."""
    today_d = _coerce_today(today)
    today_str = today_d.isoformat()

    db = get_db()
    try:
        row = db.execute(
            """
            SELECT 1 FROM recurring_rules
            WHERE status = 'active' AND is_variable = 0 AND next_due_date <= ?
            LIMIT 1
            """,
            (today_str,),
        ).fetchone()
    finally:
        db.close()

    if row is None:
        return 0

    return materialize_due_recurring(today=today_d)


def materialize_due_recurring(
    today: date | str | None = None,
    max_per_rule: int = 24,
) -> int:
    """Post due transactions for active non-variable recurring rules up to today."""
    if max_per_rule < 1:
        raise ValueError("max_per_rule must be at least 1.")
    today_d = _coerce_today(today)

    db = get_db()
    total_inserted = 0
    try:
        db.execute("BEGIN IMMEDIATE")
        rules = db.execute(
            """
            SELECT id, description, amount, type, category, frequency,
                   anchor_day, end_date, next_due_date
            FROM recurring_rules
            WHERE status = 'active' AND is_variable = 0
            ORDER BY id ASC
            """
        ).fetchall()

        for (
            rule_id,
            description,
            amount,
            rule_type,
            category,
            frequency,
            anchor_day,
            end_date_str,
            next_due_str,
        ) in rules:
            next_due = _parse_iso_date(next_due_str, "next_due_date")
            end_d = _parse_iso_date(end_date_str, "end_date") if end_date_str else None
            posted_for_rule = 0
            tx_amount = round(float(amount), 2)
            tx_category = category if category else "unknown"

            while (
                next_due <= today_d
                and (end_d is None or next_due <= end_d)
                and posted_for_rule < max_per_rule
            ):
                cur = db.execute(
                    """
                    INSERT OR IGNORE INTO transactions (
                        description, amount, type, category, frequency, date,
                        total_amount, installment_amount, installments_total,
                        installments_paid, goal_id, rule_id
                    )
                    VALUES (?, ?, ?, ?, 'recurring', ?, NULL, NULL, NULL, 0, NULL, ?)
                    """,
                    (
                        description,
                        tx_amount,
                        rule_type,
                        tx_category,
                        next_due.isoformat(),
                        rule_id,
                    ),
                )
                if cur.rowcount > 0:
                    total_inserted += 1
                posted_for_rule += 1
                next_due = next_due_after(next_due, frequency, anchor_day)

            new_status = "ended" if (end_d is not None and next_due > end_d) else "active"
            db.execute(
                "UPDATE recurring_rules SET next_due_date = ?, status = ? WHERE id = ?",
                (next_due.isoformat(), new_status, rule_id),
            )

        db.commit()
        return total_inserted
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def _monthly_equivalent(amount: float, frequency: str) -> float:
    if frequency == "monthly":
        return round(amount, 2)
    if frequency == "weekly":
        return round(amount * 52.0 / 12.0, 2)
    return round(amount / 12.0, 2)


def _yearly_cost(amount: float, frequency: str) -> float:
    if frequency == "monthly":
        return round(amount * 12.0, 2)
    if frequency == "weekly":
        return round(amount * 52.0, 2)
    return round(amount, 2)


def _empty_totals_bucket() -> dict[str, Any]:
    return {
        "count": 0,
        "total_monthly_equivalent": 0.0,
        "total_yearly_cost": 0.0,
        "total_remaining_this_year_cost": 0.0,
    }


def get_recurring_overview(today: date | str | None = None) -> dict[str, Any]:
    """Compute monthly/yearly equivalents and remaining-this-year costs for non-ended rules."""
    today_d = _coerce_today(today)
    year_end = date(today_d.year, 12, 31)

    db = get_db()
    try:
        rows = db.execute(
            """
            SELECT id, description, amount, type, category, frequency,
                   anchor_day, end_date, next_due_date, status, is_variable
            FROM recurring_rules
            WHERE status != 'ended'
            ORDER BY id ASC
            """
        ).fetchall()
    finally:
        db.close()

    items: list[dict[str, Any]] = []
    buckets: dict[str, dict[str, Any]] = {
        "expense": _empty_totals_bucket(),
        "income": _empty_totals_bucket(),
        "saving": _empty_totals_bucket(),
    }
    includes_variable_estimate = False

    for (
        rule_id,
        description,
        amount,
        rule_type,
        category,
        frequency,
        anchor_day,
        end_date_str,
        next_due_str,
        status,
        is_variable,
    ) in rows:
        amt = round(float(amount), 2)
        monthly_eq = _monthly_equivalent(amt, frequency)
        yearly_cost = _yearly_cost(amt, frequency)

        next_due = _parse_iso_date(next_due_str, "next_due_date")
        end_d = _parse_iso_date(end_date_str, "end_date") if end_date_str else None
        limit_date = min(year_end, end_d) if end_d is not None else year_end

        remaining_occurrences = 0
        cur = next_due
        while cur <= limit_date:
            remaining_occurrences += 1
            cur = next_due_after(cur, frequency, anchor_day)
        remaining_cost = round(amt * remaining_occurrences, 2)

        items.append(
            {
                "id": rule_id,
                "description": description,
                "type": rule_type,
                "category": category,
                "frequency": frequency,
                "status": status,
                "amount_per_period": amt,
                "monthly_equivalent": monthly_eq,
                "yearly_cost": yearly_cost,
                "remaining_this_year_cost": remaining_cost,
                "next_due_date": next_due_str,
                "is_variable": bool(is_variable),
            }
        )

        if status == "active":
            if is_variable:
                includes_variable_estimate = True
            bucket = buckets[rule_type]
            bucket["count"] += 1
            bucket["total_monthly_equivalent"] = round(
                bucket["total_monthly_equivalent"] + monthly_eq, 2
            )
            bucket["total_yearly_cost"] = round(
                bucket["total_yearly_cost"] + yearly_cost, 2
            )
            bucket["total_remaining_this_year_cost"] = round(
                bucket["total_remaining_this_year_cost"] + remaining_cost, 2
            )

    expense_totals = buckets["expense"]
    totals = {
        "count": expense_totals["count"],
        "total_monthly_equivalent": expense_totals["total_monthly_equivalent"],
        "total_yearly_cost": expense_totals["total_yearly_cost"],
        "total_remaining_this_year_cost": expense_totals["total_remaining_this_year_cost"],
        "includes_variable_estimate": includes_variable_estimate,
        "income": buckets["income"],
        "saving": buckets["saving"],
    }

    return {
        "items": items,
        "totals": totals,
    }
