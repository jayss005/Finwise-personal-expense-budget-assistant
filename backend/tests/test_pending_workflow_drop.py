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
from database.operations import (  # noqa: E402
    add_goal,
    add_transaction,
    get_budgets,
    get_goals,
    get_transactions,
)


class PendingWorkflowDropTests(unittest.TestCase):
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

    def _seed_base_finances(self) -> None:
        add_transaction(
            {
                "description": "Salary",
                "amount": 50000,
                "type": "income",
                "category": "Income",
                "frequency": "recurring",
                "date": "2026-11-01",
            }
        )

    def _start_pending_amount_workflow(self, kind: str, conv_id: str) -> None:
        if kind == "affordability_amount":
            msg = "Can I afford a phone?"
            payload = {"intent": "affordability", "amount": None}
        elif kind == "what_if_amount":
            msg = "What if I buy a phone?"
            payload = {"intent": "what_if", "amount": None}
        elif kind == "budget_amount":
            msg = "Set a Food budget"
            payload = {"intent": "add_budget", "budget": {"category": "Food", "amount": None}}
        elif kind == "goal_target":
            msg = "Create a Vacation goal"
            payload = {
                "intent": "add_goal",
                "goal": {"name": "Vacation", "target": None, "current": 0},
            }
        else:
            raise ValueError(f"Unsupported amount kind: {kind}")

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": msg, "month": "2026-11", "conversation_id": conv_id},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json().get("pending_workflow"), kind)
        self.assertIsNotNone(main.pending_workflows.get(conv_id))

    def test_amount_kinds_answered_by_5000_without_calling_analyzer(self) -> None:
        for kind in ("affordability_amount", "what_if_amount", "budget_amount", "goal_target"):
            with self.subTest(kind=kind):
                # Fresh DB state per subtest
                main.reset_all_data()
                self._seed_base_finances()
                conv_id = f"conv-ans-{kind}"
                self._start_pending_amount_workflow(kind, conv_id)

                with (
                    patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer should not be called")) as mock_analyzer,
                    patch.object(main, "advise", return_value="Mocked advice."),
                ):
                    res = self.client.post(
                        "/chat",
                        json={"message": "5000", "month": "2026-11", "conversation_id": conv_id},
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 0)
                self.assertIsNone(main.pending_workflows.get(conv_id))

                if kind == "budget_amount":
                    budgets = get_budgets()
                    self.assertEqual(len(budgets), 1)
                    self.assertEqual(budgets[0]["category"], "Food")
                    self.assertEqual(budgets[0]["amount"], 5000.0)
                elif kind == "goal_target":
                    goals = get_goals()
                    self.assertEqual(len(goals), 1)
                    self.assertEqual(goals[0]["name"], "Vacation")
                    self.assertEqual(goals[0]["target"], 5000.0)
                else:
                    self.assertEqual(len(get_transactions()), 1)
                    self.assertEqual(get_budgets(), [])
                    self.assertEqual(get_goals(), [])

    def test_amount_kinds_drop_on_question_with_notice_and_call_analyzer_once(self) -> None:
        for kind in ("affordability_amount", "what_if_amount", "budget_amount", "goal_target"):
            with self.subTest(kind=kind):
                main.reset_all_data()
                self._seed_base_finances()
                conv_id = f"conv-drop-q-{kind}"
                self._start_pending_amount_workflow(kind, conv_id)

                with (
                    patch.object(
                        main,
                        "run_analyzer",
                        return_value=json.dumps({"intent": "question"}),
                    ) as mock_analyzer,
                    patch.object(main, "advise", return_value="You spent ₹0."),
                ):
                    res = self.client.post(
                        "/chat",
                        json={
                            "message": "how much did I spend?",
                            "month": "2026-11",
                            "conversation_id": conv_id,
                        },
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 1)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                body = res.json()
                self.assertIsNone(body.get("pending_workflow"))
                self.assertIn("dropped", body["response"].lower())
                self.assertIn("You spent ₹0.", body["response"])
                self.assertEqual(len(get_transactions()), 1)
                self.assertEqual(get_budgets(), [])
                self.assertEqual(get_goals(), [])

    def test_amount_kinds_drop_on_statement_and_save_transaction(self) -> None:
        for kind in ("affordability_amount", "what_if_amount", "budget_amount", "goal_target"):
            with self.subTest(kind=kind):
                main.reset_all_data()
                self._seed_base_finances()
                conv_id = f"conv-drop-stmt-{kind}"
                self._start_pending_amount_workflow(kind, conv_id)

                tea_payload = {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": "Tea",
                            "amount": 200,
                            "type": "expense",
                            "category": "Food",
                            "date": "2026-11-12",
                        }
                    ],
                }
                with patch.object(
                    main,
                    "run_analyzer",
                    return_value=json.dumps(tea_payload),
                ) as mock_analyzer:
                    res = self.client.post(
                        "/chat",
                        json={
                            "message": "I spent 200 on tea",
                            "month": "2026-11",
                            "conversation_id": conv_id,
                        },
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 1)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                body = res.json()
                self.assertIn("dropped", body["response"].lower())
                self.assertIn("Tea", body["response"])

                txs = get_transactions()
                self.assertEqual(len(txs), 2)
                tea = [t for t in txs if t["description"] == "Tea"][0]
                self.assertEqual(tea["amount"], 200.0)
                self.assertEqual(tea["type"], "expense")
                self.assertEqual(get_budgets(), [])
                self.assertEqual(get_goals(), [])

    def test_amount_kinds_reask_on_typo_without_dropping_or_calling_analyzer(self) -> None:
        for kind in ("affordability_amount", "what_if_amount", "budget_amount", "goal_target"):
            with self.subTest(kind=kind):
                main.reset_all_data()
                self._seed_base_finances()
                conv_id = f"conv-typo-{kind}"
                self._start_pending_amount_workflow(kind, conv_id)

                with patch.object(
                    main,
                    "run_analyzer",
                    side_effect=AssertionError("analyzer should not be called"),
                ) as mock_analyzer:
                    res = self.client.post(
                        "/chat",
                        json={"message": "abc", "month": "2026-11", "conversation_id": conv_id},
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 0)
                wf = main.pending_workflows.get(conv_id)
                self.assertIsNotNone(wf)
                assert wf is not None
                self.assertEqual(wf.kind, kind)
                self.assertEqual(res.json().get("pending_workflow"), kind)
                self.assertNotIn("dropped", res.json()["response"].lower())
                self.assertEqual(len(get_transactions()), 1)
                self.assertEqual(get_budgets(), [])
                self.assertEqual(get_goals(), [])

    def test_amount_kinds_cancel_unchanged(self) -> None:
        for kind in ("affordability_amount", "what_if_amount", "budget_amount", "goal_target"):
            with self.subTest(kind=kind):
                main.reset_all_data()
                conv_id = f"conv-cancel-{kind}"
                self._start_pending_amount_workflow(kind, conv_id)

                with patch.object(
                    main,
                    "run_analyzer",
                    side_effect=AssertionError("analyzer should not be called"),
                ) as mock_analyzer:
                    res = self.client.post(
                        "/chat",
                        json={"message": "cancel", "month": "2026-11", "conversation_id": conv_id},
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 0)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                self.assertEqual(res.json()["response"], "Okay, I cancelled that request.")

    def _start_transaction_description(self, conv_id: str) -> None:
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": None,
                    "amount": 500,
                    "type": "expense",
                    "category": "Other",
                    "date": "2026-11-15",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "I spent 500", "month": "2026-11", "conversation_id": conv_id},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json().get("pending_workflow"), "transaction_description")

    def test_transaction_description_answered_by_electricity_bill_and_paid_rent(self) -> None:
        for desc in ("Electricity bill", "Paid rent"):
            with self.subTest(desc=desc):
                main.reset_all_data()
                conv_id = f"conv-desc-{desc.replace(' ', '_')}"
                self._start_transaction_description(conv_id)

                with patch.object(
                    main,
                    "run_analyzer",
                    side_effect=AssertionError("analyzer should not be called"),
                ) as mock_analyzer:
                    res = self.client.post(
                        "/chat",
                        json={"message": desc, "month": "2026-11", "conversation_id": conv_id},
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 0)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                txs = get_transactions()
                self.assertEqual(len(txs), 1)
                self.assertEqual(txs[0]["description"], desc)
                self.assertEqual(txs[0]["amount"], 500.0)
                self.assertEqual(txs[0]["type"], "expense")

    def test_transaction_description_drops_on_questions_statements_and_bare_amount(self) -> None:
        self._seed_base_finances()

        for msg in ("how much did I spend?", "what is my balance"):
            with self.subTest(msg=msg):
                conv_id = f"conv-td-q-{hash(msg)}"
                self._start_transaction_description(conv_id)
                with (
                    patch.object(
                        main,
                        "run_analyzer",
                        return_value=json.dumps({"intent": "question"}),
                    ) as mock_analyzer,
                    patch.object(main, "advise", return_value="Mocked balance answer."),
                ):
                    res = self.client.post(
                        "/chat",
                        json={"message": msg, "month": "2026-11", "conversation_id": conv_id},
                    )

                self.assertEqual(res.status_code, 200)
                self.assertEqual(mock_analyzer.call_count, 1)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                body = res.json()
                self.assertIn("dropped", body["response"].lower())
                self.assertIn("₹500", body["response"])
                self.assertIn("already saved", body["response"].lower())
                self.assertIn("Mocked balance answer.", body["response"])
                self.assertEqual(len(get_transactions()), 1)

        # Statement: "I spent 300 on lunch"
        conv_stmt = "conv-td-lunch"
        self._start_transaction_description(conv_stmt)
        lunch_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Lunch",
                    "amount": 300,
                    "type": "expense",
                    "category": "Food",
                    "date": "2026-11-15",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(lunch_payload)) as mock_analyzer:
            res = self.client.post(
                "/chat",
                json={"message": "I spent 300 on lunch", "month": "2026-11", "conversation_id": conv_stmt},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 1)
        self.assertIsNone(main.pending_workflows.get(conv_stmt))
        body = res.json()
        self.assertIn("dropped", body["response"].lower())
        self.assertIn("₹500", body["response"])
        self.assertIn("already saved", body["response"].lower())
        self.assertIn("Lunch", body["response"])
        txs = get_transactions()
        self.assertEqual(len(txs), 2)
        lunch = [t for t in txs if t["description"] == "Lunch"][0]
        self.assertEqual(lunch["amount"], 300.0)

        # Bare amount: "2000"
        conv_amt = "conv-td-2000"
        self._start_transaction_description(conv_amt)
        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called for bare amount"),
        ) as mock_analyzer:
            res = self.client.post(
                "/chat",
                json={"message": "2000", "month": "2026-11", "conversation_id": conv_amt},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 0)
        self.assertIsNone(main.pending_workflows.get(conv_amt))
        body = res.json()
        self.assertIn("dropped", body["response"].lower())
        self.assertIn("₹500", body["response"])
        self.assertIn("already saved", body["response"].lower())
        self.assertIn("₹2,000", body["response"])
        self.assertEqual(len(get_transactions()), 2)

    def test_partial_save_items_stay_after_transaction_description_drop(self) -> None:
        conv_id = "conv-partial-drop"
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
            first = self.client.post(
                "/chat",
                json={
                    "message": "Spent 200 on coffee and 500 on something",
                    "month": "2026-11",
                    "conversation_id": conv_id,
                },
            )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json().get("pending_workflow"), "transaction_description")
        self.assertEqual(len(get_transactions()), 1)

        with (
            patch.object(
                main,
                "run_analyzer",
                return_value=json.dumps({"intent": "question"}),
            ) as mock_analyzer,
            patch.object(main, "advise", return_value="You spent ₹200 on Coffee."),
        ):
            second = self.client.post(
                "/chat",
                json={
                    "message": "how much did I spend?",
                    "month": "2026-11",
                    "conversation_id": conv_id,
                },
            )

        self.assertEqual(second.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 1)
        self.assertIsNone(main.pending_workflows.get(conv_id))
        body = second.json()
        self.assertIn("dropped", body["response"].lower())
        self.assertIn("₹500", body["response"])
        self.assertIn("already saved", body["response"].lower())
        self.assertIn("You spent ₹200 on Coffee.", body["response"])

        txs = get_transactions()
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["description"], "Coffee")
        self.assertEqual(txs[0]["amount"], 200.0)

    def test_unchanged_workflows_do_not_drop_on_question_like_reply(self) -> None:
        # 1. goal_name
        add_goal("Laptop", 50000)
        conv_goal = "conv-unchanged-goal-name"
        dup_goal_payload = {
            "intent": "add_goal",
            "goal": {"name": "Laptop", "target": 60000, "current": 0},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(dup_goal_payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "Create Laptop goal for 60000", "conversation_id": conv_goal},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name_choice")
        r1_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_goal},
        )
        self.assertEqual(r1_choice.status_code, 200)
        self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called for goal_name"),
        ) as mock_analyzer:
            r2 = self.client.post(
                "/chat",
                json={"message": "Gaming Laptop", "conversation_id": conv_goal},
            )
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json().get("pending_workflow"), "goal_name_confirmation")
            r3 = self.client.post(
                "/chat",
                json={"message": "yes", "conversation_id": conv_goal},
            )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 0)
        self.assertIsNone(main.pending_workflows.get(conv_goal))
        self.assertEqual([g["name"] for g in get_goals()], ["Laptop", "Gaming Laptop"])

        # 2. delete_confirmation
        add_transaction(
            {
                "description": "Book",
                "amount": 400,
                "type": "expense",
                "category": "Shopping",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )
        tx_id = get_transactions()[0]["id"]
        conv_del = "conv-unchanged-del"
        del_payload = {"intent": "delete", "transaction_id": tx_id}
        with patch.object(main, "run_analyzer", return_value=json.dumps(del_payload)):
            d1 = self.client.post(
                "/chat",
                json={"message": f"Delete transaction {tx_id}", "conversation_id": conv_del},
            )
        self.assertEqual(d1.json().get("pending_workflow"), "delete_confirmation")

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called for delete_confirmation"),
        ) as mock_analyzer:
            d2 = self.client.post(
                "/chat",
                json={"message": "how much did I spend?", "conversation_id": conv_del},
            )
        self.assertEqual(d2.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 0)
        self.assertEqual(d2.json().get("pending_workflow"), "delete_confirmation")
        self.assertIsNotNone(main.pending_workflows.get(conv_del))
        self.assertEqual(len(get_transactions()), 1)

        # 3. transaction_duplicate
        conv_dup = "conv-unchanged-dup"
        dup_tx_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Book",
                    "amount": 400,
                    "type": "expense",
                    "category": "Shopping",
                    "date": "2026-11-15",
                }
            ],
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(dup_tx_payload)):
            t1 = self.client.post(
                "/chat",
                json={"message": "I spent 400 on Book", "conversation_id": conv_dup},
            )
        self.assertEqual(t1.json().get("pending_workflow"), "transaction_duplicate")

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer should not be called for transaction_duplicate"),
        ) as mock_analyzer:
            t2 = self.client.post(
                "/chat",
                json={"message": "how much did I spend?", "conversation_id": conv_dup},
            )
        self.assertEqual(t2.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 0)
        self.assertEqual(t2.json().get("pending_workflow"), "transaction_duplicate")
        self.assertIsNotNone(main.pending_workflows.get(conv_dup))
        self.assertEqual(len(get_transactions()), 1)


if __name__ == "__main__":
    unittest.main()
