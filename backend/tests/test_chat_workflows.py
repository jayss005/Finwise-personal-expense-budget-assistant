from __future__ import annotations

import os
import sqlite3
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
from database.operations import (  # noqa: E402
    add_budget,
    add_goal,
    add_transaction,
    get_budgets,
    get_goals,
    get_transactions,
)
from money_parser import (  # noqa: E402
    is_price_or_bare_amount_message,
    parse_money_amount,
)
from pending_workflows import PendingWorkflow  # noqa: E402


class MoneyParserTests(unittest.TestCase):
    def test_parses_required_valid_formats(self) -> None:
        self.assertEqual(parse_money_amount("150000"), 150000.0)
        self.assertNotEqual(parse_money_amount("150000"), 1500.0)
        self.assertEqual(parse_money_amount("₹150000"), 150000.0)
        self.assertEqual(parse_money_amount("₹1,50,000"), 150000.0)
        self.assertEqual(parse_money_amount("1.5 lakh"), 150000.0)
        self.assertEqual(parse_money_amount("1 lakh 50 thousand"), 150000.0)
        self.assertEqual(
            parse_money_amount("The price of the laptop is 150000."),
            150000.0,
        )
        self.assertEqual(parse_money_amount("it costs ₹1,50,000"), 150000.0)

    def test_rejects_zero_negative_malformed_and_ambiguous_values(self) -> None:
        invalid_inputs = [
            "",
            "0",
            "₹0",
            "0 lakh",
            "-150000",
            "₹-1500",
            "-1.5 lakh",
            "1,50",
            "150,00",
            "1..5 lakh",
            "1.2.3",
            "nan",
            "inf",
            "1e500",
            "100000 or 150000",
            "100000 - 150000",
            "between 1 lakh and 2 lakh",
            "1 lakh 2 lakh",
            "50 thousand 1 lakh",
            "laptop",
            "50%",
            "2026-12-02",
        ]
        for raw in invalid_inputs:
            with self.subTest(raw=raw):
                self.assertIsNone(parse_money_amount(raw))

    def test_write_intent_classifier(self) -> None:
        self.assertTrue(is_price_or_bare_amount_message("150000"))
        self.assertTrue(is_price_or_bare_amount_message("₹1,50,000"))
        self.assertTrue(is_price_or_bare_amount_message("the price is 150000"))
        self.assertTrue(is_price_or_bare_amount_message("the price of the laptop is 150000"))
        self.assertTrue(is_price_or_bare_amount_message("it costs 1.5 lakh"))

        self.assertFalse(is_price_or_bare_amount_message("I spent ₹500 on food"))
        self.assertFalse(is_price_or_bare_amount_message("record ₹50,000 salary."))
        self.assertFalse(is_price_or_bare_amount_message("₹50,000 income"))
        self.assertFalse(
            is_price_or_bare_amount_message("Can I afford a ₹1,50,000 laptop?")
        )


class ChatWorkflowTests(unittest.TestCase):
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

    def _seed_november_finances(self) -> None:
        add_transaction(
            {
                "description": "Salary",
                "amount": 200000,
                "type": "income",
                "category": "Income",
                "frequency": "recurring",
                "date": "2026-11-01",
            }
        )
        add_transaction(
            {
                "description": "Rent",
                "amount": 30000,
                "type": "expense",
                "category": "Housing",
                "frequency": "recurring",
                "date": "2026-11-05",
            }
        )
        add_transaction(
            {
                "description": "Emergency fund",
                "amount": 25000,
                "type": "saving",
                "category": "Savings",
                "frequency": "one_time",
                "date": "2026-11-10",
            }
        )
        add_budget("Housing", 35000)
        add_goal("Laptop", 150000, current=25000, deadline="2027-01-01")

    def test_affordability_without_amount_saves_pending_workflow_and_asks_for_price(self) -> None:
        self._seed_november_finances()
        conv_id = "conv-afford-001"

        with patch.object(
            main,
            "run_analyzer",
            return_value='{"intent": "affordability", "amount": null}',
        ):
            res = self.client.post(
                "/chat",
                json={
                    "message": "Tell me if I can afford a laptop. Display my budget and savings as well.",
                    "month": "2026-11",
                    "conversation_id": conv_id,
                },
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["conversation_id"], conv_id)
        self.assertTrue(body.get("awaiting_affordability_amount"))
        self.assertEqual(body.get("pending_workflow"), "affordability_amount")
        self.assertIn("price", body["response"].lower())
        self.assertIn("laptop", body["response"].lower())

        workflow = main.pending_workflows.get(conv_id)
        self.assertIsNotNone(workflow)
        assert workflow is not None
        self.assertEqual(workflow.kind, "affordability_amount")
        self.assertEqual(workflow.month, "2026-11")
        self.assertEqual(workflow.slots.get("item"), "laptop")
        self.assertEqual(workflow.slots.get("requested_context"), ["budget", "savings"])
        self.assertEqual(workflow.missing_fields, ["amount"])

        # Pending workflows must never be persisted to SQLite.
        conn = sqlite3.connect(self.db_path)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()
        self.assertEqual(
            tables - {"sqlite_sequence"},
            {"transactions", "budgets", "goals", "conversations", "chat_messages", "recurring_rules"},
        )

    def test_price_followup_completes_affordability_and_adds_zero_transactions(self) -> None:
        self._seed_november_finances()
        initial_count = len(get_transactions())
        conv_id = "conv-afford-002"

        with patch.object(
            main,
            "run_analyzer",
            return_value='{"intent": "affordability", "amount": null}',
        ):
            first = self.client.post(
                "/chat",
                json={
                    "message": "Tell me if I can afford a laptop. Display my budget and savings as well.",
                    "month": "2026-11",
                    "conversation_id": conv_id,
                },
            )
        self.assertEqual(first.status_code, 200)

        def fail_if_called(*_args, **_kwargs):
            raise AssertionError("run_analyzer must not be called for pending follow-up")

        captured_plan = {}

        def fake_advise(_message, plan):
            captured_plan.update(plan)
            return "Yes, you can afford the laptop."

        with (
            patch.object(main, "run_analyzer", side_effect=fail_if_called),
            patch.object(main, "advise", side_effect=fake_advise),
        ):
            second = self.client.post(
                "/chat",
                json={
                    "message": "The price of the laptop is 150000.",
                    "conversation_id": conv_id,
                },
            )

        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertEqual(body["conversation_id"], conv_id)
        calc = body["calculation"]
        self.assertEqual(calc["purchase_amount"], 150000.0)
        self.assertEqual(calc["current_remaining"], 145000.0)
        self.assertEqual(calc["remaining_after_purchase"], -5000.0)
        self.assertFalse(calc["affordable"])
        self.assertEqual(calc["item"], "laptop")
        self.assertEqual(calc["month"], "2026-11")
        self.assertEqual(calc["savings"], 25000.0)
        self.assertEqual(len(calc["budgets"]), 1)
        self.assertEqual(calc["budget_summary"]["total_budget"], 35000.0)
        self.assertEqual(calc, captured_plan)

        self.assertEqual(len(get_transactions()), initial_count)
        self.assertIsNone(main.pending_workflows.get(conv_id))

    def test_indian_comma_and_lakh_followups_parse_correctly(self) -> None:
        self._seed_november_finances()

        for index, followup in enumerate(["₹1,50,000", "1.5 lakh"], start=1):
            conv_id = f"conv-format-{index:03d}"
            with patch.object(
                main,
                "run_analyzer",
                return_value='{"intent": "affordability", "amount": null}',
            ):
                self.client.post(
                    "/chat",
                    json={
                        "message": "Can I afford a laptop?",
                        "month": "2026-11",
                        "conversation_id": conv_id,
                    },
                )

            with (
                patch.object(
                    main,
                    "run_analyzer",
                    side_effect=AssertionError("analyzer must not run on follow-up"),
                ),
                patch.object(main, "advise", side_effect=RuntimeError("offline")),
            ):
                res = self.client.post(
                    "/chat",
                    json={"message": followup, "conversation_id": conv_id},
                )

            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body["calculation"]["purchase_amount"], 150000.0)
            self.assertIn("₹150,000", body["response"])

    def test_cancel_phrases_clear_pending_workflow_without_write(self) -> None:
        for phrase in ("cancel", "never mind", "start over"):
            conv_id = f"conv-cancel-{phrase.replace(' ', '-')}"
            with patch.object(
                main,
                "run_analyzer",
                return_value='{"intent": "affordability", "amount": null}',
            ):
                self.client.post(
                    "/chat",
                    json={
                        "message": "Can I afford a laptop?",
                        "conversation_id": conv_id,
                    },
                )
            self.assertIsNotNone(main.pending_workflows.get(conv_id))

            with patch.object(
                main,
                "run_analyzer",
                side_effect=AssertionError("analyzer must not run on cancel"),
            ):
                res = self.client.post(
                    "/chat",
                    json={"message": phrase, "conversation_id": conv_id},
                )

            self.assertEqual(res.status_code, 200)
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertEqual(len(get_transactions()), 0)

    def test_bare_price_with_no_workflow_does_not_create_transaction(self) -> None:
        for idx, msg in enumerate(
            [
                "150000",
                "₹1,50,000",
                "the price is 150000",
                "it costs 1.5 lakh",
                "The price of the laptop is 150000.",
            ],
            start=1,
        ):
            with (
                self.subTest(msg=msg),
                patch.object(
                    main,
                    "run_analyzer",
                    side_effect=AssertionError("guard should reject before analyzer"),
                ),
            ):
                res = self.client.post(
                    "/chat",
                    json={
                        "message": msg,
                        "conversation_id": f"conv-bare-{idx:03d}",
                    },
                )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(len(get_transactions()), 0)
                self.assertNotIn("recorded", res.json()["response"].lower())

        # Defense-in-depth: even if analyzer hallucinates add_transaction for a non-write price
        with patch.object(
            main,
            "run_analyzer",
            return_value=(
                '{"intent": "add_transaction", "transactions": '
                '[{"description": null, "amount": 150000, "type": "income"}]}'
            ),
        ):
            res = self.client.post(
                "/chat",
                json={
                    "message": "probably 150000",
                    "conversation_id": "conv-bare-defense",
                },
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(get_transactions()), 0)
        self.assertIsNone(main.pending_workflows.get("conv-bare-defense"))

    def test_explicit_transaction_commands_still_persist(self) -> None:
        with patch.object(
            main,
            "run_analyzer",
            return_value=(
                '{"intent": "add_transaction", "transactions": '
                '[{"description": "Food", "amount": 500, "type": "expense", "category": "Food"}]}'
            ),
        ):
            res1 = self.client.post(
                "/chat",
                json={"message": "I spent ₹500 on food", "conversation_id": "conv-tx-001"},
            )
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.json()["transactions_added"], 1)

        with patch.object(
            main,
            "run_analyzer",
            return_value=(
                '{"intent": "add_transaction", "transactions": '
                '[{"description": null, "amount": 50000, "type": "income", "category": "Income"}]}'
            ),
        ):
            res2 = self.client.post(
                "/chat",
                json={"message": "record ₹50,000 salary.", "conversation_id": "conv-tx-002"},
            )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["transactions_added"], 1)

        txs = get_transactions()
        self.assertEqual(len(txs), 2)
        self.assertEqual(txs[0]["description"], "Salary")

    def test_pending_transaction_description_flow_still_works(self) -> None:
        conv_id = "conv-desc-001"
        with patch.object(
            main,
            "run_analyzer",
            return_value=(
                '{"intent": "add_transaction", "transactions": '
                '[{"description": null, "amount": 50000, "type": "income", "category": null}]}'
            ),
        ):
            first = self.client.post(
                "/chat",
                json={"message": "₹50,000 income", "conversation_id": conv_id},
            )

        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertTrue(first_body.get("awaiting_transaction_description"))
        self.assertIn("source", first_body["response"].lower())
        self.assertEqual(len(get_transactions()), 0)

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer must not run on description follow-up"),
        ):
            second = self.client.post(
                "/chat",
                json={"message": "Salary", "conversation_id": conv_id},
            )

        self.assertEqual(second.status_code, 200)
        second_body = second.json()
        self.assertEqual(second_body["transactions_added"], 1)
        self.assertEqual(second_body["response"], "₹50,000 income has been recorded.")

        txs = get_transactions()
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["description"], "Salary")
        self.assertEqual(txs[0]["amount"], 50000.0)
        self.assertEqual(txs[0]["type"], "income")
        self.assertEqual(txs[0]["category"], "Income")

    def test_expiry_clears_stale_pending_workflow(self) -> None:
        conv_id = "conv-expire-001"
        stale_created_at = datetime.now(timezone.utc) - timedelta(minutes=21)
        main.pending_workflows.save(
            conv_id,
            PendingWorkflow(
                kind="affordability_amount",
                original_message="Can I afford a laptop?",
                month="2026-11",
                slots={"item": "laptop", "requested_context": []},
                missing_fields=["amount"],
                created_at=stale_created_at,
            ),
        )

        self.assertIsNone(main.pending_workflows.get(conv_id))

        res = self.client.post(
            "/chat",
            json={"message": "150000", "conversation_id": conv_id},
        )
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("calculation", res.json())
        self.assertEqual(len(get_transactions()), 0)

    def test_other_workflow_kinds_what_if_budget_goal_and_delete(self) -> None:
        self._seed_november_finances()

        # what_if_amount
        conv_wi = "conv-whatif-001"
        with patch.object(
            main,
            "run_analyzer",
            return_value='{"intent": "what_if", "amount": null}',
        ):
            r1 = self.client.post(
                "/chat",
                json={"message": "What happens if I buy a bike?", "month": "2026-11", "conversation_id": conv_wi},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "what_if_amount")
        with patch.object(main, "advise", side_effect=RuntimeError("offline")):
            r2 = self.client.post("/chat", json={"message": "50000", "conversation_id": conv_wi})
        self.assertEqual(r2.json()["calculation"]["purchase_amount"], 50000.0)

        # budget_amount
        conv_b = "conv-budget-001"
        with patch.object(
            main,
            "run_analyzer",
            return_value='{"intent": "add_budget", "budget": {"category": "Food", "amount": null}}',
        ):
            b1 = self.client.post(
                "/chat",
                json={"message": "Create a food budget", "conversation_id": conv_b},
            )
        self.assertEqual(b1.json().get("pending_workflow"), "budget_amount")
        b2 = self.client.post("/chat", json={"message": "₹10,000", "conversation_id": conv_b})
        self.assertIn("Food", b2.json()["response"])
        self.assertTrue(any(b["category"] == "Food" and b["amount"] == 10000.0 for b in get_budgets()))

        # goal_target
        conv_g = "conv-goal-001"
        with patch.object(
            main,
            "run_analyzer",
            return_value='{"intent": "add_goal", "goal": {"name": "Vacation", "target": null, "current": 0}}',
        ):
            g1 = self.client.post(
                "/chat",
                json={"message": "Create a Vacation goal", "conversation_id": conv_g},
            )
        self.assertEqual(g1.json().get("pending_workflow"), "goal_target")
        g2 = self.client.post("/chat", json={"message": "1.5 lakh", "conversation_id": conv_g})
        self.assertIn("Vacation", g2.json()["response"])
        self.assertTrue(any(g["name"] == "Vacation" and g["target"] == 150000.0 for g in get_goals()))

        # delete_confirmation
        tx_id = get_transactions()[0]["id"]
        conv_d = "conv-delete-001"
        main.pending_workflows.save(
            conv_d,
            PendingWorkflow(
                kind="delete_confirmation",
                original_message=f"Delete transaction {tx_id}",
                slots={"transaction_id": tx_id},
                missing_fields=["confirmation"],
            ),
        )
        d_res = self.client.post("/chat", json={"message": "yes", "conversation_id": conv_d})
        self.assertEqual(d_res.status_code, 200)
        self.assertFalse(any(t["id"] == tx_id for t in get_transactions()))


if __name__ == "__main__":
    unittest.main()
