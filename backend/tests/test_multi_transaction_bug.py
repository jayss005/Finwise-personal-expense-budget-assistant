from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import csv_importer  # noqa: E402
import database.db as db_module  # noqa: E402
import database.operations as operations  # noqa: E402
import main  # noqa: E402
from database.operations import add_transaction, get_transactions  # noqa: E402


class _FailingSecondInsertConnection:
    def __init__(self, conn: sqlite3.Connection, state: dict[str, int]) -> None:
        self._conn = conn
        self._state = state

    def execute(self, sql: str, params=()):
        if "INSERT INTO transactions" in sql:
            self._state["inserts"] += 1
            if self._state["inserts"] == 2:
                raise sqlite3.OperationalError("simulated insert failure")
        return self._conn.execute(sql, params)

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


class MultiTransactionBugTests(unittest.TestCase):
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

    def test_multi_transaction_one_missing_saves_complete_and_asks_for_unsaved(
        self,
    ) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
                {
                    "description": None,
                    "amount": 500,
                    "type": "expense",
                    "category": "Transport",
                    "date": "2026-11-15",
                },
            ],
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "Spent 200 on coffee and 500 on something"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        saved = get_transactions()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["description"], "Coffee")
        self.assertEqual(saved[0]["amount"], 200.0)
        self.assertEqual(body.get("transactions_added"), 1)
        self.assertTrue(body.get("awaiting_transaction_description"))
        self.assertEqual(body.get("pending_workflow"), "transaction_description")
        self.assertIn("Coffee", body["response"])
        self.assertIn("₹200", body["response"])
        self.assertIn("₹500", body["response"])

    def test_multi_transaction_two_missing_asks_one_at_a_time_and_followup_saves_no_duplicates(
        self,
    ) -> None:
        conv_id = "conv-multi-001"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
                {
                    "description": None,
                    "amount": 500,
                    "type": "expense",
                    "category": "Transport",
                    "date": "2026-11-15",
                },
                {
                    "description": None,
                    "amount": 800,
                    "type": "expense",
                    "category": "Shopping",
                    "date": "2026-11-15",
                },
            ],
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={
                    "message": "Spent 200 on coffee, 500, and 800",
                    "conversation_id": conv_id,
                },
            )

        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertEqual(len(get_transactions()), 1)
        self.assertIn("Coffee", first_body["response"])
        self.assertIn("₹200", first_body["response"])
        self.assertIn("₹500", first_body["response"])
        self.assertNotIn("₹800", first_body["response"])

        def fail_if_called(*_args, **_kwargs):
            raise AssertionError("run_analyzer must not be called for pending follow-up")

        with patch.object(main, "run_analyzer", side_effect=fail_if_called):
            second = self.client.post(
                "/chat",
                json={"message": "Cab", "conversation_id": conv_id},
            )

        self.assertEqual(second.status_code, 200)
        second_body = second.json()
        self.assertEqual(second_body.get("transactions_added"), 1)
        self.assertTrue(second_body.get("awaiting_transaction_description"))
        self.assertIn("₹800", second_body["response"])
        saved_after_second = get_transactions()
        self.assertEqual(len(saved_after_second), 2)
        self.assertEqual(
            sorted(t["description"] for t in saved_after_second),
            ["Cab", "Coffee"],
        )

        with patch.object(main, "run_analyzer", side_effect=fail_if_called):
            third = self.client.post(
                "/chat",
                json={"message": "Groceries", "conversation_id": conv_id},
            )

        self.assertEqual(third.status_code, 200)
        third_body = third.json()
        self.assertEqual(third_body.get("transactions_added"), 1)
        self.assertFalse(third_body.get("awaiting_transaction_description", False))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        saved_final = get_transactions()
        self.assertEqual(len(saved_final), 3)
        self.assertEqual(
            sorted(t["description"] for t in saved_final),
            ["Cab", "Coffee", "Groceries"],
        )

    def test_multi_transaction_all_missing_saves_nothing_and_asks_one_at_a_time(
        self,
    ) -> None:
        conv_id = "conv-multi-002"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": None,
                    "amount": 500,
                    "type": "expense",
                    "category": "Other",
                    "date": "2026-11-15",
                },
                {
                    "description": None,
                    "amount": 800,
                    "type": "expense",
                    "category": "Other",
                    "date": "2026-11-15",
                },
            ],
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={
                    "message": "I spent 500 and 800",
                    "conversation_id": conv_id,
                },
            )

        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertEqual(len(get_transactions()), 0)
        self.assertTrue(first_body.get("awaiting_transaction_description"))
        self.assertIn("₹500", first_body["response"])
        self.assertNotIn("₹800", first_body["response"])

        second = self.client.post(
            "/chat",
            json={"message": "Cab", "conversation_id": conv_id},
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(get_transactions()), 1)
        self.assertIn("₹800", second.json()["response"])

        third = self.client.post(
            "/chat",
            json={"message": "Groceries", "conversation_id": conv_id},
        )
        self.assertEqual(third.status_code, 200)
        self.assertEqual(len(get_transactions()), 2)
        self.assertIsNone(main.pending_workflows.get(conv_id))

    def test_multi_transaction_cancel_drops_remaining_and_keeps_saved(self) -> None:
        conv_id = "conv-multi-003"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
                {
                    "description": None,
                    "amount": 500,
                    "type": "expense",
                    "category": "Transport",
                    "date": "2026-11-15",
                },
                {
                    "description": None,
                    "amount": 800,
                    "type": "expense",
                    "category": "Shopping",
                    "date": "2026-11-15",
                },
            ],
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={
                    "message": "Spent 200 on coffee, 500, and 800",
                    "conversation_id": conv_id,
                },
            )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(get_transactions()), 1)

        cancelled = self.client.post(
            "/chat",
            json={"message": "cancel", "conversation_id": conv_id},
        )
        self.assertEqual(cancelled.status_code, 200)
        cancelled_body = cancelled.json()
        self.assertIn("remain", cancelled_body["response"].lower())
        self.assertIsNone(main.pending_workflows.get(conv_id))
        saved = get_transactions()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["description"], "Coffee")

    def test_multi_transaction_rollback_on_failure(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
                {
                    "description": "Lunch",
                    "amount": 500,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
            ],
        }

        real_get_db = db_module.get_db
        state = {"inserts": 0}
        opened_conns = []

        def fake_get_db():
            conn = _FailingSecondInsertConnection(real_get_db(), state)
            opened_conns.append(conn)
            return conn

        failing_client = TestClient(main.app, raise_server_exceptions=False)
        with (
            patch.object(main, "run_analyzer", return_value=json.dumps(payload)),
            patch.object(operations, "get_db", side_effect=fake_get_db),
        ):
            res = failing_client.post(
                "/chat",
                json={"message": "Spent 200 on coffee and 500 on lunch"},
            )

        for conn in opened_conns:
            try:
                conn.close()
            except Exception:
                pass

        self.assertEqual(res.status_code, 500)
        self.assertEqual(len(get_transactions()), 0)

    def test_csv_preview_handles_existing_null_description(self) -> None:
        add_transaction(
            {
                "description": None,
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )

        self.assertFalse(
            csv_importer.is_duplicate(
                {
                    "date": "2026-11-15",
                    "description": "Coffee",
                    "amount": 500,
                    "type": "expense",
                },
                get_transactions(),
            )
        )

        csv_content = b"date,description,amount\n2026-11-16,Coffee,-200\n"
        res = self.client.post(
            "/preview-csv",
            files={"file": ("statement.csv", csv_content, "text/csv")},
        )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["new_transactions"], 1)
        self.assertEqual(body["duplicates"], 0)
