from __future__ import annotations

import os
import sqlite3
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

import database.db as db_module  # noqa: E402
import database.recurring as recurring_module  # noqa: E402
from database.operations import (  # noqa: E402
    delete_transaction,
    get_transactions,
    reset_all_data,
)
from database.recurring import (  # noqa: E402
    DuplicateRecurringRule,
    add_recurring_rule,
    delete_recurring_rule,
    end_recurring_rule,
    get_recurring_overview,
    get_recurring_rules,
    materialize_due_recurring,
    next_due_after,
    pause_recurring_rule,
    resume_recurring_rule,
    update_recurring_rule,
)


class RecurringRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()

    def tearDown(self) -> None:
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def _raw_query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(db_module.DB)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def test_init_db_twice_is_safe_and_migrates_old_schema_preserving_rows(self) -> None:
        # Calling init_db again on an already-initialized DB is safe.
        db_module.init_db()

        # Build a legacy DB without rule_id on transactions and without recurring_rules.
        legacy_db = os.path.join(self._temp_dir.name, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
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
                installments_paid INTEGER DEFAULT 0,
                goal_id INTEGER
            )
            """
        )
        conn.execute(
            """
            INSERT INTO transactions (description, amount, type, category, frequency, date)
            VALUES ('Legacy Coffee', 150, 'expense', 'Food', 'one_time', '2026-01-10')
            """
        )
        conn.commit()
        conn.close()

        db_module.DB = legacy_db
        db_module.init_db()
        db_module.init_db()

        cols = [row[1] for row in self._raw_query("PRAGMA table_info(transactions)")]
        self.assertIn("rule_id", cols)
        rows = self._raw_query("SELECT description, amount, rule_id FROM transactions")
        self.assertEqual(rows, [("Legacy Coffee", 150.0, None)])

        tables = [
            row[0]
            for row in self._raw_query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='recurring_rules'"
            )
        ]
        self.assertEqual(tables, ["recurring_rules"])

    def test_add_recurring_rule_validation(self) -> None:
        fixed_today = date(2026, 6, 15)
        with patch.object(recurring_module, "today_ist", return_value=fixed_today):
            with self.assertRaises(ValueError):
                add_recurring_rule("", 500, "expense", "Bills", "monthly", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("   ", 500, "expense", "Bills", "monthly", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("x" * 101, 500, "expense", "Bills", "monthly", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("Rent", 0, "expense", "Housing", "monthly", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("Rent", -100, "expense", "Housing", "monthly", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("Rent", 100, "refund", "Housing", "monthly", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("Rent", 100, "expense", "Housing", "daily", "2026-06-01")
            with self.assertRaises(ValueError):
                add_recurring_rule("Rent", 100, "expense", "Housing", "monthly", "2025-06-14")
            with self.assertRaises(ValueError):
                add_recurring_rule(
                    "Rent",
                    100,
                    "expense",
                    "Housing",
                    "monthly",
                    "2026-06-10",
                    end_date="2026-06-09",
                )

    def test_duplicate_active_rule_rejected_and_allowed_after_ended(self) -> None:
        fixed_today = date(2026, 6, 15)
        with patch.object(recurring_module, "today_ist", return_value=fixed_today):
            rule_id = add_recurring_rule(
                "Netflix",
                649,
                "expense",
                "Entertainment",
                "monthly",
                "2026-06-01",
            )
            with self.assertRaises(DuplicateRecurringRule):
                add_recurring_rule(
                    "  netflix  ",
                    799,
                    "expense",
                    "Entertainment",
                    "monthly",
                    "2026-06-05",
                )

            # Different frequency or type is allowed
            add_recurring_rule("Netflix", 649, "expense", "Entertainment", "yearly", "2026-06-01")

            self.assertTrue(end_recurring_rule(rule_id))
            new_id = add_recurring_rule(
                "Netflix",
                799,
                "expense",
                "Entertainment",
                "monthly",
                "2026-07-01",
            )
            self.assertNotEqual(new_id, rule_id)

    def test_next_due_after_date_arithmetic(self) -> None:
        # Monthly non-leap: 31 Jan -> 28 Feb -> 31 Mar (no drift)
        self.assertEqual(next_due_after("2025-01-31", "monthly", 31), "2025-02-28")
        self.assertEqual(next_due_after("2025-02-28", "monthly", 31), "2025-03-31")
        # Monthly leap year: 31 Jan -> 29 Feb -> 31 Mar
        self.assertEqual(next_due_after("2024-01-31", "monthly", 31), "2024-02-29")
        self.assertEqual(next_due_after("2024-02-29", "monthly", 31), "2024-03-31")
        # Dec -> Jan rollover
        self.assertEqual(next_due_after("2025-12-15", "monthly", 15), "2026-01-15")
        # Weekly +7 days
        self.assertEqual(next_due_after("2026-01-29", "weekly", 29), "2026-02-05")
        # Yearly 29 Feb -> 28 Feb next year
        self.assertEqual(next_due_after("2024-02-29", "yearly", 29), "2025-02-28")
        self.assertEqual(next_due_after(date(2027, 2, 28), "yearly", 29), date(2028, 2, 29))

    def test_catchup_idempotency_and_start_date_boundaries(self) -> None:
        fixed_today = date(2026, 6, 15)
        with patch.object(recurring_module, "today_ist", return_value=fixed_today):
            rule_id = add_recurring_rule(
                "Gym",
                1500,
                "expense",
                "Fitness",
                "monthly",
                "2026-03-05",
            )
            future_id = add_recurring_rule(
                "Future Sub",
                300,
                "expense",
                "Subscriptions",
                "monthly",
                "2026-06-20",
            )
            today_id = add_recurring_rule(
                "Today Sub",
                200,
                "expense",
                "Subscriptions",
                "monthly",
                "2026-06-15",
            )

        # Before start_date: Gym posts nothing on 2026-03-04
        # (Use a separate check via future_id on 2026-06-15: future_id posts 0)
        inserted = materialize_due_recurring(today=date(2026, 6, 15))
        # Gym: Mar 5, Apr 5, May 5, Jun 5 (4) + Today Sub: Jun 15 (1) = 5
        self.assertEqual(inserted, 5)
        # Second call is idempotent
        self.assertEqual(materialize_due_recurring(today=date(2026, 6, 15)), 0)

        txs = get_transactions()
        gym_dates = sorted(t["date"] for t in txs if t["description"] == "Gym")
        self.assertEqual(gym_dates, ["2026-03-05", "2026-04-05", "2026-05-05", "2026-06-05"])
        self.assertEqual([t["date"] for t in txs if t["description"] == "Future Sub"], [])
        self.assertEqual([t["date"] for t in txs if t["description"] == "Today Sub"], ["2026-06-15"])

        # Verify rule_id and frequency on posted transactions
        raw_gym = self._raw_query(
            "SELECT frequency, rule_id FROM transactions WHERE description = 'Gym'"
        )
        self.assertEqual(raw_gym, [("recurring", rule_id)] * 4)
        self.assertTrue(any(r["id"] == future_id and r["next_due_date"] == "2026-06-20" for r in get_recurring_rules()))
        self.assertTrue(any(r["id"] == today_id and r["next_due_date"] == "2026-07-15" for r in get_recurring_rules()))

    def test_pause_and_resume_skips_missed_dates(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            rule_id = add_recurring_rule(
                "Music",
                199,
                "expense",
                "Entertainment",
                "monthly",
                "2026-01-10",
            )
        self.assertEqual(materialize_due_recurring(today=date(2026, 1, 15)), 1)
        self.assertTrue(pause_recurring_rule(rule_id))
        self.assertEqual(materialize_due_recurring(today=date(2026, 4, 15)), 0)

        # Resume on 2026-04-15: missed Feb 10, Mar 10, Apr 10 -> next_due_date becomes 2026-05-10
        self.assertTrue(resume_recurring_rule(rule_id, today=date(2026, 4, 15)))
        rule = [r for r in get_recurring_rules() if r["id"] == rule_id][0]
        self.assertEqual(rule["status"], "active")
        self.assertEqual(rule["next_due_date"], "2026-05-10")

        self.assertEqual(materialize_due_recurring(today=date(2026, 5, 10)), 1)
        dates = sorted(t["date"] for t in get_transactions())
        self.assertEqual(dates, ["2026-01-10", "2026-05-10"])

    def test_end_date_stops_posting_and_sets_ended(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            rule_id = add_recurring_rule(
                "Course",
                1000,
                "expense",
                "Education",
                "monthly",
                "2026-01-05",
                end_date="2026-03-05",
            )
        inserted = materialize_due_recurring(today=date(2026, 6, 1))
        self.assertEqual(inserted, 3)
        rule = [r for r in get_recurring_rules() if r["id"] == rule_id][0]
        self.assertEqual(rule["status"], "ended")
        self.assertEqual(materialize_due_recurring(today=date(2026, 12, 1)), 0)

    def test_deleting_posted_transaction_does_not_recreate_it(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            add_recurring_rule(
                "Cloud",
                500,
                "expense",
                "Utilities",
                "monthly",
                "2026-01-05",
            )
        self.assertEqual(materialize_due_recurring(today=date(2026, 2, 10)), 2)
        txs = get_transactions()
        jan_tx = [t for t in txs if t["date"] == "2026-01-05"][0]
        self.assertTrue(delete_transaction(jan_tx["id"]))

        self.assertEqual(materialize_due_recurring(today=date(2026, 2, 10)), 0)
        remaining_dates = [t["date"] for t in get_transactions()]
        self.assertEqual(remaining_dates, ["2026-02-05"])

    def test_cap_60_months_posts_24_then_continues_without_skipping(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2021, 1, 5)):
            rule_id = add_recurring_rule(
                "SIP",
                5000,
                "saving",
                "Investments",
                "monthly",
                "2021-01-05",
            )

        today_60m = date(2026, 1, 5)
        self.assertEqual(materialize_due_recurring(today=today_60m), 24)
        rule_after_1 = [r for r in get_recurring_rules() if r["id"] == rule_id][0]
        self.assertEqual(rule_after_1["next_due_date"], "2023-01-05")
        self.assertEqual(rule_after_1["status"], "active")

        self.assertEqual(materialize_due_recurring(today=today_60m), 24)
        rule_after_2 = [r for r in get_recurring_rules() if r["id"] == rule_id][0]
        self.assertEqual(rule_after_2["next_due_date"], "2025-01-05")

        # Remaining: 2025-01-05 through 2026-01-05 inclusive = 13 months
        self.assertEqual(materialize_due_recurring(today=today_60m), 13)
        self.assertEqual(len(get_transactions()), 61)
        self.assertEqual(materialize_due_recurring(today=today_60m), 0)

    def test_variable_rule_never_posts(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            add_recurring_rule(
                "Electricity",
                2000,
                "expense",
                "Utilities",
                "monthly",
                "2026-01-05",
                is_variable=True,
            )
        self.assertEqual(materialize_due_recurring(today=date(2026, 6, 1)), 0)
        self.assertEqual(get_transactions(), [])

    def test_update_recurring_rule_only_affects_future_postings(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            rule_id = add_recurring_rule(
                "Internet",
                999,
                "expense",
                "Utilities",
                "monthly",
                "2026-01-05",
            )
        self.assertEqual(materialize_due_recurring(today=date(2026, 1, 10)), 1)
        self.assertTrue(update_recurring_rule(rule_id, amount=1199))
        self.assertEqual(materialize_due_recurring(today=date(2026, 2, 10)), 1)

        by_date = {t["date"]: t["amount"] for t in get_transactions()}
        self.assertEqual(by_date, {"2026-01-05": 999.0, "2026-02-05": 1199.0})

    def test_delete_recurring_rule_keeps_transactions_with_null_rule_id(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            rule_id = add_recurring_rule(
                "Water",
                400,
                "expense",
                "Utilities",
                "monthly",
                "2026-01-05",
            )
        self.assertEqual(materialize_due_recurring(today=date(2026, 2, 10)), 2)
        self.assertTrue(delete_recurring_rule(rule_id))
        self.assertEqual(get_recurring_rules(), [])
        rows = self._raw_query("SELECT description, rule_id FROM transactions ORDER BY date ASC")
        self.assertEqual(rows, [("Water", None), ("Water", None)])

    def test_reset_all_data_removes_recurring_rules(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            add_recurring_rule(
                "Phone",
                500,
                "expense",
                "Utilities",
                "monthly",
                "2026-01-05",
            )
        materialize_due_recurring(today=date(2026, 2, 10))
        reset_all_data()
        self.assertEqual(get_recurring_rules(), [])
        self.assertEqual(get_transactions(), [])

    def test_concurrency_20_threads_materialize_no_duplicates_no_lock_errors(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            add_recurring_rule("Rent", 20000, "expense", "Housing", "monthly", "2026-01-01")
            add_recurring_rule("Salary", 80000, "income", "Salary", "monthly", "2026-01-01")

        target_today = date(2026, 3, 15)
        with ThreadPoolExecutor(max_workers=20) as executor:
            counts = list(
                executor.map(lambda _: materialize_due_recurring(today=target_today), range(20))
            )

        self.assertEqual(sum(counts), 6)
        self.assertEqual(len(get_transactions()), 6)

    def test_get_recurring_overview_calculations_and_separation(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            # Weekly: 100/wk -> monthly = 433.33, yearly = 5200.0
            add_recurring_rule("Groceries", 100, "expense", "Food", "weekly", "2026-12-01")
            # Monthly with end_date in Nov: 1000/mo -> monthly = 1000, yearly = 12000
            # From 2026-10-01 to 2026-11-15: Oct 1, Nov 1 -> 2 occurrences = 2000
            add_recurring_rule(
                "Loan",
                1000,
                "expense",
                "Debt",
                "monthly",
                "2026-10-01",
                end_date="2026-11-15",
            )
            # Yearly: 1200/yr -> monthly = 100, yearly = 1200
            add_recurring_rule("Prime", 1200, "expense", "Shopping", "yearly", "2026-12-15")
            # Income: 50000/mo (must stay separate from expense totals)
            add_recurring_rule("Salary", 50000, "income", "Salary", "monthly", "2026-11-01")
            # Ended rule (must be excluded)
            ended_id = add_recurring_rule("Old", 999, "expense", "Other", "monthly", "2026-01-01")
            end_recurring_rule(ended_id)

        overview = get_recurring_overview(today=date(2026, 10, 1))
        items_by_desc = {item["description"]: item for item in overview["items"]}
        self.assertNotIn("Old", items_by_desc)

        self.assertEqual(items_by_desc["Groceries"]["monthly_equivalent"], 433.33)
        self.assertEqual(items_by_desc["Groceries"]["yearly_cost"], 5200.0)
        # Weekly from 2026-12-01 through 2026-12-31: Dec 1, 8, 15, 22, 29 -> 5 * 100 = 500
        self.assertEqual(items_by_desc["Groceries"]["remaining_this_year_cost"], 500.0)

        self.assertEqual(items_by_desc["Loan"]["monthly_equivalent"], 1000.0)
        self.assertEqual(items_by_desc["Loan"]["yearly_cost"], 12000.0)
        self.assertEqual(items_by_desc["Loan"]["remaining_this_year_cost"], 2000.0)

        self.assertEqual(items_by_desc["Prime"]["monthly_equivalent"], 100.0)
        self.assertEqual(items_by_desc["Prime"]["yearly_cost"], 1200.0)
        self.assertEqual(items_by_desc["Prime"]["remaining_this_year_cost"], 1200.0)

        totals = overview["totals"]
        self.assertEqual(totals["count"], 3)
        self.assertEqual(totals["total_monthly_equivalent"], 1533.33)
        self.assertEqual(totals["total_yearly_cost"], 18400.0)
        self.assertEqual(totals["total_remaining_this_year_cost"], 3700.0)
        self.assertFalse(totals["includes_variable_estimate"])

        self.assertEqual(totals["income"]["count"], 1)
        self.assertEqual(totals["income"]["total_monthly_equivalent"], 50000.0)
        self.assertEqual(totals["income"]["total_yearly_cost"], 600000.0)
        # Nov 1 and Dec 1 -> 100000.0
        self.assertEqual(totals["income"]["total_remaining_this_year_cost"], 100000.0)
        self.assertEqual(totals["saving"]["count"], 0)

    def test_get_recurring_overview_excludes_paused_from_totals_and_tracks_variable(self) -> None:
        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            add_recurring_rule("Netflix", 500, "expense", "Entertainment", "monthly", "2026-11-01")
            paused_id = add_recurring_rule(
                "Electricity",
                2000,
                "expense",
                "Utilities",
                "monthly",
                "2026-11-01",
                is_variable=True,
            )
            pause_recurring_rule(paused_id)

        overview = get_recurring_overview(today=date(2026, 10, 1))
        items_by_desc = {item["description"]: item for item in overview["items"]}
        self.assertIn("Netflix", items_by_desc)
        self.assertIn("Electricity", items_by_desc)
        self.assertEqual(items_by_desc["Electricity"]["status"], "paused")

        totals = overview["totals"]
        self.assertEqual(totals["count"], 1)
        self.assertEqual(totals["total_monthly_equivalent"], 500.0)
        self.assertEqual(totals["total_yearly_cost"], 6000.0)
        self.assertEqual(totals["total_remaining_this_year_cost"], 1000.0)
        self.assertFalse(totals["includes_variable_estimate"])

        with patch.object(recurring_module, "today_ist", return_value=date(2026, 1, 1)):
            add_recurring_rule(
                "Water",
                300,
                "expense",
                "Utilities",
                "monthly",
                "2026-11-01",
                is_variable=True,
            )

        overview_with_var = get_recurring_overview(today=date(2026, 10, 1))
        self.assertTrue(overview_with_var["totals"]["includes_variable_estimate"])


if __name__ == "__main__":
    unittest.main()
