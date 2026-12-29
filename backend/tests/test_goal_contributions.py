from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import (  # noqa: E402
    add_goal,
    add_transaction,
    clear_transactions,
    delete_goal,
    delete_transaction,
    get_financial_summary,
    get_goals,
    get_transactions,
    reset_all_data,
    update_goal_progress,
    update_transaction,
)
from date_utils import today_ist  # noqa: E402


class GoalContributionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        self.db_path = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.DB = self.db_path
        db_module.init_db()
        main.pending_workflows.clear_all()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        main.pending_workflows.clear_all()
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def _raw_query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def _seed_goal(self, name: str = "Laptop", target: float = 50000, current: float = 10000) -> int:
        res = add_goal(name, target, current=current, deadline="2027-01-01")
        return res["goal"]["id"]

    def test_contribution_creates_one_linked_saving_and_updates_goal(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        payload = {
            "intent": "contribute_goal",
            "goal": {"name": "Laptop", "current": 5000},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 5000 to my Laptop goal", "conversation_id": "conv-contrib-1"},
            )

        self.assertEqual(res.status_code, 200)
        goal_rows = self._raw_query(
            "SELECT id, name, target, current FROM goals WHERE id = ?",
            (goal_id,),
        )
        self.assertEqual(goal_rows, [(goal_id, "Laptop", 50000.0, 15000.0)])

        tx_rows = self._raw_query(
            "SELECT description, amount, type, date, goal_id FROM transactions"
        )
        self.assertEqual(
            tx_rows,
            [("Contribution to Laptop", 5000.0, "saving", str(date.today()), goal_id)],
        )

    def test_monthly_savings_and_remaining_change_by_contribution_amount(self) -> None:
        self._seed_goal("Laptop", target=50000, current=10000)
        add_transaction(
            {
                "description": "Salary",
                "amount": 40000,
                "type": "income",
                "category": "Income",
                "frequency": "one_time",
                "date": str(date.today()),
            }
        )
        before = get_financial_summary()
        self.assertEqual(before["savings"], 0.0)
        self.assertEqual(before["remaining"], 40000.0)

        payload = {
            "intent": "contribute_goal",
            "goal": {"name": "Laptop", "current": 5000},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "save 5000 for Laptop", "conversation_id": "conv-summary-1"},
            )

        self.assertEqual(res.status_code, 200)
        after = get_financial_summary()
        self.assertEqual(after["savings"], 5000.0)
        self.assertEqual(after["remaining"], 35000.0)

    def test_rollback_leaves_goal_and_transactions_unchanged_when_insert_fails(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)

        real_connect = sqlite3.connect

        class FailingInsertConnection:
            def __init__(self, inner: sqlite3.Connection) -> None:
                self._inner = inner

            def execute(self, sql: str, params=()):
                if "INSERT INTO transactions" in sql:
                    raise sqlite3.OperationalError("simulated insert failure")
                return self._inner.execute(sql, params)

            def commit(self) -> None:
                self._inner.commit()

            def rollback(self) -> None:
                self._inner.rollback()

            def close(self) -> None:
                self._inner.close()

        with patch(
            "database.operations.get_db",
            side_effect=lambda: FailingInsertConnection(real_connect(self.db_path)),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                update_goal_progress(goal_id, 5000)

        goal_rows = self._raw_query(
            "SELECT id, current FROM goals WHERE id = ?",
            (goal_id,),
        )
        self.assertEqual(goal_rows, [(goal_id, 10000.0)])
        self.assertEqual(self._raw_query("SELECT id FROM transactions"), [])

    def test_zero_contribution_is_rejected(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        payload = {
            "intent": "contribute_goal",
            "goal": {"name": "Laptop", "current": 0},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 0 to Laptop", "conversation_id": "conv-zero-1"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertIn("greater than zero", res.json()["response"].lower())
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )
        self.assertEqual(self._raw_query("SELECT id FROM transactions"), [])

        with self.assertRaises(ValueError):
            update_goal_progress(goal_id, 0)

    def test_over_target_contribution_saves_and_mentions_over_target(self) -> None:
        goal_id = self._seed_goal("Laptop", target=15000, current=10000)
        payload = {
            "intent": "contribute_goal",
            "goal": {"name": "Laptop", "current": 8000},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 8000 to Laptop", "conversation_id": "conv-over-1"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertIn("over target", res.json()["response"].lower())
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(18000.0,)],
        )
        self.assertEqual(
            self._raw_query("SELECT amount, type, goal_id FROM transactions"),
            [(8000.0, "saving", goal_id)],
        )

    def test_deleting_linked_saving_reduces_goal_with_floor_zero(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        update_goal_progress(goal_id, 5000)
        tx_id = get_transactions()[0]["id"]

        self.assertTrue(delete_transaction(tx_id))
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )
        self.assertEqual(self._raw_query("SELECT id FROM transactions"), [])

        # Floor at 0 when goal.current is smaller than the linked transaction amount.
        update_goal_progress(goal_id, 4000)
        tx2_id = get_transactions()[0]["id"]
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE goals SET current = 1000 WHERE id = ?", (goal_id,))
        conn.commit()
        conn.close()

        self.assertTrue(delete_transaction(tx2_id))
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(0.0,)],
        )

    def test_editing_linked_saving_amount_adjusts_goal_and_rejects_type_or_goal_id(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        update_goal_progress(goal_id, 5000)
        tx_id = get_transactions()[0]["id"]

        self.assertTrue(update_transaction(tx_id, {"amount": 8000}))
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(18000.0,)],
        )

        self.assertTrue(update_transaction(tx_id, {"description": "Laptop bonus", "category": "Goal Savings"}))
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(18000.0,)],
        )
        self.assertEqual(
            self._raw_query("SELECT description, category, goal_id FROM transactions WHERE id = ?", (tx_id,)),
            [("Laptop bonus", "Goal Savings", goal_id)],
        )

        with self.assertRaises(ValueError):
            update_transaction(tx_id, {"type": "expense"})

        with self.assertRaises(ValueError):
            update_transaction(tx_id, {"goal_id": 999})

    def test_deleting_goal_keeps_savings_and_clears_goal_id(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        update_goal_progress(goal_id, 5000)
        tx_id = get_transactions()[0]["id"]

        self.assertTrue(delete_goal(goal_id))
        self.assertEqual(self._raw_query("SELECT id FROM goals"), [])
        self.assertEqual(
            self._raw_query("SELECT id, amount, type, goal_id FROM transactions WHERE id = ?", (tx_id,)),
            [(tx_id, 5000.0, "saving", None)],
        )

    def test_unlinked_saving_deletes_and_edits_as_before(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        add_transaction(
            {
                "description": "General saving",
                "amount": 3000,
                "type": "saving",
                "category": "Savings",
                "frequency": "one_time",
                "date": str(date.today()),
            }
        )
        tx_id = get_transactions()[0]["id"]
        self.assertEqual(
            self._raw_query("SELECT goal_id FROM transactions WHERE id = ?", (tx_id,)),
            [(None,)],
        )

        self.assertTrue(update_transaction(tx_id, {"amount": 4500}))
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )

        self.assertTrue(delete_transaction(tx_id))
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )
        self.assertEqual(self._raw_query("SELECT id FROM transactions"), [])

    def test_restarting_init_db_twice_is_safe_and_migrates_old_rows(self) -> None:
        legacy_db = os.path.join(self._temp_dir.name, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute("""
            CREATE TABLE transactions (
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
                installments_paid INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            INSERT INTO transactions (description, amount, type, category, frequency, date)
            VALUES ('Old saving', 1200, 'saving', 'Savings', 'one_time', '2026-01-01')
        """)
        conn.commit()
        conn.close()

        db_module.DB = legacy_db
        db_module.init_db()
        db_module.init_db()

        conn = sqlite3.connect(legacy_db)
        cols = [row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()]
        rows = conn.execute("SELECT description, amount, goal_id FROM transactions").fetchall()
        conn.close()

        self.assertIn("goal_id", cols)
        self.assertEqual(rows, [("Old saving", 1200.0, None)])

    def test_rest_and_chat_delete_update_apply_goal_adjustments(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        update_goal_progress(goal_id, 5000)
        tx1_id = get_transactions()[0]["id"]

        # REST PUT
        put_res = self.client.put(f"/transactions/{tx1_id}", json={"amount": 7000})
        self.assertEqual(put_res.status_code, 200)
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(17000.0,)],
        )

        # REST PUT type change rejected
        put_type_res = self.client.put(f"/transactions/{tx1_id}", json={"type": "expense"})
        self.assertEqual(put_type_res.status_code, 400)

        # Chat update
        chat_upd_payload = {
            "intent": "update",
            "transaction_id": tx1_id,
            "update": {"amount": 4000},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(chat_upd_payload)):
            chat_upd = self.client.post(
                "/chat",
                json={"message": f"update transaction {tx1_id} to 4000", "conversation_id": "conv-rest-chat-upd"},
            )
        self.assertEqual(chat_upd.status_code, 200)
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(14000.0,)],
        )

        # Chat delete with confirmation workflow
        chat_del_payload = {"intent": "delete", "transaction_id": tx1_id}
        with patch.object(main, "run_analyzer", return_value=json.dumps(chat_del_payload)):
            first = self.client.post(
                "/chat",
                json={"message": f"delete transaction {tx1_id}", "conversation_id": "conv-rest-chat-del"},
            )
        self.assertEqual(first.json().get("pending_workflow"), "delete_confirmation")
        confirm = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": "conv-rest-chat-del"},
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )

        # REST DELETE
        update_goal_progress(goal_id, 2500)
        tx2_id = get_transactions()[0]["id"]
        del_res = self.client.delete(f"/transactions/{tx2_id}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )

    def test_clear_transactions_and_reset_all_data(self) -> None:
        goal_id = self._seed_goal("Laptop", target=50000, current=10000)
        update_goal_progress(goal_id, 5000)
        clear_transactions()
        self.assertEqual(self._raw_query("SELECT id FROM transactions"), [])
        self.assertEqual(
            self._raw_query("SELECT current FROM goals WHERE id = ?", (goal_id,)),
            [(10000.0,)],
        )

        update_goal_progress(goal_id, 3000)
        from database.recurring import add_recurring_rule

        add_recurring_rule(
            "Internet",
            999,
            "expense",
            "Utilities",
            "monthly",
            str(today_ist()),
        )
        reset_all_data()
        self.assertEqual(self._raw_query("SELECT id FROM transactions"), [])
        self.assertEqual(self._raw_query("SELECT id FROM goals"), [])
        self.assertEqual(self._raw_query("SELECT id FROM recurring_rules"), [])
