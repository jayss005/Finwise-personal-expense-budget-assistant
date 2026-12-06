from .db import get_db
from datetime import date

def add_transactions(transactions):
    db = get_db()
    try:
        for data in transactions:
            db.execute("""
                INSERT INTO transactions
                (description, amount, type, category, frequency, date,
                 total_amount, installment_amount, installments_total, installments_paid)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                data.get("installments_paid", 0)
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
               installments_paid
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
            "installments_paid": r[10]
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

    current_month = date.today().strftime("%Y-%m")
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
               installments_paid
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
        "installments_paid": row[10]
    }


def delete_transaction(transaction_id):
    db = get_db()

    cursor = db.execute(
        "DELETE FROM transactions WHERE id = ?",
        (transaction_id,)
    )

    db.commit()
    db.close()

    return cursor.rowcount > 0


def update_transaction(transaction_id, data):
    allowed_fields = {
        "description",
        "amount",
        "category",
        "frequency"
    }
    updates = {
        field: value
        for field, value in data.items()
        if field in allowed_fields
    }

    if not updates:
        return False

    db = get_db()

    assignments = ", ".join(f"{field} = ?" for field in updates)
    values = [*updates.values(), transaction_id]

    cursor = db.execute(
        f"UPDATE transactions SET {assignments} WHERE id = ?",
        values
    )

    db.commit()
    db.close()

    return cursor.rowcount > 0


def clear_transactions():
    db = get_db()
    db.execute("DELETE FROM transactions")
    db.commit()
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
    db = get_db()

    db.execute("""
        UPDATE goals
        SET current = current + ?
        WHERE id = ?
    """, (amount, goal_id))

    db.commit()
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
    current_month = month or date.today().strftime("%Y-%m")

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

    cursor = db.execute(
        "DELETE FROM goals WHERE id = ?",
        (goal_id,)
    )

    db.commit()
    db.close()

    return cursor.rowcount > 0
  
def reset_all_data():
    db = get_db()

    db.execute("DELETE FROM transactions")
    db.execute("DELETE FROM budgets")
    db.execute("DELETE FROM goals")

    db.commit()
    db.close()
