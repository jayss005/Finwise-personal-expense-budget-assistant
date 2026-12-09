from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import add_goal, delete_goal  # noqa: E402


class GoalNameChoiceTests(unittest.TestCase):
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
                "SELECT id, name, target, current, deadline FROM goals ORDER BY id ASC"
            ).fetchall()
        finally:
            conn.close()

    def _raw_transactions(self) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT description, amount, type, category, date, goal_id FROM transactions ORDER BY id ASC"
            ).fetchall()
        finally:
            conn.close()

    def _start_collision(self, conv_id: str, existing_name: str = "Laptop", target: float = 50000, current: float = 10000) -> int:
        seeded = add_goal(existing_name, target, current=current, deadline="2027-01-01")
        goal_id = seeded["goal"]["id"]
        payload = {
            "intent": "add_goal",
            "goal": {"name": existing_name, "target": 60000, "current": 0, "deadline": "2027-06-01"},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": f"add goal {existing_name} target 60000", "conversation_id": conv_id},
            )
        self.assertEqual(res.status_code, 200)
        return goal_id

    def test_first_collision_shows_menu_and_saves_nothing(self) -> None:
        add_goal("Laptop", 50000, current=10000, deadline="2027-01-01")
        payload = {
            "intent": "add_goal",
            "goal": {"name": "laptop", "target": 60000, "current": 500, "deadline": "2027-06-01"},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "add goal laptop target 60000", "conversation_id": "conv-menu-1"},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body.get("pending_workflow"), "goal_name_choice")
        self.assertEqual(
            body["response"],
            "You already have a goal 'Laptop' (₹10,000 of ₹50,000). "
            "Reply 1 to add money to it, 2 to use a different name, or cancel.",
        )
        self.assertEqual(self._raw_goals(), [(1, "Laptop", 50000.0, 10000.0, "2027-01-01")])
        self.assertEqual(self._raw_transactions(), [])

    def test_reply_1_then_valid_amount_adds_one_linked_saving_and_updates_goal(self) -> None:
        goal_id = self._start_collision("conv-choice-1", "Laptop", target=50000, current=10000)

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r1 = self.client.post(
                "/chat",
                json={"message": "1.", "conversation_id": "conv-choice-1"},
            )

        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1.get("pending_workflow"), "goal_contribution_amount")
        self.assertEqual(
            b1["response"],
            "How much do you want to add to 'Laptop'? No new goal will be created.",
        )

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r2 = self.client.post(
                "/chat",
                json={"message": "5000", "conversation_id": "conv-choice-1"},
            )

        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()
        self.assertIsNone(b2.get("pending_workflow"))
        self.assertEqual(
            b2["response"],
            "₹5,000 added to your Laptop goal. You have now saved ₹15,000 out of ₹50,000.",
        )
        self.assertIsNone(main.pending_workflows.get("conv-choice-1"))
        self.assertEqual(self._raw_goals(), [(goal_id, "Laptop", 50000.0, 15000.0, "2027-01-01")])
        self.assertEqual(
            self._raw_transactions(),
            [("Contribution to Laptop", 5000.0, "saving", "Savings", str(date.today()), goal_id)],
        )

    def test_reply_1_over_target_keeps_over_target_wording(self) -> None:
        goal_id = self._start_collision("conv-over", "Laptop", target=50000, current=45000)

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            self.client.post("/chat", json={"message": "1", "conversation_id": "conv-over"})
            r2 = self.client.post("/chat", json={"message": "10000", "conversation_id": "conv-over"})

        self.assertEqual(r2.status_code, 200)
        self.assertEqual(
            r2.json()["response"],
            "₹10,000 added to your Laptop goal. You have now saved ₹55,000 out of ₹50,000 — your goal is now over target by ₹5,000.",
        )
        self.assertEqual(self._raw_goals(), [(goal_id, "Laptop", 50000.0, 55000.0, "2027-01-01")])
        self.assertEqual(len(self._raw_transactions()), 1)

    def test_reply_2_then_new_name_goes_through_confirmation_and_yes_saves(self) -> None:
        self._start_collision("conv-choice-2", "Laptop", target=50000, current=10000)

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r1 = self.client.post("/chat", json={"message": "2", "conversation_id": "conv-choice-2"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name")
        self.assertEqual(
            r1.json()["response"],
            "What should the new goal be called? Reply with a short name, or 'cancel'.",
        )

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r2 = self.client.post("/chat", json={"message": "Work Laptop", "conversation_id": "conv-choice-2"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name_confirmation")

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r3 = self.client.post("/chat", json={"message": "yes", "conversation_id": "conv-choice-2"})
        self.assertEqual(r3.status_code, 200)
        self.assertIsNone(r3.json().get("pending_workflow"))
        self.assertEqual(
            self._raw_goals(),
            [
                (1, "Laptop", 50000.0, 10000.0, "2027-01-01"),
                (2, "Work Laptop", 60000.0, 0.0, "2027-06-01"),
            ],
        )

    def test_no_and_cancel_at_menu_change_nothing(self) -> None:
        for idx, reply in enumerate(("no", "cancel")):
            conv_id = f"conv-cancel-{idx}"
            if idx == 0:
                self._start_collision(conv_id, "Laptop")
            else:
                payload = {
                    "intent": "add_goal",
                    "goal": {"name": "Laptop", "target": 60000, "current": 0},
                }
                with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                    self.client.post("/chat", json={"message": "add goal Laptop target 60000", "conversation_id": conv_id})

            with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
                res = self.client.post("/chat", json={"message": reply, "conversation_id": conv_id})
            self.assertEqual(res.status_code, 200)
            self.assertIsNone(res.json().get("pending_workflow"))
            self.assertEqual(res.json()["response"], "Okay, I did not create or change any goal.")
            self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(len(self._raw_goals()), 1)
        self.assertEqual(self._raw_transactions(), [])

    def test_invalid_and_question_replies_at_menu_reask_without_calling_analyzer(self) -> None:
        self._start_collision("conv-menu-reask", "Laptop")

        for reply in ("maybe", "3", "   ", "how much did I spend?"):
            with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
                res = self.client.post(
                    "/chat",
                    json={"message": reply, "conversation_id": "conv-menu-reask"},
                )
            self.assertEqual(res.status_code, 200, repr(reply))
            body = res.json()
            self.assertEqual(body.get("pending_workflow"), "goal_name_choice", repr(reply))
            self.assertEqual(
                body["response"],
                "Reply 1 to add money to 'Laptop', 2 to use a different name, or cancel.",
                repr(reply),
            )
            self.assertIsNotNone(main.pending_workflows.get("conv-menu-reask"))

        wf = main.pending_workflows.get("conv-menu-reask")
        empty_res = main.handle_pending_workflow(wf, "", "conv-menu-reask")
        self.assertEqual(empty_res.get("pending_workflow"), "goal_name_choice")
        self.assertEqual(
            empty_res["response"],
            "Reply 1 to add money to 'Laptop', 2 to use a different name, or cancel.",
        )

    def test_contribution_amount_reasks_on_invalid_and_drops_on_question(self) -> None:
        self._start_collision("conv-amt", "Laptop")
        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            self.client.post("/chat", json={"message": "1", "conversation_id": "conv-amt"})

        for bad in ("abc", "0", "-5"):
            with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
                res = self.client.post("/chat", json={"message": bad, "conversation_id": "conv-amt"})
            self.assertEqual(res.status_code, 200, bad)
            self.assertEqual(res.json().get("pending_workflow"), "goal_contribution_amount", bad)
            self.assertEqual(self._raw_transactions(), [])

        analyzer_payload = {"intent": "question"}
        with (
            patch.object(main, "run_analyzer", return_value=json.dumps(analyzer_payload)) as mock_analyzer,
            patch.object(main, "advise", return_value="You spent ₹0."),
        ):
            res = self.client.post(
                "/chat",
                json={"message": "how much did I spend?", "conversation_id": "conv-amt"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(mock_analyzer.call_count, 1)
        self.assertIsNone(main.pending_workflows.get("conv-amt"))
        self.assertIn("dropped", res.json()["response"].lower())
        self.assertIn("Laptop", res.json()["response"])

    def test_goal_deleted_before_1_and_before_amount_returns_not_found(self) -> None:
        gid1 = self._start_collision("conv-del-1", "Laptop")
        delete_goal(gid1)
        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r1 = self.client.post("/chat", json={"message": "1", "conversation_id": "conv-del-1"})
        self.assertEqual(r1.status_code, 200)
        self.assertIsNone(r1.json().get("pending_workflow"))
        self.assertIn("couldn't find", r1.json()["response"].lower())
        self.assertEqual(self._raw_transactions(), [])

        gid2 = self._start_collision("conv-del-2", "Bike")
        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            self.client.post("/chat", json={"message": "1", "conversation_id": "conv-del-2"})
        delete_goal(gid2)
        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r2 = self.client.post("/chat", json={"message": "2500", "conversation_id": "conv-del-2"})
        self.assertEqual(r2.status_code, 200)
        self.assertIsNone(r2.json().get("pending_workflow"))
        self.assertIn("couldn't find", r2.json()["response"].lower())
        self.assertEqual(self._raw_transactions(), [])

    def test_goal_target_followup_collision_shows_menu(self) -> None:
        add_goal("Laptop", 50000, current=10000, deadline="2027-01-01")
        payload = {
            "intent": "add_goal",
            "goal": {"name": "laptop", "target": None, "current": 0},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add goal laptop", "conversation_id": "conv-target-coll"},
            )
        self.assertEqual(r1.json().get("pending_workflow"), "goal_target")

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r2 = self.client.post(
                "/chat",
                json={"message": "60000", "conversation_id": "conv-target-coll"},
            )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name_choice")
        self.assertEqual(
            r2.json()["response"],
            "You already have a goal 'Laptop' (₹10,000 of ₹50,000). "
            "Reply 1 to add money to it, 2 to use a different name, or cancel.",
        )

    def test_duplicate_rename_name_keeps_rename_reask_not_menu(self) -> None:
        add_goal("Bike", 20000, current=1000)
        self._start_collision("conv-dup-rename2", "Laptop", target=50000, current=10000)

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r1 = self.client.post("/chat", json={"message": "2", "conversation_id": "conv-dup-rename2"})
        self.assertEqual(r1.json().get("pending_workflow"), "goal_name")

        with patch.object(main, "run_analyzer", side_effect=AssertionError("analyzer must not run")):
            r2 = self.client.post("/chat", json={"message": "Bike", "conversation_id": "conv-dup-rename2"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json().get("pending_workflow"), "goal_name")
        self.assertIn("Reply with a different name, or 'cancel'.", r2.json()["response"])
        self.assertNotIn("Reply 1", r2.json()["response"])


if __name__ == "__main__":
    unittest.main()
