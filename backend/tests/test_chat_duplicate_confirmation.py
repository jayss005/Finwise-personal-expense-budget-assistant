from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import add_transaction, get_transactions  # noqa: E402


class ChatDuplicateConfirmationTests(unittest.TestCase):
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

    def test_single_duplicate_asks_confirmation_and_yes_saves(self) -> None:
        add_transaction(
            {
                "description": "Coffee",
                "amount": 200,
                "type": "expense",
                "category": "Food",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )
        conv_id = "conv-dup-001"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "  coffee  ",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                }
            ],
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={"message": "Spent 200 on coffee", "conversation_id": conv_id},
            )

        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertEqual(first_body.get("pending_workflow"), "transaction_duplicate")
        self.assertEqual(len(get_transactions()), 1)
        self.assertIn("duplicate", first_body["response"].lower())

        second = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(second.status_code, 200)
        second_body = second.json()
        self.assertEqual(second_body.get("transactions_added"), 1)
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(len(get_transactions()), 2)

    def test_single_duplicate_no_and_cancel_skip_and_other_reasks(self) -> None:
        add_transaction(
            {
                "description": "Coffee",
                "amount": 200,
                "type": "expense",
                "category": "Food",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "COFFEE",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                }
            ],
        }

        for skip_reply, conv_id in [("no", "conv-dup-no"), ("cancel", "conv-dup-cancel")]:
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                first = self.client.post(
                    "/chat",
                    json={"message": "Spent 200 on coffee", "conversation_id": conv_id},
                )
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json().get("pending_workflow"), "transaction_duplicate")

            unclear = self.client.post(
                "/chat",
                json={"message": "maybe", "conversation_id": conv_id},
            )
            self.assertEqual(unclear.status_code, 200)
            self.assertEqual(unclear.json().get("pending_workflow"), "transaction_duplicate")
            self.assertEqual(len(get_transactions()), 1)

            skipped = self.client.post(
                "/chat",
                json={"message": skip_reply, "conversation_id": conv_id},
            )
            self.assertEqual(skipped.status_code, 200)
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertEqual(len(get_transactions()), 1)

    def test_multi_item_saves_non_duplicates_and_asks_duplicates_one_at_a_time(
        self,
    ) -> None:
        add_transaction(
            {
                "description": "Lunch",
                "amount": 300,
                "type": "expense",
                "category": "Food",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )
        conv_id = "conv-dup-multi"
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
                    "description": "  coffee  ",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
                {
                    "description": "LUNCH",
                    "amount": 300,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                },
                {
                    "description": "Book",
                    "amount": 400,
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
                    "message": "Spent 200 on coffee, 200 on coffee, 300 on lunch, 400 on book",
                    "conversation_id": conv_id,
                },
            )

        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertEqual(first_body.get("pending_workflow"), "transaction_duplicate")
        self.assertEqual(first_body.get("transactions_added"), 2)
        self.assertEqual(len(get_transactions()), 3)
        self.assertIn("₹200", first_body["response"])
        self.assertNotIn("LUNCH", first_body["response"])

        second = self.client.post(
            "/chat",
            json={"message": "no", "conversation_id": conv_id},
        )
        self.assertEqual(second.status_code, 200)
        second_body = second.json()
        self.assertEqual(second_body.get("pending_workflow"), "transaction_duplicate")
        self.assertIn("₹300", second_body["response"])
        self.assertEqual(len(get_transactions()), 3)

        third = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(third.status_code, 200)
        self.assertEqual(third.json().get("transactions_added"), 1)
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(len(get_transactions()), 4)

    def test_duplicate_check_after_description_followup_preserves_remaining_items(
        self,
    ) -> None:
        add_transaction(
            {
                "description": "Coffee",
                "amount": 200,
                "type": "expense",
                "category": "Food",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )
        conv_id = "conv-dup-followup"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": None,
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
            first = self.client.post(
                "/chat",
                json={"message": "I spent 200 and 500", "conversation_id": conv_id},
            )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json().get("pending_workflow"), "transaction_description")

        second = self.client.post(
            "/chat",
            json={"message": "  COFFEE  ", "conversation_id": conv_id},
        )
        self.assertEqual(second.status_code, 200)
        second_body = second.json()
        self.assertEqual(second_body.get("pending_workflow"), "transaction_duplicate")
        self.assertEqual(len(get_transactions()), 1)

        third = self.client.post(
            "/chat",
            json={"message": "no", "conversation_id": conv_id},
        )
        self.assertEqual(third.status_code, 200)
        third_body = third.json()
        self.assertEqual(third_body.get("pending_workflow"), "transaction_description")
        self.assertTrue(third_body.get("awaiting_transaction_description"))
        self.assertIn("₹500", third_body["response"])
        self.assertEqual(len(get_transactions()), 1)

        fourth = self.client.post(
            "/chat",
            json={"message": "Cab", "conversation_id": conv_id},
        )
        self.assertEqual(fourth.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_id))
        saved = get_transactions()
        self.assertEqual(len(saved), 2)
        self.assertEqual(sorted(t["description"] for t in saved), ["Cab", "Coffee"])

    def test_three_expenses_two_duplicates_and_one_missing_description_does_not_lose_item(
        self,
    ) -> None:
        today = str(main.date.today())
        for desc, amt in [("coffee", 100), ("groceries", 300)]:
            add_transaction(
                {
                    "description": desc,
                    "amount": amt,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": today,
                }
            )

        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "coffee",
                    "amount": 100,
                    "type": "expense",
                    "category": "Food",
                    "date": today,
                },
                {
                    "description": None,
                    "amount": 500,
                    "type": "expense",
                    "category": "Other",
                    "date": today,
                },
                {
                    "description": "groceries",
                    "amount": 300,
                    "type": "expense",
                    "category": "Food",
                    "date": today,
                },
            ],
        }

        # Case 1: reply "yes" to both duplicate prompts, then describe the 500 item
        conv_yes = "conv-3exp-yes"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={
                    "message": "Spent 100 on coffee, 500, and 300 on groceries",
                    "conversation_id": conv_yes,
                },
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "transaction_duplicate")
        self.assertIn("coffee", r1.json()["response"].lower())

        r2 = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_yes},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "transaction_duplicate")
        self.assertIn("groceries", r2.json()["response"].lower())

        r3 = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_yes},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json().get("pending_workflow"), "transaction_description")
        self.assertIn("₹500", r3.json()["response"])

        r4 = self.client.post(
            "/chat",
            json={"message": "Cab", "conversation_id": conv_yes},
        )
        self.assertEqual(r4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_yes))
        self.assertEqual(len(get_transactions()), 5)

        # Case 2: reply "no" to both duplicate prompts, then describe the 500 item
        conv_no = "conv-3exp-no"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            self.client.post(
                "/chat",
                json={
                    "message": "Spent 100 on coffee, 500, and 300 on groceries",
                    "conversation_id": conv_no,
                },
            )
        n2 = self.client.post("/chat", json={"message": "no", "conversation_id": conv_no})
        self.assertEqual(n2.json().get("pending_workflow"), "transaction_duplicate")
        n3 = self.client.post("/chat", json={"message": "no", "conversation_id": conv_no})
        self.assertEqual(n3.json().get("pending_workflow"), "transaction_description")
        n4 = self.client.post("/chat", json={"message": "Snack", "conversation_id": conv_no})
        self.assertEqual(n4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_no))
        self.assertEqual(len(get_transactions()), 6)

        # Case 3: reply "cancel" at duplicate prompts skips them, then describe 500
        conv_cancel_dup = "conv-3exp-cancel-dup"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            self.client.post(
                "/chat",
                json={
                    "message": "Spent 100 on coffee, 500, and 300 on groceries",
                    "conversation_id": conv_cancel_dup,
                },
            )
        c2 = self.client.post("/chat", json={"message": "cancel", "conversation_id": conv_cancel_dup})
        self.assertEqual(c2.json().get("pending_workflow"), "transaction_duplicate")
        c3 = self.client.post("/chat", json={"message": "cancel", "conversation_id": conv_cancel_dup})
        self.assertEqual(c3.json().get("pending_workflow"), "transaction_description")
        c4 = self.client.post("/chat", json={"message": "Bus", "conversation_id": conv_cancel_dup})
        self.assertEqual(c4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_cancel_dup))
        self.assertEqual(len(get_transactions()), 7)

        # Case 4: reply "cancel" at description prompt cancels pending workflow
        conv_cancel_desc = "conv-3exp-cancel-desc"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            self.client.post(
                "/chat",
                json={
                    "message": "Spent 100 on coffee, 500, and 300 on groceries",
                    "conversation_id": conv_cancel_desc,
                },
            )
        self.client.post("/chat", json={"message": "no", "conversation_id": conv_cancel_desc})
        self.client.post("/chat", json={"message": "no", "conversation_id": conv_cancel_desc})
        cd4 = self.client.post("/chat", json={"message": "cancel", "conversation_id": conv_cancel_desc})
        self.assertEqual(cd4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_cancel_desc))
        self.assertEqual(len(get_transactions()), 7)

    def test_juice_fruit_duplicates_then_snacks_description_and_no_cancel(
        self,
    ) -> None:
        today = str(main.date.today())
        for desc, amt in [("juice", 120), ("fruit", 320)]:
            add_transaction(
                {
                    "description": desc,
                    "amount": amt,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": today,
                }
            )

        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "juice",
                    "amount": 120,
                    "type": "expense",
                    "category": "Food",
                    "date": today,
                },
                {
                    "description": "fruit",
                    "amount": 320,
                    "type": "expense",
                    "category": "Food",
                    "date": today,
                },
                {
                    "description": None,
                    "amount": 520,
                    "type": "expense",
                    "category": "Other",
                    "date": today,
                },
            ],
        }

        # Reply "yes" to both duplicate prompts, then "snacks"
        conv_yes = "conv-jfs-yes"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={
                    "message": "Spent 120 on juice, 320 on fruit, and 520",
                    "conversation_id": conv_yes,
                },
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "transaction_duplicate")
        self.assertIn("juice", r1.json()["response"].lower())

        r2 = self.client.post("/chat", json={"message": "yes", "conversation_id": conv_yes})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "transaction_duplicate")
        self.assertIn("fruit", r2.json()["response"].lower())

        r3 = self.client.post("/chat", json={"message": "yes", "conversation_id": conv_yes})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json().get("pending_workflow"), "transaction_description")
        self.assertIn("₹520", r3.json()["response"])

        r4 = self.client.post("/chat", json={"message": "snacks", "conversation_id": conv_yes})
        self.assertEqual(r4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_yes))

        rows = get_transactions()
        self.assertEqual(len(rows), 5)
        self.assertEqual(
            sorted((r["description"], r["amount"], r["type"], r["date"]) for r in rows),
            sorted([
                ("juice", 120.0, "expense", today),
                ("fruit", 320.0, "expense", today),
                ("juice", 120.0, "expense", today),
                ("fruit", 320.0, "expense", today),
                ("snacks", 520.0, "expense", today),
            ]),
        )
        self.assertEqual(sum(1 for r in rows if r["amount"] == 520.0), 1)

        # Reply "no" to both duplicate prompts, then "chips"
        conv_no = "conv-jfs-no"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            self.client.post(
                "/chat",
                json={
                    "message": "Spent 120 on juice, 320 on fruit, and 520",
                    "conversation_id": conv_no,
                },
            )
        n2 = self.client.post("/chat", json={"message": "no", "conversation_id": conv_no})
        self.assertEqual(n2.json().get("pending_workflow"), "transaction_duplicate")
        n3 = self.client.post("/chat", json={"message": "no", "conversation_id": conv_no})
        self.assertEqual(n3.json().get("pending_workflow"), "transaction_description")
        n4 = self.client.post("/chat", json={"message": "chips", "conversation_id": conv_no})
        self.assertEqual(n4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_no))
        rows_after_no = get_transactions()
        self.assertEqual(len(rows_after_no), 6)
        self.assertEqual(sum(1 for r in rows_after_no if r["amount"] == 520.0), 2)

        # Reply "cancel" at duplicate prompt skips it, and "cancel" at description cancels
        conv_cancel = "conv-jfs-cancel"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            self.client.post(
                "/chat",
                json={
                    "message": "Spent 120 on juice, 320 on fruit, and 520",
                    "conversation_id": conv_cancel,
                },
            )
        c2 = self.client.post("/chat", json={"message": "cancel", "conversation_id": conv_cancel})
        self.assertEqual(c2.json().get("pending_workflow"), "transaction_duplicate")
        c3 = self.client.post("/chat", json={"message": "cancel", "conversation_id": conv_cancel})
        self.assertEqual(c3.json().get("pending_workflow"), "transaction_description")
        c4 = self.client.post("/chat", json={"message": "cancel", "conversation_id": conv_cancel})
        self.assertEqual(c4.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_cancel))
        self.assertEqual(len(get_transactions()), 6)
