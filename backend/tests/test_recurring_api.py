from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import database.recurring as recurring_module  # noqa: E402
import main  # noqa: E402
from database.operations import get_transactions  # noqa: E402
from database.recurring import add_recurring_rule, ensure_recurring_posted  # noqa: E402


class RecurringApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def _raw_query(self, sql: str, params: tuple = ()) -> list[tuple]:
        db = db_module.get_db()
        try:
            return db.execute(sql, params).fetchall()
        finally:
            db.close()

    def test_post_recurring_201_and_posts_immediately_when_starting_today(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            res = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "monthly",
                },
            )
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertEqual(body["description"], "Netflix")
        self.assertEqual(body["amount"], 999.0)
        self.assertEqual(body["start_date"], "2026-10-01")
        self.assertEqual(body["next_due_date"], "2026-11-01")
        self.assertEqual(body["status"], "active")

        txs = get_transactions()
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["description"], "Netflix")
        self.assertEqual(txs[0]["date"], "2026-10-01")
        self.assertEqual(
            self._raw_query("SELECT rule_id FROM transactions"),
            [(body["id"],)],
        )

    def test_post_recurring_validation_errors_return_400_and_duplicate_returns_409(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            bad_amount = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": -50,
                    "type": "expense",
                    "frequency": "monthly",
                },
            )
            self.assertEqual(bad_amount.status_code, 400)

            bad_freq = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 500,
                    "type": "expense",
                    "frequency": "daily",
                },
            )
            self.assertEqual(bad_freq.status_code, 400)

            empty_desc = self.client.post(
                "/recurring",
                json={
                    "description": "   ",
                    "amount": 500,
                    "type": "expense",
                    "frequency": "monthly",
                },
            )
            self.assertEqual(empty_desc.status_code, 400)

            too_old = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 500,
                    "type": "expense",
                    "frequency": "monthly",
                    "start_date": "2025-09-01",
                },
            )
            self.assertEqual(too_old.status_code, 400)

            first = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 500,
                    "type": "expense",
                    "frequency": "monthly",
                    "start_date": "2026-11-01",
                },
            )
            self.assertEqual(first.status_code, 201)

            dup = self.client.post(
                "/recurring",
                json={
                    "description": "netflix",
                    "amount": 600,
                    "type": "expense",
                    "frequency": "monthly",
                    "start_date": "2026-11-01",
                },
            )
            self.assertEqual(dup.status_code, 409)

    def test_get_recurring_overview_totals_and_paused_exclusion(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Netflix", 999, "expense", "Entertainment", "monthly", "2026-11-01")
            paused_id = add_recurring_rule("Gym", 3000, "expense", "Health", "monthly", "2026-11-01")
            self.client.post(f"/recurring/{paused_id}/pause")

            res = self.client.get("/recurring")

        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(data["items"]), 2)
        totals = data["totals"]
        self.assertEqual(totals["count"], 1)
        self.assertEqual(totals["total_monthly_equivalent"], 999.0)
        self.assertEqual(totals["total_yearly_cost"], 11988.0)
        self.assertEqual(totals["total_remaining_this_year_cost"], 1998.0)
        self.assertFalse(totals["includes_variable_estimate"])

    def test_patch_recurring_changes_rule_only_and_404_on_unknown(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            created = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "category": "Entertainment",
                    "frequency": "monthly",
                    "start_date": "2026-10-01",
                },
            ).json()

            patch_res = self.client.patch(
                f"/recurring/{created['id']}",
                json={"amount": 1199},
            )
            self.assertEqual(patch_res.status_code, 200)
            self.assertEqual(patch_res.json()["amount"], 1199.0)

            txs = get_transactions()
            self.assertEqual(len(txs), 1)
            self.assertEqual(txs[0]["amount"], 999.0)

            missing = self.client.patch("/recurring/99999", json={"amount": 500})
            self.assertEqual(missing.status_code, 404)

    def test_pause_resume_end_delete_lifecycle(self) -> None:
        for action in ("pause", "resume", "end"):
            res = self.client.post(f"/recurring/99999/{action}")
            self.assertEqual(res.status_code, 404)
        self.assertEqual(self.client.delete("/recurring/99999").status_code, 404)

        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            created = self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "frequency": "monthly",
                    "start_date": "2026-10-01",
                },
            ).json()
            rule_id = created["id"]

            self.assertEqual(self.client.post(f"/recurring/{rule_id}/pause").json()["status"], "paused")
            self.assertEqual(self.client.post(f"/recurring/{rule_id}/resume").json()["status"], "active")
            self.assertEqual(self.client.post(f"/recurring/{rule_id}/end").json()["status"], "ended")

            bad_resume = self.client.post(f"/recurring/{rule_id}/resume")
            self.assertEqual(bad_resume.status_code, 400)

            del_res = self.client.delete(f"/recurring/{rule_id}")
            self.assertEqual(del_res.status_code, 200)

            txs = get_transactions()
            self.assertEqual(len(txs), 1)
            self.assertEqual(
                self._raw_query("SELECT rule_id FROM transactions"),
                [(None,)],
            )

    def test_catchup_at_read_time_posts_once_without_duplicates(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Rent", 15000, "expense", "Housing", "monthly", "2026-10-01")

        with patch.object(recurring_module, "today_ist", return_value=date(2026, 12, 1)):
            first = self.client.get("/transactions")
            self.assertEqual(first.status_code, 200)
            self.assertEqual(len(first.json()), 3)

            second = self.client.get("/transactions")
            self.assertEqual(second.status_code, 200)
            self.assertEqual(len(second.json()), 3)

    def test_cheap_early_exit_opens_no_write_transaction_when_nothing_due(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Rent", 15000, "expense", "Housing", "monthly", "2026-11-01")

            real_get_db = recurring_module.get_db
            executed_sql: list[str] = []

            class SpyConn:
                def __init__(self, conn):
                    self._conn = conn

                def execute(self, sql, *args, **kwargs):
                    executed_sql.append(sql.strip())
                    return self._conn.execute(sql, *args, **kwargs)

                def __getattr__(self, name):
                    return getattr(self._conn, name)

            with (
                patch.object(recurring_module, "get_db", side_effect=lambda: SpyConn(real_get_db())),
                patch.object(
                    recurring_module,
                    "materialize_due_recurring",
                    side_effect=AssertionError("should not materialize"),
                ),
            ):
                count = ensure_recurring_posted(today=date(2026, 10, 1))

            self.assertEqual(count, 0)
            self.assertFalse(any("BEGIN IMMEDIATE" in sql for sql in executed_sql))

    def test_catchup_failure_does_not_break_endpoint(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Rent", 15000, "expense", "Housing", "monthly", "2026-10-01")

        with (
            patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)),
            patch.object(
                recurring_module,
                "materialize_due_recurring",
                side_effect=RuntimeError("boom"),
            ),
        ):
            res = self.client.get("/transactions")

        self.assertEqual(res.status_code, 200)

    def test_chat_recurring_intent_three_active_rules_no_llm(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Netflix", 999, "expense", "Entertainment", "monthly", "2026-11-05")
            add_recurring_rule("Gym", 3000, "expense", "Health", "monthly", "2026-11-01")
            add_recurring_rule("iCloud", 75, "expense", "Utilities", "monthly", "2026-11-10")

            analyzer_json = json.dumps({"intent": "recurring"})
            with (
                patch.object(main, "run_analyzer", return_value=analyzer_json),
                patch.object(main, "advise", side_effect=AssertionError("LLM advisor called")),
            ):
                res = self.client.post("/chat", json={"message": "What are my recurring bills?"})

        self.assertEqual(res.status_code, 200)
        expected = (
            "You have 3 recurring expenses.\n"
            "• Netflix: ₹999 monthly (₹11,988 a year). Next due 5 Nov 2026.\n"
            "• Gym: ₹3,000 monthly (₹36,000 a year). Next due 1 Nov 2026.\n"
            "• iCloud: ₹75 monthly (₹900 a year). Next due 10 Nov 2026.\n"
            "Monthly total: ₹4,074. Yearly total: ₹48,888. Still to pay this year: ₹8,148."
        )
        self.assertEqual(res.json()["response"], expected)

    def test_chat_recurring_intent_weekly_paused_income_saving_and_empty(self) -> None:
        analyzer_json = json.dumps({"intent": "recurring"})
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            with (
                patch.object(main, "run_analyzer", return_value=analyzer_json),
                patch.object(main, "advise", side_effect=AssertionError("LLM advisor called")),
            ):
                empty_res = self.client.post("/chat", json={"message": "recurring?"})

        self.assertEqual(empty_res.status_code, 200)
        self.assertEqual(
            empty_res.json()["response"],
            "You have no recurring payments set up yet. "
            "Tell me something like: I pay 999 for Netflix every month.",
        )

        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Milk", 500, "expense", "Food", "weekly", "2026-12-01")
            paused_id = add_recurring_rule("Club", 1000, "expense", "Leisure", "monthly", "2026-11-01")
            self.client.post(f"/recurring/{paused_id}/pause")
            add_recurring_rule("Salary", 50000, "income", "Salary", "monthly", "2026-11-01")
            add_recurring_rule("SIP", 5000, "saving", "Investment", "monthly", "2026-11-05")

            with (
                patch.object(main, "run_analyzer", return_value=analyzer_json),
                patch.object(main, "advise", side_effect=AssertionError("LLM advisor called")),
            ):
                res = self.client.post("/chat", json={"message": "show recurring"})

        self.assertEqual(res.status_code, 200)
        expected = (
            "You have 1 recurring expense.\n"
            "• Milk: ₹500 weekly (about ₹2,166.67 a month, ₹26,000 a year). Next due 1 Dec 2026.\n"
            "Monthly total: ₹2,166.67. Yearly total: ₹26,000. Still to pay this year: ₹2,500.\n\n"
            "Recurring income:\n"
            "• Salary: ₹50,000 monthly (₹600,000 a year). Next due 1 Nov 2026.\n"
            "Monthly total: ₹50,000. Yearly total: ₹600,000.\n\n"
            "Recurring savings:\n"
            "• SIP: ₹5,000 monthly (₹60,000 a year). Next due 5 Nov 2026.\n"
            "Monthly total: ₹5,000. Yearly total: ₹60,000.\n\n"
            "Paused (not counted):\n"
            "• Club: ₹1,000 monthly (₹12,000 a year)"
        )
        self.assertEqual(res.json()["response"], expected)

    def test_reset_clears_recurring_rules_via_api(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            self.client.post(
                "/recurring",
                json={
                    "description": "Netflix",
                    "amount": 999,
                    "type": "expense",
                    "frequency": "monthly",
                    "start_date": "2026-11-01",
                },
            )
            self.assertEqual(len(self.client.get("/recurring").json()["items"]), 1)

            reset_res = self.client.post("/reset")
            self.assertEqual(reset_res.status_code, 200)
            self.assertEqual(self.client.get("/recurring").json()["items"], [])

    def test_parallel_get_transactions_posts_due_rule_once(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 10, 1)):
            add_recurring_rule("Rent", 15000, "expense", "Housing", "monthly", "2026-10-01")

        def call_get():
            return self.client.get("/transactions").status_code

        with patch.object(recurring_module, "today_ist", return_value=date(2026, 12, 1)):
            with ThreadPoolExecutor(max_workers=20) as pool:
                statuses = list(pool.map(lambda _: call_get(), range(20)))

        self.assertEqual(statuses, [200] * 20)
        txs = get_transactions()
        self.assertEqual(len(txs), 3)


if __name__ == "__main__":
    unittest.main()
