from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import agents.planner as planner_module  # noqa: E402
import csv_importer  # noqa: E402
import database.db as db_module  # noqa: E402
import database.operations as ops_module  # noqa: E402
import main  # noqa: E402
from database.operations import (  # noqa: E402
    add_transaction,
    get_available_months,
    get_financial_summary,
    get_goals,
    get_transactions,
)

try:
    import date_utils
except ImportError:
    date_utils = None


FIXED_TODAY = date(2026, 12, 10)


class _PatchTodayMixin:
    def _patch_today(self, target_date: date = FIXED_TODAY):
        patches = []
        if date_utils is not None and hasattr(date_utils, "today_ist"):
            patches.append(patch.object(date_utils, "today_ist", return_value=target_date))
        for mod in (main, ops_module, planner_module, csv_importer):
            if hasattr(mod, "today_ist"):
                patches.append(patch.object(mod, "today_ist", return_value=target_date))
        return _MultiPatch(patches)


class _MultiPatch:
    def __init__(self, patches):
        self._patches = patches

    def __enter__(self):
        for p in self._patches:
            p.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        for p in reversed(self._patches):
            p.__exit__(exc_type, exc_val, exc_tb)


class TodayIstTests(unittest.TestCase, _PatchTodayMixin):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()

    def tearDown(self) -> None:
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def test_today_ist_uses_utc_plus_0530(self) -> None:
        self.assertIsNotNone(date_utils, "date_utils module must exist")
        self.assertTrue(hasattr(date_utils, "today_ist"), "today_ist helper must exist")

        ist = timezone(timedelta(hours=5, minutes=30))

        class _FakeDatetimeAfterMidnightIST(datetime):
            @classmethod
            def now(cls, tz=None):
                utc_dt = datetime(2026, 12, 10, 20, 0, 0, tzinfo=timezone.utc)
                return utc_dt.astimezone(tz) if tz else utc_dt.replace(tzinfo=None)

        with patch.object(date_utils, "datetime", _FakeDatetimeAfterMidnightIST):
            self.assertEqual(date_utils.today_ist(), date(2026, 12, 11))

        class _FakeDatetimeBeforeMidnightIST(datetime):
            @classmethod
            def now(cls, tz=None):
                utc_dt = datetime(2026, 12, 10, 18, 0, 0, tzinfo=timezone.utc)
                return utc_dt.astimezone(tz) if tz else utc_dt.replace(tzinfo=None)

        with patch.object(date_utils, "datetime", _FakeDatetimeBeforeMidnightIST):
            self.assertEqual(date_utils.today_ist(), date(2026, 12, 10))
            self.assertEqual(
                datetime(2026, 12, 10, 20, 0, 0, tzinfo=timezone.utc).astimezone(ist).date(),
                date(2026, 12, 11),
            )

    def test_current_month_defaults_use_today_ist(self) -> None:
        self.assertTrue(hasattr(ops_module, "today_ist"), "operations must use today_ist")
        self.assertTrue(hasattr(planner_module, "today_ist"), "planner must use today_ist")

        add_transaction(
            {
                "description": "March Salary",
                "amount": 50000,
                "type": "income",
                "category": "Income",
                "frequency": "one_time",
                "date": "2025-03-05",
            }
        )

        with self._patch_today(date(2025, 3, 15)):
            months = get_available_months()
            self.assertEqual(months[0], "2025-03")
            summary = get_financial_summary()
            self.assertEqual(summary["income"], 50000.0)
            plan = planner_module.calculate_plan("analyze")
            self.assertEqual(plan["income"], 50000.0)


class ChatTransactionDateTests(unittest.TestCase, _PatchTodayMixin):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()
        main.pending_workflows.clear_all()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        main.pending_workflows.clear_all()
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def test_valid_dates_and_today_yesterday_strings(self) -> None:
        cases = [
            (None, "2026-12-10", "Missing date"),
            ("today", "2026-12-10", "Today string"),
            ("yesterday", "2026-12-09", "Yesterday string"),
            ("2025-12-10", "2025-12-10", "Exactly 365 days old"),
            ("08-12-2026", "2026-12-08", "DD-MM-YYYY"),
            ("07/12/2026", "2026-12-07", "DD/MM/YYYY"),
        ]
        with self._patch_today(FIXED_TODAY):
            for idx, (raw_date, expected_date, desc) in enumerate(cases):
                payload = {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": f"{desc} {idx}",
                            "amount": 100 + idx,
                            "type": "expense",
                            "category": "Food",
                            "frequency": "one_time",
                            "date": raw_date,
                        }
                    ],
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    res = self.client.post(
                        "/chat",
                        json={"message": f"spent {100 + idx} on {desc}", "conversation_id": f"conv-valid-{idx}"},
                    )
                self.assertEqual(res.status_code, 200, msg=desc)
                body = res.json()
                self.assertIsNone(body.get("pending_workflow"), msg=desc)

            txs = get_transactions()
            self.assertEqual(len(txs), len(cases))
            by_desc = {t["description"]: t["date"] for t in txs}
            for idx, (_, expected_date, desc) in enumerate(cases):
                self.assertEqual(by_desc[f"{desc} {idx}"], expected_date)

    def test_invalid_date_starts_pending_workflow_and_validates_replies(self) -> None:
        invalid_inputs = [
            "2026-12-11",  # future
            "2025-12-09",  # 366 days old
            "2026-02-30",  # not a real date
            "next friday",  # unparseable
        ]
        with self._patch_today(FIXED_TODAY):
            for idx, bad_date in enumerate(invalid_inputs):
                conv_id = f"conv-bad-date-{idx}"
                payload = {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": "Lunch",
                            "amount": 250,
                            "type": "expense",
                            "category": "Food",
                            "frequency": "one_time",
                            "date": bad_date,
                        }
                    ],
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    first = self.client.post(
                        "/chat",
                        json={"message": f"spent 250 on lunch on {bad_date}", "conversation_id": conv_id},
                    )
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.json().get("pending_workflow"), "transaction_date", msg=bad_date)
                self.assertEqual(len(get_transactions()), 0)

                # Bad reply should re-ask
                reask = self.client.post(
                    "/chat",
                    json={"message": "2099-01-01", "conversation_id": conv_id},
                )
                self.assertEqual(reask.status_code, 200)
                self.assertEqual(reask.json().get("pending_workflow"), "transaction_date")
                self.assertEqual(len(get_transactions()), 0)

                # Cancel clears without saving
                cancel = self.client.post(
                    "/chat",
                    json={"message": "cancel", "conversation_id": conv_id},
                )
                self.assertEqual(cancel.status_code, 200)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                self.assertEqual(len(get_transactions()), 0)

            # Valid reply formats
            valid_replies = [
                ("2026-12-09", "2026-12-09"),
                ("08-12-2026", "2026-12-08"),
                ("07/12/2026", "2026-12-07"),
                ("today", "2026-12-10"),
                ("yesterday", "2026-12-09"),
            ]
            for idx, (reply_text, expected_date) in enumerate(valid_replies):
                conv_id = f"conv-reply-{idx}"
                payload = {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": f"Snack {idx}",
                            "amount": 100 + idx,
                            "type": "expense",
                            "category": "Food",
                            "frequency": "one_time",
                            "date": "2099-01-01",
                        }
                    ],
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    first = self.client.post(
                        "/chat",
                        json={"message": "spent 100 on snack", "conversation_id": conv_id},
                    )
                self.assertEqual(first.json().get("pending_workflow"), "transaction_date")

                second = self.client.post(
                    "/chat",
                    json={"message": reply_text, "conversation_id": conv_id},
                )
                self.assertEqual(second.status_code, 200)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                saved = [t for t in get_transactions() if t["description"] == f"Snack {idx}"]
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["date"], expected_date)

    def test_transaction_date_workflow_drops_on_new_request(self) -> None:
        conv_id = "conv-drop-date"
        bad_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Dinner",
                    "amount": 400,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": "2099-01-01",
                }
            ],
        }
        new_payload = {"intent": "question", "question": "what is my balance?"}
        with self._patch_today(FIXED_TODAY):
            with patch.object(main, "run_analyzer", return_value=json.dumps(bad_payload)):
                first = self.client.post(
                    "/chat",
                    json={"message": "spent 400 on dinner in 2099", "conversation_id": conv_id},
                )
            self.assertEqual(first.json().get("pending_workflow"), "transaction_date")

            with patch.object(main, "run_analyzer", return_value=json.dumps(new_payload)):
                second = self.client.post(
                    "/chat",
                    json={"message": "what is my balance?", "conversation_id": conv_id},
                )
            self.assertEqual(second.status_code, 200)
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertIn("dropped", second.json()["response"].lower())
            self.assertIn("Dinner", second.json()["response"])
            self.assertEqual(len(get_transactions()), 0)

    def test_multi_transaction_saves_valid_and_chains_date_desc_and_duplicate(self) -> None:
        conv_id = "conv-multi-date"
        payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Coffee",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": "2026-12-10",
                },
                {
                    "description": "",
                    "amount": 200,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": "2099-01-01",
                },
                {
                    "description": "Tea",
                    "amount": 50,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": "2026-12-10",
                },
            ],
        }
        with self._patch_today(FIXED_TODAY):
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                first = self.client.post(
                    "/chat",
                    json={"message": "coffee 200, 200 in 2099, tea 50", "conversation_id": conv_id},
                )
            self.assertEqual(first.status_code, 200)
            first_body = first.json()
            # Valid ones saved immediately and reported
            self.assertIn("Coffee", first_body["response"])
            self.assertIn("Tea", first_body["response"])
            self.assertEqual(len(get_transactions()), 2)
            self.assertEqual(first_body.get("pending_workflow"), "transaction_date")

            # Provide valid date matching Coffee's date -> should now ask for missing description
            second = self.client.post(
                "/chat",
                json={"message": "today", "conversation_id": conv_id},
            )
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.json().get("pending_workflow"), "transaction_description")
            self.assertEqual(len(get_transactions()), 2)

            # Provide description "Coffee" -> matches existing Coffee 200 on 2026-12-10 -> duplicate confirmation
            third = self.client.post(
                "/chat",
                json={"message": "Coffee", "conversation_id": conv_id},
            )
            self.assertEqual(third.status_code, 200)
            self.assertEqual(third.json().get("pending_workflow"), "transaction_duplicate")
            self.assertEqual(len(get_transactions()), 2)

            # Confirm duplicate -> saves 3rd transaction
            fourth = self.client.post(
                "/chat",
                json={"message": "yes", "conversation_id": conv_id},
            )
            self.assertEqual(fourth.status_code, 200)
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertEqual(len(get_transactions()), 3)

    def test_chat_update_transaction_date_valid_and_invalid(self) -> None:
        add_transaction(
            {
                "description": "Book",
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-12-05",
            }
        )
        tx_id = get_transactions()[0]["id"]

        with self._patch_today(FIXED_TODAY):
            # Bad update: future date
            bad_payload = {
                "intent": "update",
                "transaction_id": tx_id,
                "update": {"date": "2026-12-11"},
            }
            with patch.object(main, "run_analyzer", return_value=json.dumps(bad_payload)):
                res = self.client.post(
                    "/chat",
                    json={"message": f"update transaction {tx_id} date to 2026-12-11", "conversation_id": "conv-upd-1"},
                )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(get_transactions()[0]["date"], "2026-12-05")
            self.assertNotIn("updated", res.json()["response"].lower())

            # Bad update: > 365 days old
            old_payload = {
                "intent": "update",
                "transaction_id": tx_id,
                "update": {"date": "2025-12-09"},
            }
            with patch.object(main, "run_analyzer", return_value=json.dumps(old_payload)):
                res_old = self.client.post(
                    "/chat",
                    json={"message": f"update transaction {tx_id} date to 2025-12-09", "conversation_id": "conv-upd-2"},
                )
            self.assertEqual(res_old.status_code, 200)
            self.assertEqual(get_transactions()[0]["date"], "2026-12-05")

            # Even a valid date like "yesterday" is rejected in chat update
            good_payload = {
                "intent": "update",
                "transaction_id": tx_id,
                "update": {"date": "yesterday"},
            }
            with patch.object(main, "run_analyzer", return_value=json.dumps(good_payload)):
                res_good = self.client.post(
                    "/chat",
                    json={"message": f"update transaction {tx_id} date to yesterday", "conversation_id": "conv-upd-3"},
                )
            self.assertEqual(res_good.status_code, 200)
            self.assertEqual(
                res_good.json()["response"],
                "Changing a transaction's date from chat isn't supported yet. Please resend the update without the date.",
            )
            self.assertIsNone(res_good.json().get("pending_workflow"))
            self.assertIsNone(main.pending_workflows.get("conv-upd-3"))
            self.assertEqual(get_transactions()[0]["date"], "2026-12-05")

    def test_chat_update_with_date_leaves_transaction_untouched(self) -> None:
        add_transaction(
            {
                "description": "Book",
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-12-05",
            }
        )
        tx_id = get_transactions()[0]["id"]
        payload = {
            "intent": "update",
            "transaction_id": tx_id,
            "update": {"date": "2026-12-09"},
        }
        with self._patch_today(FIXED_TODAY):
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                res = self.client.post(
                    "/chat",
                    json={"message": f"update transaction {tx_id} date to 2026-12-09", "conversation_id": "conv-upd-date-only"},
                )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "Changing a transaction's date from chat isn't supported yet. Please resend the update without the date.",
        )
        self.assertIsNone(res.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get("conv-upd-date-only"))
        tx = get_transactions()[0]
        self.assertEqual(tx["date"], "2026-12-05")
        self.assertEqual(tx["amount"], 500.0)

    def test_chat_update_mixed_amount_and_date_changes_nothing(self) -> None:
        add_transaction(
            {
                "description": "Book",
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-12-05",
            }
        )
        tx_id = get_transactions()[0]["id"]
        payload = {
            "intent": "update",
            "transaction_id": tx_id,
            "update": {"amount": 300, "date": "2026-12-01"},
        }
        with self._patch_today(FIXED_TODAY):
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                res = self.client.post(
                    "/chat",
                    json={"message": f"update transaction {tx_id} from 2026-12-01 to 300", "conversation_id": "conv-upd-mixed"},
                )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "Changing a transaction's date from chat isn't supported yet. Please resend the update without the date.",
        )
        self.assertIsNone(res.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get("conv-upd-mixed"))
        tx = get_transactions()[0]
        self.assertEqual(tx["amount"], 500.0)
        self.assertEqual(tx["date"], "2026-12-05")

    def test_chat_update_amount_only_still_works(self) -> None:
        add_transaction(
            {
                "description": "Book",
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-12-05",
            }
        )
        tx_id = get_transactions()[0]["id"]
        payload = {
            "intent": "update",
            "transaction_id": tx_id,
            "update": {"amount": 750},
        }
        with self._patch_today(FIXED_TODAY):
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                res = self.client.post(
                    "/chat",
                    json={"message": f"update transaction {tx_id} amount to 750", "conversation_id": "conv-upd-amt"},
                )
        self.assertEqual(res.status_code, 200)
        tx = get_transactions()[0]
        self.assertEqual(tx["amount"], 750.0)
        self.assertEqual(tx["date"], "2026-12-05")

    def test_rest_put_valid_date_still_works(self) -> None:
        add_transaction(
            {
                "description": "Book",
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-12-05",
            }
        )
        tx_id = get_transactions()[0]["id"]
        with self._patch_today(FIXED_TODAY):
            res = self.client.put(f"/transactions/{tx_id}", json={"date": "yesterday"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(get_transactions()[0]["date"], "2026-12-09")

    def test_rest_put_bad_date_still_returns_400(self) -> None:
        add_transaction(
            {
                "description": "Book",
                "amount": 500,
                "type": "expense",
                "category": "Other",
                "frequency": "one_time",
                "date": "2026-12-05",
            }
        )
        tx_id = get_transactions()[0]["id"]
        with self._patch_today(FIXED_TODAY):
            for bad_date in ("2026-12-11", "2025-12-09", "2026-02-30"):
                res = self.client.put(f"/transactions/{tx_id}", json={"date": bad_date})
                self.assertEqual(res.status_code, 400, msg=bad_date)
                self.assertEqual(get_transactions()[0]["date"], "2026-12-05")


class GoalDeadlineTests(unittest.TestCase, _PatchTodayMixin):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()
        main.pending_workflows.clear_all()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        main.pending_workflows.clear_all()
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def test_goal_deadline_accepts_today_future_or_none_and_rejects_past_or_invalid(self) -> None:
        with self._patch_today(FIXED_TODAY):
            for idx, bad_deadline in enumerate(["2026-12-09", "2026-02-30", "someday"]):
                conv_id = f"conv-bad-goal-{idx}"
                payload = {
                    "intent": "add_goal",
                    "goal": {"name": f"Goal {idx}", "target": 10000, "current": 0, "deadline": bad_deadline},
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    res = self.client.post(
                        "/chat",
                        json={"message": f"create goal Goal {idx} 10000 by {bad_deadline}", "conversation_id": conv_id},
                    )
                self.assertEqual(res.status_code, 200)
                self.assertIsNone(main.pending_workflows.get(conv_id))
                self.assertEqual(len(get_goals()), 0, msg=bad_deadline)

            for idx, valid_deadline in enumerate([None, "2026-12-10", "2027-01-15"]):
                conv_id = f"conv-good-goal-{idx}"
                payload = {
                    "intent": "add_goal",
                    "goal": {"name": f"Valid Goal {idx}", "target": 10000, "current": 0, "deadline": valid_deadline},
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    res = self.client.post(
                        "/chat",
                        json={"message": f"create goal Valid Goal {idx} 10000", "conversation_id": conv_id},
                    )
                self.assertEqual(res.status_code, 200)

            self.assertEqual(len(get_goals()), 3)


class CsvDatesAndDirectionTests(unittest.TestCase, _PatchTodayMixin):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def test_csv_preview_and_import_dates(self) -> None:
        csv_bytes = (
            "date,description,amount\n"
            "2020-01-15,Old Expense,-500\n"
            ",Empty Date Expense,-200\n"
            "2026-02-30,Bad Calendar,-300\n"
            "not-a-date,Unparseable,-400\n"
            "2026-12-11,Future Date,-600\n"
        ).encode("utf-8")

        with self._patch_today(FIXED_TODAY):
            prev = self.client.post(
                "/preview-csv",
                files={"file": ("stmt.csv", csv_bytes, "text/csv")},
            )
            self.assertEqual(prev.status_code, 200)
            prev_data = prev.json()
            self.assertEqual(prev_data["new_transactions"], 2)
            self.assertEqual(prev_data.get("skipped_invalid_date"), 3)
            dates = {t["description"]: t["date"] for t in prev_data["transactions"]}
            self.assertEqual(dates["Old Expense"], "2020-01-15")
            self.assertEqual(dates["Empty Date Expense"], "2026-12-10")

            imp = self.client.post(
                "/import-csv",
                files={"file": ("stmt.csv", csv_bytes, "text/csv")},
            )
            self.assertEqual(imp.status_code, 200)
            imp_data = imp.json()
            self.assertEqual(imp_data["imported"], 2)
            self.assertEqual(imp_data.get("skipped_invalid_date"), 3)
            self.assertEqual(len(get_transactions()), 2)

    def test_quick_analysis_preview_and_import_dates(self) -> None:
        csv_bytes = (
            "date,description,amount\n"
            "2020-01-15,Old Expense,-500\n"
            ",Empty Date Expense,-200\n"
            "2026-02-30,Bad Calendar,-300\n"
            "2026-12-11,Future Date,-600\n"
        ).encode("utf-8")

        with self._patch_today(FIXED_TODAY):
            prev = self.client.post(
                "/quick-analysis/preview",
                files={"file": ("stmt.csv", csv_bytes, "text/csv")},
                data={"amount_direction": "positive_income"},
            )
            self.assertEqual(prev.status_code, 200)
            prev_data = prev.json()
            self.assertEqual(prev_data["new_transactions"], 2)
            self.assertEqual(prev_data.get("skipped_invalid_date"), 2)
            dates = {t["description"]: t["date"] for t in prev_data["transactions"]}
            self.assertEqual(dates["Old Expense"], "2020-01-15")
            self.assertIsNone(dates["Empty Date Expense"])

            imp = self.client.post(
                "/quick-analysis/import",
                json={
                    "transactions": [
                        {"description": "Old Expense", "amount": 500, "type": "expense", "date": "2020-01-15"},
                        {"description": "Empty Date Expense", "amount": 200, "type": "expense", "date": None},
                        {"description": "Bad Date", "amount": 300, "type": "expense", "date": "2026-02-30"},
                        {"description": "Future Date", "amount": 600, "type": "expense", "date": "2026-12-11"},
                    ]
                },
            )
            self.assertEqual(imp.status_code, 200)
            imp_data = imp.json()
            self.assertEqual(imp_data["imported"], 2)
            self.assertEqual(imp_data.get("skipped_invalid_date"), 2)
            self.assertEqual(len(get_transactions()), 2)

    def test_csv_amount_direction_refines_within_sign_sets(self) -> None:
        csv_pos_exp = (
            "date,description,amount\n"
            "2026-12-01,Swiggy,500\n"
            "2026-12-01,Mutual fund saving,1000\n"
            "2026-12-01,UPI transfer,2000\n"
            "2026-12-01,Salary,3000\n"
            "2026-12-01,Cashback refund,100\n"
            "2026-12-01,Salary,-50000\n"
            "2026-12-01,Amazon refund,-400\n"
            "2026-12-01,Self transfer,-1500\n"
            "2026-12-01,Fixed deposit saving,-2500\n"
        ).encode("utf-8")

        with self._patch_today(FIXED_TODAY):
            res = self.client.post(
                "/quick-analysis/preview",
                files={"file": ("stmt.csv", csv_pos_exp, "text/csv")},
                data={"amount_direction": "positive_expense"},
            )
            self.assertEqual(res.status_code, 200)
            txs = res.json()["transactions"]
            types = [(t["description"], t["amount"], t["type"]) for t in txs]
            self.assertEqual(
                types,
                [
                    ("Swiggy", 500.0, "expense"),
                    ("Mutual fund saving", 1000.0, "saving"),
                    ("UPI transfer", 2000.0, "transfer"),
                    ("Salary", 3000.0, "expense"),
                    ("Cashback refund", 100.0, "expense"),
                    ("Salary", 50000.0, "income"),
                    ("Amazon refund", 400.0, "refund"),
                    ("Self transfer", 1500.0, "transfer"),
                    ("Fixed deposit saving", 2500.0, "income"),
                ],
            )

        csv_pos_inc = (
            "date,description,amount\n"
            "2026-12-01,Freelance,10000\n"
            "2026-12-01,Amazon refund,400\n"
            "2026-12-01,Fund transfer,1500\n"
            "2026-12-01,Saving,2000\n"
            "2026-12-01,Groceries,-500\n"
            "2026-12-01,Recurring deposit saving,-1000\n"
            "2026-12-01,UPI transfer,-2000\n"
            "2026-12-01,Refund,-300\n"
        ).encode("utf-8")

        with self._patch_today(FIXED_TODAY):
            res2 = self.client.post(
                "/quick-analysis/preview",
                files={"file": ("stmt.csv", csv_pos_inc, "text/csv")},
                data={"amount_direction": "positive_income"},
            )
            self.assertEqual(res2.status_code, 200)
            types2 = [(t["description"], t["amount"], t["type"]) for t in res2.json()["transactions"]]
            self.assertEqual(
                types2,
                [
                    ("Freelance", 10000.0, "income"),
                    ("Amazon refund", 400.0, "refund"),
                    ("Fund transfer", 1500.0, "transfer"),
                    ("Saving", 2000.0, "income"),
                    ("Groceries", 500.0, "expense"),
                    ("Recurring deposit saving", 1000.0, "saving"),
                    ("UPI transfer", 2000.0, "transfer"),
                    ("Refund", 300.0, "expense"),
                ],
            )

    def test_quick_analysis_preview_rejects_unknown_amount_direction(self) -> None:
        csv_bytes = b"date,description,amount\n2026-12-01,Coffee,100\n"
        res = self.client.post(
            "/quick-analysis/preview",
            files={"file": ("stmt.csv", csv_bytes, "text/csv")},
            data={"amount_direction": "bogus_mode"},
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("amount_direction", res.json()["detail"])


if __name__ == "__main__":
    unittest.main()
