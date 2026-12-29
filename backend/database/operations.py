from .db import get_db
from date_utils import now_ist_iso, today_ist, validate_chat_transaction_date
import re

def add_transactions(transactions):
    db = get_db()
    try:
        for data in transactions:
            db.execute("""
                INSERT INTO transactions
                (description, amount, type, category, frequency, date,
                 total_amount, installment_amount, installments_total, installments_paid, goal_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                data["description"],
                data["amount"],
                data["type"],
                data.get("category", "unknown"),
                data.get("frequency", "one_time"),
                data.get("date"),
                data.get("total_amount"),
                data.get("installment_amount"),
                data.get("installments_total"),
                data.get("installments_paid", 0),
                data.get("goal_id")
            ))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def add_transaction(data):
    add_transactions([data])


def get_transactions():
    db = get_db()

    rows = db.execute("""
        SELECT id, description, amount, type, category,
               frequency, date, total_amount,
               installment_amount, installments_total,
               installments_paid, goal_id
        FROM transactions
        ORDER BY id DESC
    """).fetchall()

    db.close()

    return [
        {
            "id": r[0],
            "description": r[1],
            "amount": r[2],
            "type": r[3],
            "category": r[4],
            "frequency": r[5],
            "date": r[6],
            "total_amount": r[7],
            "installment_amount": r[8],
            "installments_total": r[9],
            "installments_paid": r[10],
            "goal_id": r[11]
        }
        for r in rows
    ]


def get_available_months():
    db = get_db()

    rows = db.execute("""
        SELECT DISTINCT substr(date, 1, 7)
        FROM transactions
        WHERE date IS NOT NULL
          AND length(date) >= 7
        ORDER BY substr(date, 1, 7) DESC
    """).fetchall()

    db.close()

    current_month = today_ist().strftime("%Y-%m")
    months = [row[0] for row in rows]

    if current_month not in months:
        months.insert(0, current_month)

    return months


def get_transaction_by_id(transaction_id):
    db = get_db()

    row = db.execute("""
        SELECT id, description, amount, type, category,
               frequency, date, total_amount,
               installment_amount, installments_total,
               installments_paid, goal_id
        FROM transactions
        WHERE id = ?
    """, (transaction_id,)).fetchone()

    db.close()

    if not row:
        return None

    return {
        "id": row[0],
        "description": row[1],
        "amount": row[2],
        "type": row[3],
        "category": row[4],
        "frequency": row[5],
        "date": row[6],
        "total_amount": row[7],
        "installment_amount": row[8],
        "installments_total": row[9],
        "installments_paid": row[10],
        "goal_id": row[11]
    }


def delete_transaction(transaction_id):
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT amount, goal_id FROM transactions WHERE id = ?",
            (transaction_id,),
        ).fetchone()
        if not row:
            db.rollback()
            return False

        amount, goal_id = row
        cursor = db.execute(
            "DELETE FROM transactions WHERE id = ?",
            (transaction_id,),
        )
        if goal_id is not None:
            db.execute(
                "UPDATE goals SET current = MAX(0, current - ?) WHERE id = ?",
                (amount, goal_id),
            )

        db.commit()
        return cursor.rowcount > 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def update_transaction(transaction_id, data):
    if "type" in data:
        raise ValueError("Changing transaction type is not allowed.")
    if "goal_id" in data:
        raise ValueError("Setting or changing goal_id on a transaction is not allowed.")

    allowed_fields = {
        "description",
        "amount",
        "category",
        "frequency",
        "date",
    }
    updates = {
        field: value
        for field, value in data.items()
        if field in allowed_fields
    }

    if not updates:
        return False

    if "date" in updates:
        normalized_date, date_error = validate_chat_transaction_date(updates["date"])
        if date_error:
            raise ValueError(date_error)
        updates["date"] = normalized_date

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT amount, goal_id FROM transactions WHERE id = ?",
            (transaction_id,),
        ).fetchone()
        if not row:
            db.rollback()
            return False

        old_amount, goal_id = row
        assignments = ", ".join(f"{field} = ?" for field in updates)
        values = [*updates.values(), transaction_id]

        cursor = db.execute(
            f"UPDATE transactions SET {assignments} WHERE id = ?",
            values
        )

        if goal_id is not None and "amount" in updates:
            diff = updates["amount"] - old_amount
            db.execute(
                "UPDATE goals SET current = MAX(0, current + ?) WHERE id = ?",
                (diff, goal_id),
            )

        db.commit()
        return cursor.rowcount > 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def clear_transactions():
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        linked = db.execute("""
            SELECT goal_id, COALESCE(SUM(amount), 0)
            FROM transactions
            WHERE goal_id IS NOT NULL
            GROUP BY goal_id
        """).fetchall()
        db.execute("DELETE FROM transactions")
        for goal_id, total_amount in linked:
            db.execute(
                "UPDATE goals SET current = MAX(0, current - ?) WHERE id = ?",
                (total_amount, goal_id),
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def add_budget(category, amount):
    normalized_category = category.strip()
    db = get_db()

    existing = db.execute(
        """
        SELECT id, category, amount
        FROM budgets
        WHERE lower(trim(category)) = lower(?)
        ORDER BY id DESC
        LIMIT 1
        """,
        (normalized_category,)
    ).fetchone()

    if existing:
        budget_id, existing_category, old_amount = existing
        clean_category = existing_category.strip()
        db.execute(
            "UPDATE budgets SET category = ?, amount = ? WHERE id = ?",
            (clean_category, amount, budget_id)
        )
        db.commit()
        db.close()
        return {
            "updated": True,
            "category": clean_category,
            "old_amount": old_amount,
            "amount": amount,
        }

    db.execute(
        "INSERT INTO budgets (category, amount) VALUES (?, ?)",
        (normalized_category, amount)
    )

    db.commit()
    db.close()
    return {
        "updated": False,
        "category": normalized_category,
        "old_amount": None,
        "amount": amount,
    }


def get_budgets():
    db = get_db()

    rows = db.execute(
        "SELECT id, category, amount FROM budgets"
    ).fetchall()

    db.close()

    return [
        {
            "id": r[0],
            "category": r[1],
            "amount": r[2]
        }
        for r in rows
    ]


def clean_goal_name(name):
    return " ".join((name or "").strip().split())


def normalize_goal_name(name):
    return clean_goal_name(name).lower()


def add_goal(name, target, current=0, deadline=None):
    cleaned_name = clean_goal_name(name)
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        existing = find_goal_by_name(cleaned_name, db=db)
        if existing:
            db.rollback()
            return {
                "created": False,
                "goal": None,
                "existing": existing,
            }

        cursor = db.execute("""
            INSERT INTO goals
            (name, target, current, deadline)
            VALUES (?, ?, ?, ?)
        """, (cleaned_name, target, current, deadline))
        db.commit()
        return {
            "created": True,
            "goal": {
                "id": cursor.lastrowid,
                "name": cleaned_name,
                "target": target,
                "current": current,
                "deadline": deadline,
            },
            "existing": None,
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def update_goal_progress(goal_id, amount):
    if amount is None or amount <= 0:
        raise ValueError("Contribution amount must be greater than zero.")

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        goal_row = db.execute(
            "SELECT id, name, target, current, deadline FROM goals WHERE id = ?",
            (goal_id,),
        ).fetchone()
        if not goal_row:
            db.rollback()
            return None

        goal_name = goal_row[1]
        db.execute("""
            UPDATE goals
            SET current = current + ?
            WHERE id = ?
        """, (amount, goal_id))

        db.execute("""
            INSERT INTO transactions
            (description, amount, type, category, frequency, date,
             total_amount, installment_amount, installments_total, installments_paid, goal_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            f"Contribution to {goal_name}",
            amount,
            "saving",
            "Savings",
            "one_time",
            str(today_ist()),
            None,
            None,
            None,
            0,
            goal_id,
        ))

        db.commit()
        return {
            "id": goal_row[0],
            "name": goal_name,
            "target": goal_row[2],
            "current": goal_row[3] + amount,
            "deadline": goal_row[4],
        }
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def find_goal_by_name(name, db=None):
    target_norm = normalize_goal_name(name)
    if not target_norm:
        return None

    own_db = db is None
    if own_db:
        db = get_db()

    try:
        rows = db.execute("""
            SELECT id, name, target, current, deadline
            FROM goals
            ORDER BY id ASC
        """).fetchall()
    finally:
        if own_db:
            db.close()

    for row in rows:
        if normalize_goal_name(row[1]) == target_norm:
            return {
                "id": row[0],
                "name": row[1],
                "target": row[2],
                "current": row[3],
                "deadline": row[4]
            }

    return None


_CONTRIBUTION_STOP_WORDS = frozenset({"my", "the", "a", "an", "goal"})


def _extract_goal_words(text):
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def find_goals_for_contribution(query, db=None):
    """Find goals matching a contribution query: exact normalized match first, else whole-word match."""
    target_norm = normalize_goal_name(query)
    if not target_norm:
        return []

    own_db = db is None
    if own_db:
        db = get_db()

    try:
        rows = db.execute("""
            SELECT id, name, target, current, deadline
            FROM goals
            ORDER BY id ASC
        """).fetchall()
    finally:
        if own_db:
            db.close()

    goals = [
        {
            "id": row[0],
            "name": row[1],
            "target": row[2],
            "current": row[3],
            "deadline": row[4],
        }
        for row in rows
    ]

    exact_matches = [g for g in goals if normalize_goal_name(g["name"]) == target_norm]
    if exact_matches:
        return exact_matches

    query_words = [
        word for word in _extract_goal_words(query)
        if word not in _CONTRIBUTION_STOP_WORDS
    ]
    if not query_words:
        return []

    return [
        g for g in goals
        if all(word in set(_extract_goal_words(g["name"])) for word in query_words)
    ]


def get_goal_by_id(goal_id):
    db = get_db()
    try:
        row = db.execute(
            """
            SELECT id, name, target, current, deadline
            FROM goals
            WHERE id = ?
            """,
            (goal_id,),
        ).fetchone()
    finally:
        db.close()

    if not row:
        return None
    return {
        "id": row[0],
        "name": row[1],
        "target": row[2],
        "current": row[3],
        "deadline": row[4],
    }


def get_goals():
    db = get_db()

    rows = db.execute("""
        SELECT id, name, target, current, deadline
        FROM goals
    """).fetchall()

    db.close()

    return [
        {
            "id": r[0],
            "name": r[1],
            "target": r[2],
            "current": r[3],
            "deadline": r[4]
        }
        for r in rows
    ]


def get_financial_summary(month=None):
    db = get_db()

    # A selected month makes historical imports visible in the overview.
    # Keep the current month as the default for existing API callers.
    current_month = month or today_ist().strftime("%Y-%m")

    income = db.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM transactions
        WHERE type = 'income'
        AND date LIKE ?
    """, (f"{current_month}%",)).fetchone()[0]

    expenses = db.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM transactions
        WHERE type = 'expense'
        AND date LIKE ?
    """, (f"{current_month}%",)).fetchone()[0]

    savings = db.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM transactions
        WHERE type = 'saving'
        AND date LIKE ?
    """, (f"{current_month}%",)).fetchone()[0]

    refunds = db.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM transactions
        WHERE type = 'refund'
        AND date LIKE ?
    """, (f"{current_month}%",)).fetchone()[0]

    db.close()

    actual_expenses = expenses - refunds

    return {
        "income": round(income, 2),
        "expenses": round(actual_expenses, 2),
        "savings": round(savings, 2),
        "refunds": round(refunds, 2),
        "remaining": round(
            income - actual_expenses - savings,
            2
        )
    }

def delete_goal(goal_id):
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            "DELETE FROM goals WHERE id = ?",
            (goal_id,)
        )
        if cursor.rowcount == 0:
            db.rollback()
            return False

        db.execute(
            "UPDATE transactions SET goal_id = NULL WHERE goal_id = ?",
            (goal_id,)
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
  
def reset_all_data():
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM transactions")
        db.execute("DELETE FROM budgets")
        db.execute("DELETE FROM goals")
        db.execute("DELETE FROM recurring_rules")
        db.execute("DELETE FROM chat_messages")
        db.execute("DELETE FROM conversations")
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


MAX_CONVERSATION_ID_LEN = 100
MAX_CONVERSATION_TITLE_LEN = 50


def _normalize_conversation_id(conversation_id: str) -> str:
    return str(conversation_id)[:MAX_CONVERSATION_ID_LEN]


def _build_conversation_title(user_message: str) -> str:
    collapsed = " ".join(str(user_message or "").split())
    return collapsed[:MAX_CONVERSATION_TITLE_LEN]


def save_chat_turn(
    conversation_id: str,
    user_message: str,
    assistant_reply: str,
    pending_workflow: str | None = None,
) -> None:
    """Persist a user message and assistant reply in a single transaction."""
    conv_id = _normalize_conversation_id(conversation_id)
    now_iso = now_ist_iso()
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT id FROM conversations WHERE id = ?",
            (conv_id,),
        ).fetchone()
        if existing is None:
            db.execute(
                """
                INSERT INTO conversations (id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (conv_id, _build_conversation_title(user_message), now_iso, now_iso),
            )
        else:
            db.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now_iso, conv_id),
            )

        db.execute(
            """
            INSERT INTO chat_messages (conversation_id, role, content, pending_workflow, created_at)
            VALUES (?, 'user', ?, NULL, ?)
            """,
            (conv_id, user_message, now_iso),
        )
        db.execute(
            """
            INSERT INTO chat_messages (conversation_id, role, content, pending_workflow, created_at)
            VALUES (?, 'assistant', ?, ?, ?)
            """,
            (conv_id, assistant_reply, pending_workflow, now_iso),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def list_conversations(limit: int = 50) -> list[dict]:
    """Return conversations ordered newest-first by updated_at."""
    db = get_db()
    try:
        rows = db.execute(
            """
            SELECT id, title, updated_at
            FROM conversations
            ORDER BY updated_at DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            {"id": row[0], "title": row[1], "updated_at": row[2]}
            for row in rows
        ]
    finally:
        db.close()


def get_conversation_detail(conversation_id: str) -> dict | None:
    """Return a conversation's metadata and last 200 messages in chronological order."""
    conv_id = _normalize_conversation_id(conversation_id)
    db = get_db()
    try:
        conv = db.execute(
            "SELECT id, title FROM conversations WHERE id = ?",
            (conv_id,),
        ).fetchone()
        if conv is None:
            return None

        rows = db.execute(
            """
            SELECT id, role, content, pending_workflow, created_at
            FROM (
                SELECT id, role, content, pending_workflow, created_at
                FROM chat_messages
                WHERE conversation_id = ?
                ORDER BY id DESC
                LIMIT 200
            )
            ORDER BY id ASC
            """,
            (conv_id,),
        ).fetchall()
        return {
            "id": conv[0],
            "title": conv[1],
            "messages": [
                {
                    "id": row[0],
                    "role": row[1],
                    "content": row[2],
                    "pending_workflow": row[3],
                    "created_at": row[4],
                }
                for row in rows
            ],
        }
    finally:
        db.close()


def delete_conversation(conversation_id: str) -> bool:
    """Delete a conversation and its messages in a single transaction."""
    conv_id = _normalize_conversation_id(conversation_id)
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            "DELETE FROM conversations WHERE id = ?",
            (conv_id,),
        )
        if cursor.rowcount == 0:
            db.rollback()
            return False
        db.execute(
            "DELETE FROM chat_messages WHERE conversation_id = ?",
            (conv_id,),
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
