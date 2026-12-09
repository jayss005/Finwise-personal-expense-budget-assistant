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

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import add_goal, find_goal_by_name, get_goals  # noqa: E402


class DuplicateGoalsTests(unittest.TestCase):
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

    def _raw_goal_rows(self) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT id, name, target, current, deadline FROM goals ORDER BY id ASC"
            ).fetchall()
        finally:
            conn.close()

    def test_new_goal_saves_immediately(self) -> None:
        payload = {
            "intent": "add_goal",
            "goal": {
                "name": "Laptop",
                "target": 50000,
                "current": 2000,
                "deadline": "2027-01-01",
            },
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add goal Laptop target 50000", "conversation_id": "conv-new"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIn("Laptop", body["response"])
        self.assertIn("50,000", body["response"])
        self.assertIsNone(main.pending_workflows.get("conv-new"))
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "Laptop", 50000.0, 2000.0, "2027-01-01")],
        )

    def test_duplicate_name_different_capitals_and_spaces_asks_for_rename_and_valid_rename_saves(self) -> None:
        add_goal("my bike", 5000, current=1000, deadline="2026-12-31")
        conv_id = "conv-dup-rename"
        payload = {
            "intent": "add_goal",
            "goal": {
                "name": "  MY   BIKE  ",
                "target": 8000,
                "current": 500,
                "deadline": "2027-05-01",
            },
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add goal MY BIKE target 8000", "conversation_id": conv_id},
            )

        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1.get("pending_workflow"), "goal_name_choice")
        self.assertIn("my bike", b1["response"])
        self.assertIn("₹1,000", b1["response"])
        self.assertIn("₹5,000", b1["response"])
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "my bike", 5000.0, 1000.0, "2026-12-31")],
        )

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r1_choice = self.client.post(
                "/chat",
                json={"message": "2", "conversation_id": conv_id},
            )
        self.assertEqual(r1_choice.status_code, 200)
        self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r2 = self.client.post(
                "/chat",
                json={"message": "scooter", "conversation_id": conv_id},
            )

        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()
        self.assertEqual(b2.get("pending_workflow"), "goal_name_confirmation")

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r3 = self.client.post(
                "/chat",
                json={"message": "yes", "conversation_id": conv_id},
            )

        self.assertEqual(r3.status_code, 200)
        b3 = r3.json()
        self.assertIsNone(b3.get("pending_workflow"))
        self.assertIn("scooter", b3["response"])
        self.assertIn("8,000", b3["response"])
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "my bike", 5000.0, 1000.0, "2026-12-31"),
                (2, "scooter", 8000.0, 500.0, "2027-05-01"),
            ],
        )

    def test_rename_rejects_another_duplicate_empty_and_over_100_chars_then_accepts_valid(self) -> None:
        add_goal("bike", 5000, current=1000)
        add_goal("car", 200000, current=50000)
        conv_id = "conv-reask"
        payload = {
            "intent": "add_goal",
            "goal": {"name": "BIKE", "target": 9000, "current": 250, "deadline": "2027-08-01"},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add goal BIKE 9000", "conversation_id": conv_id},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name_choice")
        r1_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_id},
        )
        self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

        # Rename to another existing duplicate ("  CAR  ")
        r2 = self.client.post(
            "/chat",
            json={"message": "  CAR  ", "conversation_id": conv_id},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name")
        self.assertIn("car", r2.json()["response"])
        self.assertIn("₹50,000", r2.json()["response"])
        self.assertIn("₹200,000", r2.json()["response"])
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "car", 200000.0, 50000.0, None),
            ],
        )

        # Empty / whitespace-only reply
        r3 = self.client.post(
            "/chat",
            json={"message": "   ", "conversation_id": conv_id},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json().get("pending_workflow"), "goal_name")
        self.assertEqual(len(self._raw_goal_rows()), 2)

        # 101-character reply
        r4 = self.client.post(
            "/chat",
            json={"message": "x" * 101, "conversation_id": conv_id},
        )
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(r4.json().get("pending_workflow"), "goal_name")
        self.assertEqual(len(self._raw_goal_rows()), 2)

        # Valid rename -> enters confirmation
        r5 = self.client.post(
            "/chat",
            json={"message": "ebike", "conversation_id": conv_id},
        )
        self.assertEqual(r5.status_code, 200)
        self.assertEqual(r5.json().get("pending_workflow"), "goal_name_confirmation")

        r6 = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(r6.status_code, 200)
        self.assertIsNone(r6.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "car", 200000.0, 50000.0, None),
                (3, "ebike", 9000.0, 250.0, "2027-08-01"),
            ],
        )

    def test_analyzer_name_over_100_chars_asks_for_shorter_name(self) -> None:
        conv_id = "conv-long-analyzer"
        payload = {
            "intent": "add_goal",
            "goal": {"name": "a" * 101, "target": 12000, "current": 0},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add long goal", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name")
        self.assertEqual(self._raw_goal_rows(), [])

        r2 = self.client.post(
            "/chat",
            json={"message": "short goal", "conversation_id": conv_id},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name_confirmation")

        r3 = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertIsNone(r3.json().get("pending_workflow"))
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "short goal", 12000.0, 0.0, None)],
        )

    def test_cancel_and_no_save_nothing_and_clear_workflow(self) -> None:
        add_goal("bike", 5000, current=1000)
        payload = {
            "intent": "add_goal",
            "goal": {"name": "bike", "target": 7000, "current": 0},
        }

        for reply_text in ("cancel", "no"):
            conv_id = f"conv-goal-{reply_text}"
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                r1 = self.client.post(
                    "/chat",
                    json={"message": "add goal bike 7000", "conversation_id": conv_id},
                )
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json().get("pending_workflow"), "goal_name_choice")
            r1_choice = self.client.post(
                "/chat",
                json={"message": "2", "conversation_id": conv_id},
            )
            self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

            r2 = self.client.post(
                "/chat",
                json={"message": reply_text, "conversation_id": conv_id},
            )
            self.assertEqual(r2.status_code, 200)
            self.assertIsNone(r2.json().get("pending_workflow"))
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
            )

    def test_missing_target_followup_ending_in_duplicate_name(self) -> None:
        add_goal("bike", 5000, current=1000)
        conv_id = "conv-missing-target-dup"
        payload = {
            "intent": "add_goal",
            "goal": {"name": "  Bike  ", "target": None, "current": 500, "deadline": "2027-06-01"},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add goal Bike", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "goal_target")

        # Provide target -> should detect duplicate and transition to goal_name_choice
        r2 = self.client.post(
            "/chat",
            json={"message": "8000", "conversation_id": conv_id},
        )
        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()
        self.assertEqual(b2.get("pending_workflow"), "goal_name_choice")
        self.assertIn("bike", b2["response"])
        self.assertIn("₹1,000", b2["response"])
        self.assertIn("₹5,000", b2["response"])
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "bike", 5000.0, 1000.0, None)],
        )

        r2_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_id},
        )
        self.assertEqual(r2_choice.status_code, 200)
        self.assertEqual(r2_choice.json().get("pending_workflow"), "goal_name")

        # Provide new name -> enters confirmation, then "yes" saves with target from step 2
        r3 = self.client.post(
            "/chat",
            json={"message": "motorcycle", "conversation_id": conv_id},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json().get("pending_workflow"), "goal_name_confirmation")

        r4 = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(r4.status_code, 200)
        self.assertIsNone(r4.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "motorcycle", 8000.0, 500.0, "2027-06-01"),
            ],
        )

    def test_init_db_errors_on_existing_duplicates_and_deletes_nothing(self) -> None:
        legacy_db = os.path.join(self._temp_dir.name, "legacy_dup_goals.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
            CREATE TABLE goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                target REAL,
                current REAL,
                deadline TEXT
            )
            """
        )
        conn.execute("INSERT INTO goals (id, name, target, current, deadline) VALUES (1, 'My  Bike', 5000, 1000, NULL)")
        conn.execute("INSERT INTO goals (id, name, target, current, deadline) VALUES (2, ' my bike ', 9000, 0, NULL)")
        conn.commit()
        conn.close()

        db_module.DB = legacy_db
        with self.assertRaises(RuntimeError) as ctx:
            db_module.init_db()
        self.assertIn("duplicate", str(ctx.exception).lower())

        check_conn = sqlite3.connect(legacy_db)
        rows = check_conn.execute("SELECT id, name, target, current FROM goals ORDER BY id ASC").fetchall()
        check_conn.close()
        self.assertEqual(
            rows,
            [
                (1, "My  Bike", 5000.0, 1000.0),
                (2, " my bike ", 9000.0, 0.0),
            ],
        )

    def test_init_db_enforces_unique_index_when_no_duplicates(self) -> None:
        check_conn = sqlite3.connect(self.db_path)
        try:
            check_conn.execute("INSERT INTO goals (name, target, current) VALUES ('bike', 5000, 0)")
            with self.assertRaises(sqlite3.IntegrityError):
                check_conn.execute("INSERT INTO goals (name, target, current) VALUES ('  BIKE ', 7000, 0)")
        finally:
            check_conn.close()

    def test_find_goal_by_name_is_deterministic_order_by_id(self) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute("DROP INDEX IF EXISTS idx_goals_name_unique")
        conn.execute("INSERT INTO goals (id, name, target, current) VALUES (10, '  My   Bike ', 5000, 100)")
        conn.execute("INSERT INTO goals (id, name, target, current) VALUES (20, 'my bike', 9000, 200)")
        conn.commit()
        conn.close()

        found = find_goal_by_name("MY BIKE")
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], 10)

    def test_goal_name_prompt_rejects_sentence_like_save_2000_in_that_goal_itself(self) -> None:
        add_goal("bike", 5000, current=1000)
        conv_id = "conv-repro-sentence"
        payload = {
            "intent": "add_goal",
            "goal": {"name": "bike", "target": 2000, "current": 0},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "I want to save 2000 for a bike", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name_choice")
        r1_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_id},
        )
        self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

        r2 = self.client.post(
            "/chat",
            json={"message": "save 2000 in that goal itself", "conversation_id": conv_id},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name")
        self.assertEqual(
            r2.json()["response"],
            "That doesn't look like a goal name. Reply with a short name like 'bike fund', or 'cancel' to drop this goal.",
        )
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "bike", 5000.0, 1000.0, None)],
        )

    def test_goal_name_prompt_rejects_each_invalid_category_and_accepts_valid_after_invalid(self) -> None:
        add_goal("bike", 5000, current=1000)
        conv_id = "conv-invalid-then-valid"
        payload = {
            "intent": "add_goal",
            "goal": {
                "name": "bike",
                "target": 2000,
                "current": 300,
                "deadline": "2027-09-01",
            },
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "I want to save 2000 for a bike", "conversation_id": conv_id},
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name_choice")
        r1_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_id},
        )
        self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

        expected_reask = (
            "That doesn't look like a goal name. "
            "Reply with a short name like 'bike fund', or 'cancel' to drop this goal."
        )
        rejected_replies = [
            "save 2000 in that goal itself",
            "I SPENT 500",
            "add this",
            "delete old one",
            "update bike",
            "set 2000",
            "I want a scooter",
            "contribute to bike",
            "can we use bike?",
            "2000",
            "₹2,000",
        ]
        for bad_reply in rejected_replies:
            res = self.client.post(
                "/chat",
                json={"message": bad_reply, "conversation_id": conv_id},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json().get("pending_workflow"), "goal_name", bad_reply)
            self.assertEqual(res.json()["response"], expected_reask, bad_reply)
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
            )

        # Valid reply after invalid ones enters confirmation; "yes" saves with preserved target, current, deadline
        r_valid = self.client.post(
            "/chat",
            json={"message": "bike for brother", "conversation_id": conv_id},
        )
        self.assertEqual(r_valid.status_code, 200)
        self.assertEqual(r_valid.json().get("pending_workflow"), "goal_name_confirmation")

        r_confirm = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(r_confirm.status_code, 200)
        self.assertIsNone(r_confirm.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "bike for brother", 2000.0, 300.0, "2027-09-01"),
            ],
        )

    def test_goal_name_prompt_accepts_trip_2027_and_sunset_and_handles_invalid_then_cancel(self) -> None:
        add_goal("bike", 5000, current=1000)

        # Valid name "Trip 2027"
        conv_trip = "conv-valid-trip-2027"
        payload_trip = {
            "intent": "add_goal",
            "goal": {"name": "bike", "target": 40000, "current": 0, "deadline": "2027-12-31"},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload_trip)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add goal bike 40000", "conversation_id": conv_trip},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name_choice")
        r1_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_trip},
        )
        self.assertEqual(r1_choice.json().get("pending_workflow"), "goal_name")

        r2 = self.client.post(
            "/chat",
            json={"message": "Trip 2027", "conversation_id": conv_trip},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name_confirmation")

        r3 = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_trip},
        )
        self.assertEqual(r3.status_code, 200)
        self.assertIsNone(r3.json().get("pending_workflow"))
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "Trip 2027", 40000.0, 0.0, "2027-12-31"),
            ],
        )

        # Invalid reply followed by cancel saves nothing
        conv_cancel = "conv-invalid-then-cancel"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload_trip)):
            c1 = self.client.post(
                "/chat",
                json={"message": "add goal bike 40000", "conversation_id": conv_cancel},
            )
        self.assertEqual(c1.json().get("pending_workflow"), "goal_name_choice")
        c1_choice = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_cancel},
        )
        self.assertEqual(c1_choice.json().get("pending_workflow"), "goal_name")

        c2 = self.client.post(
            "/chat",
            json={"message": "₹2,000", "conversation_id": conv_cancel},
        )
        self.assertEqual(c2.status_code, 200)
        self.assertEqual(c2.json().get("pending_workflow"), "goal_name")
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "Trip 2027", 40000.0, 0.0, "2027-12-31"),
            ],
        )

        c3 = self.client.post(
            "/chat",
            json={"message": "cancel", "conversation_id": conv_cancel},
        )
        self.assertEqual(c3.status_code, 200)
        self.assertIsNone(c3.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_cancel))
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "Trip 2027", 40000.0, 0.0, "2027-12-31"),
            ],
        )
