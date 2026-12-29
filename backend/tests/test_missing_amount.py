from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import add_goal, add_transaction, get_transactions  # noqa: E402
from pending_workflows import PENDING_WORKFLOW_TTL  # noqa: E402


class MissingTransactionAmountTests(unittest.TestCase):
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

    def test_no_amount_asks_for_amount_and_saves_nothing(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": None,
                    "amount": None,
                    "type": "expense",
                    "category": "food",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "spent a lot on food", "conversation_id": "conv-amt-1"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["pending_workflow"], "transaction_amount")
        self.assertEqual(body["response"], "How much did you spend on food?")
        self.assertEqual(get_transactions(), [])

        # Income prompt and generic fallback prompt when no label exists
        income_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "salary",
                    "amount": None,
                    "type": "income",
                    "category": "Income",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(income_payload)):
            inc_res = self.client.post(
                "/chat",
                json={"message": "received my salary", "conversation_id": "conv-amt-1b"},
            )
        self.assertEqual(inc_res.json()["response"], "How much did you receive for salary?")

        unlabelled_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": None,
                    "amount": None,
                    "type": "expense",
                    "category": None,
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(unlabelled_payload)):
            unl_res = self.client.post(
                "/chat",
                json={"message": "spent money", "conversation_id": "conv-amt-1c"},
            )
        self.assertEqual(unl_res.json()["response"], "How much was it?")

    def test_reply_250_saves_250_or_asks_description_if_missing(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": None,
                    "amount": None,
                    "type": "expense",
                    "category": "food",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={"message": "spent a lot on food", "conversation_id": "conv-amt-2"},
            )
        self.assertEqual(first.json()["pending_workflow"], "transaction_amount")

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer should not be called")):
            second = self.client.post(
                "/chat",
                json={"message": "250", "conversation_id": "conv-amt-2"},
            )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["pending_workflow"], "transaction_description")
        self.assertIn("What was this ₹250 expense for?", second.json()["response"])
        self.assertEqual(get_transactions(), [])

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer should not be called")):
            third = self.client.post(
                "/chat",
                json={"message": "Lunch", "conversation_id": "conv-amt-2"},
            )
        self.assertEqual(third.status_code, 200)
        self.assertIsNone(third.json().get("pending_workflow"))
        txs = get_transactions()
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["amount"], 250.0)
        self.assertEqual(txs[0]["description"], "Lunch")

    def test_money_formats_1_5k_rs_2000_and_2_lakh_parsed_correctly(self) -> None:
        cases = [
            ("1.5k", 1500.0),
            ("Rs 2,000", 2000.0),
            ("2 lakh", 200000.0),
        ]
        for idx, (reply_text, expected_amount) in enumerate(cases):
            with self.subTest(reply_text=reply_text):
                main.reset_all_data()
                conv_id = f"conv-fmt-{idx}"
                payload = {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": "Groceries",
                            "amount": None,
                            "type": "expense",
                            "category": "Food",
                        }
                    ],
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    self.client.post(
                        "/chat",
                        json={"message": "bought groceries", "conversation_id": conv_id},
                    )

                with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer should not be called")):
                    res = self.client.post(
                        "/chat",
                        json={"message": reply_text, "conversation_id": conv_id},
                    )
                self.assertEqual(res.status_code, 200)
                txs = get_transactions()
                self.assertEqual(len(txs), 1)
                self.assertEqual(txs[0]["amount"], expected_amount)

    def test_non_numeric_reply_reasks_with_example(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": None,
                    "type": "expense",
                    "category": "Food",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            self.client.post(
                "/chat",
                json={"message": "bought coffee", "conversation_id": "conv-amt-reask"},
            )

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer should not be called")):
            res = self.client.post(
                "/chat",
                json={"message": "some money", "conversation_id": "conv-amt-reask"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["pending_workflow"], "transaction_amount")
        self.assertIn("For example: 250 or 1.5k", body["response"])
        self.assertEqual(get_transactions(), [])

    def test_new_request_show_my_goals_drops_pending_question_with_notice(self) -> None:
        add_goal("Laptop", 100000, current=25000)
        tx_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Dinner",
                    "amount": None,
                    "type": "expense",
                    "category": "Food",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(tx_payload)):
            self.client.post(
                "/chat",
                json={"message": "spent on dinner", "conversation_id": "conv-amt-drop"},
            )

        goals_payload = {"intent": "goals"}
        with (
            patch.object(main, "run_analyzer", return_value=json.dumps(goals_payload)),
            patch.object(main, "advise", return_value="Your Laptop goal is at 25%."),
        ):
            res = self.client.post(
                "/chat",
                json={"message": "show my goals", "conversation_id": "conv-amt-drop"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get("conv-amt-drop"))
        self.assertIn("dropped the earlier question", body["response"].lower())
        self.assertIn("Laptop", body["response"])
        self.assertEqual(get_transactions(), [])

    def test_multi_transaction_saves_two_complete_and_asks_for_third_amount(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {"description": "Tea", "amount": 50, "type": "expense", "category": "Food"},
                {"description": "Bus", "amount": 30, "type": "expense", "category": "Transport"},
                {"description": "Lunch", "amount": None, "type": "expense", "category": "Food"},
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "spent 50 on tea, 30 on bus, and lunch", "conversation_id": "conv-amt-multi"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["pending_workflow"], "transaction_amount")
        self.assertEqual(body.get("transactions_added"), 2)
        self.assertIn("Saved Tea (₹50), Bus (₹30).", body["response"])
        self.assertIn("How much did you spend on Lunch?", body["response"])
        self.assertEqual(len(get_transactions()), 2)

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer should not be called")):
            follow = self.client.post(
                "/chat",
                json={"message": "180", "conversation_id": "conv-amt-multi"},
            )
        self.assertEqual(follow.status_code, 200)
        self.assertIsNone(follow.json().get("pending_workflow"))
        self.assertEqual(len(get_transactions()), 3)

    def test_zero_or_negative_amount_fails_as_before(self) -> None:
        for bad_amount in (0, -100):
            with self.subTest(bad_amount=bad_amount):
                payload = {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": "Snack",
                            "amount": bad_amount,
                            "type": "expense",
                            "category": "Food",
                        }
                    ],
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    res = self.client.post(
                        "/chat",
                        json={"message": f"spent {bad_amount} on snack", "conversation_id": f"conv-bad-{bad_amount}"},
                    )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(
                    res.json()["response"],
                    "I couldn't safely understand that request right now. "
                    "Please try again with the amount and description included.",
                )
                self.assertIsNone(res.json().get("pending_workflow"))
                self.assertEqual(get_transactions(), [])

    def test_rest_transactions_rejects_missing_or_zero_amount(self) -> None:
        post_missing = self.client.post("/transactions", json={"description": "Coffee", "type": "expense"})
        self.assertEqual(post_missing.status_code, 405)

        post_zero = self.client.post("/transactions", json={"description": "Coffee", "amount": 0, "type": "expense"})
        self.assertEqual(post_zero.status_code, 405)

        add_transaction({"description": "Coffee", "amount": 100, "type": "expense", "category": "Food"})
        tx_id = get_transactions()[0]["id"]
        put_zero = self.client.put(f"/transactions/{tx_id}", json={"amount": 0})
        self.assertEqual(put_zero.status_code, 422)

    def test_pending_amount_workflow_expires_after_20_minutes(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Food",
                    "amount": None,
                    "type": "expense",
                    "category": "Food",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "spent on food", "conversation_id": "conv-amt-ttl"},
            )
        self.assertEqual(res.json()["pending_workflow"], "transaction_amount")

        wf = main.pending_workflows.get("conv-amt-ttl")
        self.assertIsNotNone(wf)
        wf.created_at = datetime.now(timezone.utc) - PENDING_WORKFLOW_TTL - timedelta(seconds=5)

        self.assertIsNone(main.pending_workflows.get("conv-amt-ttl"))

    def test_no_user_text_appears_in_logs(self) -> None:
        secret_text = "SECRET-9182"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": secret_text,
                    "amount": None,
                    "type": "expense",
                    "category": "Food",
                }
            ],
        }
        with (
            patch.object(main, "run_analyzer", return_value=json.dumps(payload)),
            self.assertLogs("finwise", level="INFO") as logs,
        ):
            self.client.post(
                "/chat",
                json={"message": f"spent on {secret_text}", "conversation_id": "conv-amt-log"},
            )
            self.client.post(
                "/chat",
                json={"message": f"not a number {secret_text}", "conversation_id": "conv-amt-log"},
            )

        joined = "\n".join(logs.output)
        self.assertNotIn(secret_text, joined)


if __name__ == "__main__":
    unittest.main()
