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
import database.operations as ops  # noqa: E402
import main  # noqa: E402


class GoalMatchingTests(unittest.TestCase):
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

    def _raw_goals(self) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT id, name, target, current FROM goals ORDER BY id ASC"
            ).fetchall()
        finally:
            conn.close()

    def _raw_transactions(self) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT description, amount, type, goal_id FROM transactions ORDER BY id ASC"
            ).fetchall()
        finally:
            conn.close()

    def test_exact_match_wins_over_fuzzy(self) -> None:
        g1 = ops.add_goal("laptop", 50000, current=1000)["goal"]["id"]
        g2 = ops.add_goal("New laptop", 80000, current=2000)["goal"]["id"]

        payload = {"intent": "contribute_goal", "goal": {"name": "laptop", "current": 3000}}
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 3000 to laptop", "conversation_id": "conv-exact"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertIn("laptop", res.json()["response"])
        self.assertEqual(
            self._raw_goals(),
            [(g1, "laptop", 50000.0, 4000.0), (g2, "New laptop", 80000.0, 2000.0)],
        )
        self.assertEqual(
            self._raw_transactions(),
            [("Contribution to laptop", 3000.0, "saving", g1)],
        )

    def test_laptop_and_my_laptop_find_new_laptop_when_only_one(self) -> None:
        gid = ops.add_goal("New laptop", 80000, current=2000)["goal"]["id"]

        for idx, query in enumerate(("laptop", "my laptop")):
            payload = {"intent": "contribute_goal", "goal": {"name": query, "current": 1000}}
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                res = self.client.post(
                    "/chat",
                    json={"message": f"add 1000 to {query}", "conversation_id": f"conv-fuzzy-{idx}"},
                )
            self.assertEqual(res.status_code, 200)
            self.assertIn("New laptop", res.json()["response"])

        self.assertEqual(self._raw_goals(), [(gid, "New laptop", 80000.0, 4000.0)])
        self.assertEqual(len(self._raw_transactions()), 2)

    def test_several_matches_list_all_full_names_and_save_nothing(self) -> None:
        ops.add_goal("New laptop", 80000, current=2000)
        ops.add_goal("Gaming laptop", 120000, current=5000)

        payload = {"intent": "contribute_goal", "goal": {"name": "laptop", "current": 1000}}
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 1000 to laptop", "conversation_id": "conv-multi"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertEqual(
            body["response"],
            "I found several goals matching 'laptop': New laptop, Gaming laptop. "
            "Please repeat your message with the full goal name.",
        )
        self.assertIsNone(main.pending_workflows.get("conv-multi"))
        self.assertEqual(self._raw_transactions(), [])

    def test_no_match_lists_existing_names(self) -> None:
        ops.add_goal("Emergency Fund", 50000, current=10000)
        ops.add_goal("New laptop", 80000, current=2000)

        payload = {"intent": "contribute_goal", "goal": {"name": "vacation", "current": 1000}}
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 1000 to vacation", "conversation_id": "conv-none"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "I couldn't find a goal matching 'vacation'. Your goals: Emergency Fund, New laptop.",
        )
        self.assertEqual(self._raw_transactions(), [])

    def test_no_goals_at_all(self) -> None:
        payload = {"intent": "contribute_goal", "goal": {"name": "laptop", "current": 1000}}
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 1000 to laptop", "conversation_id": "conv-empty"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["response"], "You don't have any goals yet.")
        self.assertEqual(self._raw_transactions(), [])

    def test_partial_word_lap_does_not_match_laptop(self) -> None:
        ops.add_goal("laptop", 50000, current=1000)

        payload = {"intent": "contribute_goal", "goal": {"name": "lap", "current": 1000}}
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add 1000 to lap", "conversation_id": "conv-partial"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "I couldn't find a goal matching 'lap'. Your goals: laptop.",
        )
        self.assertEqual(self._raw_transactions(), [])

    def test_adding_goal_named_laptop_when_new_laptop_exists_saves_normally(self) -> None:
        ops.add_goal("New laptop", 80000, current=2000)
        payload = {
            "intent": "add_goal",
            "goal": {"name": "laptop", "target": 50000, "current": 0},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add goal laptop target 50000", "conversation_id": "conv-add-exact"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.json().get("pending_workflow"))
        self.assertEqual(len(self._raw_goals()), 2)


if __name__ == "__main__":
    unittest.main()
