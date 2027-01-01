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
import database.recurring as recurring_db  # noqa: E402
import main  # noqa: E402
from database.operations import get_transactions  # noqa: E402
from database.recurring import add_recurring_rule, get_recurring_rules  # noqa: E402
from pending_workflows import PENDING_WORKFLOW_TTL  # noqa: E402


class RecurringChatTests(unittest.TestCase):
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

    def test_detect_recurring_period_english_and_hinglish(self) -> None:
        self.assertEqual(main.detect_recurring_period("I pay 999 for Netflix every month"), "monthly")
        self.assertEqual(main.detect_recurring_period("Salary 50000"), "monthly")
        self.assertEqual(main.detect_recurring_period("Gym 500 weekly"), "weekly")
        self.assertEqual(main.detect_recurring_period("Milk 400 every week"), "weekly")
        self.assertEqual(main.detect_recurring_period("Tiffin 300 per week"), "weekly")
        self.assertEqual(main.detect_recurring_period("Doodh 350 har hafte"), "weekly")
        self.assertEqual(main.detect_recurring_period("Maid ko 500 hafte me deta hu"), "weekly")
        self.assertEqual(main.detect_recurring_period("Prime 1499 yearly"), "yearly")
        self.assertEqual(main.detect_recurring_period("Insurance 12000 annual"), "yearly")
        self.assertEqual(main.detect_recurring_period("Domain renewed annually for 1000"), "yearly")
        self.assertEqual(main.detect_recurring_period("Club fee 5000 every year"), "yearly")
        self.assertEqual(main.detect_recurring_period("License 2000 per year"), "yearly")
        self.assertEqual(main.detect_recurring_period("Tax 10000 saalana"), "yearly")
        self.assertEqual(main.detect_recurring_period("Insurance 15000 har saal"), "yearly")

    def test_confirm_yes_creates_rule_and_posts_due_transactions(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "recurring",
                }
            ],
        }
        conv_id = "conv-rec-yes"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "I pay 999 for Netflix every month", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1.get("pending_workflow"), "recurring_rule_confirm")
        self.assertIn("Netflix", b1["response"])
        self.assertIn("monthly", b1["response"])
        self.assertEqual(get_recurring_rules(), [])
        self.assertEqual(get_transactions(), [])

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called on yes"),
        ):
            r2 = self.client.post("/chat", json={"message": "yes", "conversation_id": conv_id})
        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()
        self.assertIsNone(b2.get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertIn("Netflix", b2["response"])
        self.assertIn("Posted 1 payment now", b2["response"])
        self.assertIn("Next due", b2["response"])

        rules = get_recurring_rules()
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["description"], "Netflix")
        self.assertEqual(rules[0]["frequency"], "monthly")
        self.assertFalse(rules[0]["is_variable"])

        txs = get_transactions()
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["description"], "Netflix")
        self.assertEqual(txs[0]["amount"], 999)

    def test_confirm_no_saves_nothing(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Spotify",
                    "amount": 119,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "recurring",
                }
            ],
        }
        conv_id = "conv-rec-no"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "Spotify 119 every month", "conversation_id": conv_id},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "recurring_rule_confirm")

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called on no"),
        ):
            r2 = self.client.post("/chat", json={"message": "no", "conversation_id": conv_id})
        self.assertEqual(r2.status_code, 200)
        self.assertIsNone(r2.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(get_recurring_rules(), [])
        self.assertEqual(get_transactions(), [])

    def test_duplicate_rule_replies_without_pending_workflow(self) -> None:
        today_str = recurring_db.today_ist().isoformat()
        add_recurring_rule(
            description="Netflix",
            amount=999,
            type="expense",
            category="Entertainment",
            frequency="monthly",
            start_date=today_str,
        )
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "recurring",
                }
            ],
        }
        conv_id = "conv-rec-dup"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "Netflix 999 monthly", "conversation_id": conv_id},
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertIn("already exists", body["response"].lower())
        self.assertIn("next due", body["response"].lower())
        self.assertEqual(len(get_recurring_rules()), 1)

    def test_missing_amount_then_confirmation_chain(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Gym",
                    "amount": None,
                    "type": "expense",
                    "category": "Health",
                    "frequency": "recurring",
                }
            ],
        }
        conv_id = "conv-rec-missing-amt"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "I pay for Gym every month", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "transaction_amount")
        self.assertEqual(get_recurring_rules(), [])

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called"),
        ):
            r2 = self.client.post("/chat", json={"message": "1500", "conversation_id": conv_id})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json().get("pending_workflow"), "recurring_rule_confirm")
            self.assertIn("Gym", r2.json()["response"])
            self.assertEqual(get_recurring_rules(), [])
            self.assertEqual(get_transactions(), [])

            r3 = self.client.post("/chat", json={"message": "yes", "conversation_id": conv_id})
            self.assertEqual(r3.status_code, 200)
            self.assertIsNone(r3.json().get("pending_workflow"))

        rules = get_recurring_rules()
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["amount"], 1500)
        self.assertEqual(len(get_transactions()), 1)

    def test_past_start_date_wording(self) -> None:
        past_date = (recurring_db.today_ist() - timedelta(days=35)).isoformat()
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Rent",
                    "amount": 15000,
                    "type": "expense",
                    "category": "Rent",
                    "frequency": "recurring",
                    "date": past_date,
                }
            ],
        }
        conv_id = "conv-rec-past"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": f"Rent 15000 monthly starting {past_date}", "conversation_id": conv_id},
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body.get("pending_workflow"), "recurring_rule_confirm")
        self.assertIn("This will also add the past payments up to today.", body["response"])

    def test_variable_recurring_creates_variable_rule_and_posts_nothing(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Electricity bill",
                    "amount": 1800,
                    "type": "expense",
                    "category": "Utilities",
                    "frequency": "variable_recurring",
                }
            ],
        }
        conv_id = "conv-rec-var"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "Electricity bill around 1800 every month", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1.get("pending_workflow"), "recurring_rule_confirm")
        self.assertIn("estimate", b1["response"].lower())
        self.assertIn("not be posted automatically", b1["response"].lower())

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called"),
        ):
            r2 = self.client.post("/chat", json={"message": "yes", "conversation_id": conv_id})
        self.assertEqual(r2.status_code, 200)
        self.assertIsNone(r2.json().get("pending_workflow"))
        self.assertIn("no transactions were posted automatically", r2.json()["response"].lower())

        rules = get_recurring_rules()
        self.assertEqual(len(rules), 1)
        self.assertTrue(rules[0]["is_variable"])
        self.assertEqual(get_transactions(), [])

    def test_expired_pending_workflow_dropped_notice(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Hotstar",
                    "amount": 299,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "recurring",
                }
            ],
        }
        conv_id = "conv-rec-ttl"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "Hotstar 299 monthly", "conversation_id": conv_id},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "recurring_rule_confirm")

        wf = main.pending_workflows.get(conv_id)
        self.assertIsNotNone(wf)
        notice = main.build_dropped_workflow_notice(wf)
        self.assertIn("dropped", notice.lower())
        self.assertIn("Hotstar", notice)

        wf.created_at = datetime.now(timezone.utc) - PENDING_WORKFLOW_TTL - timedelta(seconds=5)
        self.assertIsNone(main.pending_workflows.get(conv_id))

    def test_unrelated_message_while_pending_behaves_like_other_confirmations(self) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "recurring",
                }
            ],
        }
        conv_id = "conv-rec-unrelated"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "Netflix 999 monthly", "conversation_id": conv_id},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "recurring_rule_confirm")

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called"),
        ) as mock_analyzer:
            r2 = self.client.post(
                "/chat",
                json={"message": "how much did I spend?", "conversation_id": conv_id},
            )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 0)
        self.assertEqual(r2.json().get("pending_workflow"), "recurring_rule_confirm")
        self.assertIsNotNone(main.pending_workflows.get(conv_id))
        self.assertEqual(get_recurring_rules(), [])

    def test_one_time_emi_and_refund_flows_unchanged(self) -> None:
        one_time = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": 150,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                }
            ],
        }
        emi = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Phone EMI",
                    "amount": 3000,
                    "type": "expense",
                    "category": "Electronics",
                    "frequency": "emi",
                    "total_amount": 36000,
                    "installment_amount": 3000,
                    "installments_total": 12,
                }
            ],
        }
        refund = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Order refund",
                    "amount": 500,
                    "type": "refund",
                    "category": "Shopping",
                    "frequency": "recurring",
                }
            ],
        }
        for idx, payload in enumerate((one_time, emi, refund), start=1):
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                res = self.client.post(
                    "/chat",
                    json={"message": f"msg {idx}", "conversation_id": f"conv-unchanged-{idx}"},
                )
            self.assertEqual(res.status_code, 200)
            self.assertIsNone(res.json().get("pending_workflow"))
        self.assertEqual(get_recurring_rules(), [])
        self.assertEqual(len(get_transactions()), 3)

    def test_recurring_guard_rewrites_electricity_payload_to_confirmation(self) -> None:
        payload = {
            "intent": "recurring",
            "transactions": [
                {
                    "description": "electricity bill",
                    "amount": 1800,
                    "type": "expense",
                    "category": "Bills",
                    "frequency": "variable_recurring",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={
                    "message": "electricity bill about 1800 every month",
                    "conversation_id": "conv-guard-elec",
                },
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body.get("pending_workflow"), "recurring_rule_confirm")
        self.assertIn("electricity bill", body["response"])
        self.assertNotIn("no recurring payments set up yet", body["response"])
        self.assertEqual(get_recurring_rules(), [])
        self.assertEqual(get_transactions(), [])

    def test_recurring_guard_does_not_fire_for_empty_transactions(self) -> None:
        payload = {
            "intent": "recurring",
            "transactions": [],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={
                    "message": "what are my recurring expenses",
                    "conversation_id": "conv-guard-empty",
                },
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIn("no recurring payments set up yet", body["response"])

    def test_recurring_guard_does_not_fire_for_one_time_frequency(self) -> None:
        payload = {
            "intent": "recurring",
            "transactions": [
                {
                    "description": "coffee",
                    "amount": 150,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={
                    "message": "show recurring coffee",
                    "conversation_id": "conv-guard-onetime",
                },
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIn("no recurring payments set up yet", body["response"])

    def test_recurring_guard_does_not_fire_for_emi_frequency(self) -> None:
        payload = {
            "intent": "recurring",
            "transactions": [
                {
                    "description": "Phone EMI",
                    "amount": 3000,
                    "type": "expense",
                    "category": "Electronics",
                    "frequency": "emi",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={
                    "message": "show recurring EMI",
                    "conversation_id": "conv-guard-emi",
                },
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIn("no recurring payments set up yet", body["response"])


if __name__ == "__main__":
    unittest.main()
