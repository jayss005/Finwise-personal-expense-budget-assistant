import sqlite3

DB = "finance.db"


def get_db():
    return sqlite3.connect(DB)


def init_db():
    db = get_db()

    db.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            description TEXT,
            amount REAL,
            type TEXT,
            category TEXT,
            frequency TEXT,
            date TEXT,
            total_amount REAL,
            installment_amount REAL,
            installments_total INTEGER,
            installments_paid INTEGER DEFAULT 0,
            goal_id INTEGER
        )
    """)

    tx_columns = [
        row[1]
        for row in db.execute("PRAGMA table_info(transactions)").fetchall()
    ]
    if "goal_id" not in tx_columns:
        db.execute("ALTER TABLE transactions ADD COLUMN goal_id INTEGER")

    db.execute("""
        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT,
            amount REAL
        )
    """)

    cursor = db.execute("""
        DELETE FROM budgets
        WHERE id NOT IN (
            SELECT MAX(id)
            FROM budgets
            GROUP BY lower(trim(category))
        )
    """)
    merged_count = cursor.rowcount
    if merged_count > 0:
        print(f"Merged {merged_count} duplicate budget rows.")

    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_budgets_category_unique
        ON budgets (lower(trim(category)))
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            target REAL,
            current REAL,
            deadline TEXT
        )
    """)

    goal_rows = db.execute("SELECT id, name FROM goals ORDER BY id ASC").fetchall()
    seen_goals: dict[str, list[tuple[int, str]]] = {}
    for goal_id, goal_name in goal_rows:
        norm_name = " ".join((goal_name or "").strip().split()).lower()
        seen_goals.setdefault(norm_name, []).append((goal_id, goal_name))

    duplicate_goals = {
        norm_name: items for norm_name, items in seen_goals.items() if len(items) > 1
    }
    if duplicate_goals:
        db.close()
        details = "; ".join(
            f"{norm_name!r}: " + ", ".join(f"id={gid} ({gname!r})" for gid, gname in items)
            for norm_name, items in duplicate_goals.items()
        )
        raise RuntimeError(
            f"Cannot initialize goals unique index: duplicate goal names already exist ({details}). "
            "No goals were deleted."
        )

    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_goals_name_unique
        ON goals (lower(trim(name)))
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('user','assistant')),
            content TEXT NOT NULL,
            pending_workflow TEXT,
            created_at TEXT NOT NULL
        )
    """)

    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation_id_id
        ON chat_messages (conversation_id, id)
    """)

    db.commit()
    db.close()