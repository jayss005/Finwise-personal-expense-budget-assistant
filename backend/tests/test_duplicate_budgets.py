from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import add_budget, get_budgets  # noqa: E402


class DuplicateBudgetsTests(unittest.TestCase):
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

    def test_add_budget_updates_existing_case_and_whitespace_insensitive(self) -> None:
        add_budget("Food", 5000)
        add_budget("  fOoD  ", 8000)

        budgets = get_budgets()
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0]["amount"], 8000)

    def test_chat_add_budget_updates_existing_and_reports_old_and_new_amounts(self) -> None:
        add_budget("Food", 5000)
        conv_id = "conv-budget-update"
        payload = {
            "intent": "add_budget",
            "budget": {"category": "  FOOD ", "amount": 8000},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "set food budget to 8000", "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIn("5,000", body["response"])
        self.assertIn("8,000", body["response"])
        self.assertIn("updated", body["response"].lower())

        budgets = get_budgets()
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0]["amount"], 8000)

    def test_chat_budget_amount_followup_updates_existing_and_reports_old_and_new(self) -> None:
        add_budget("Food", 5000)
        conv_id = "conv-budget-followup"
        payload = {
            "intent": "add_budget",
            "budget": {"category": " food ", "amount": None},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={"message": "set food budget", "conversation_id": conv_id},
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json().get("pending_workflow"), "budget_amount")

        second = self.client.post(
            "/chat",
            json={"message": "9000", "conversation_id": conv_id},
        )
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertIn("5,000", body["response"])
        self.assertIn("9,000", body["response"])
        self.assertIn("updated", body["response"].lower())

        budgets = get_budgets()
        self.assertEqual(len(budgets), 1)
        self.assertEqual(budgets[0]["amount"], 9000)

    def test_init_db_merges_duplicate_budgets_keeps_highest_id_and_enforces_unique_index(self) -> None:
        migration_db = os.path.join(self._temp_dir.name, "legacy_finance.db")
        conn = sqlite3.connect(migration_db)
        conn.execute(
            """
            CREATE TABLE budgets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT,
                amount REAL
            )
            """
        )
        conn.execute("INSERT INTO budgets (id, category, amount) VALUES (1, 'Food', 3000)")
        conn.execute("INSERT INTO budgets (id, category, amount) VALUES (2, '  food ', 6000)")
        conn.execute("INSERT INTO budgets (id, category, amount) VALUES (3, 'FOOD', 7500)")
        conn.execute("INSERT INTO budgets (id, category, amount) VALUES (4, 'Rent', 20000)")
        conn.commit()
        conn.close()

        db_module.DB = migration_db
        stdout_buf = io.StringIO()
        with redirect_stdout(stdout_buf):
            db_module.init_db()

        self.assertIn("2", stdout_buf.getvalue())

        budgets = get_budgets()
        self.assertEqual(len(budgets), 2)
        by_id = {b["id"]: b for b in budgets}
        self.assertEqual(by_id[3]["amount"], 7500)
        self.assertEqual(by_id[4]["amount"], 20000)

        check_conn = sqlite3.connect(migration_db)
        with self.assertRaises(sqlite3.IntegrityError):
            check_conn.execute(
                "INSERT INTO budgets (category, amount) VALUES ('  food  ', 1000)"
            )
        check_conn.close()
