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
from database.operations import add_goal  # noqa: E402
from pending_workflows import PendingWorkflow  # noqa: E402


REASK_NAME_MSG = (
    "That doesn't look like a goal name. "
    "Reply with a short name like 'bike fund', or 'cancel' to drop this goal."
)
REASK_CONFIRM_MSG = "Reply yes to save, or no to cancel."


class GoalNameConfirmationTests(unittest.TestCase):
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

    def _start_duplicate_goal_prompt(
        self,
        conv_id: str,
        *,
        existing_name: str = "bike",
        new_target: float = 15000,
        new_current: float = 500,
        new_deadline: str | None = "2027-10-01",
    ) -> None:
        if not self._raw_goal_rows():
            add_goal(existing_name, 5000, current=1000)
        payload = {
            "intent": "add_goal",
            "goal": {
                "name": existing_name,
                "target": new_target,
                "current": new_current,
                "deadline": new_deadline,
            },
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": f"add goal {existing_name} {new_target}", "conversation_id": conv_id},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json().get("pending_workflow"), "goal_name_choice")
        choice_res = self.client.post(
            "/chat",
            json={"message": "2", "conversation_id": conv_id},
        )
        self.assertEqual(choice_res.status_code, 200)
        self.assertEqual(choice_res.json().get("pending_workflow"), "goal_name")

    def test_filler_words_rejected_with_capitals_and_trailing_punctuation(self) -> None:
        conv_id = "conv-filler"
        self._start_duplicate_goal_prompt(conv_id)

        filler_variants = [
            "wait.",
            "OK",
            "Okay!",
            "HMM...",
            "Sure,",
            "FINE!",
            "Yes.",
            "Nothing",
            "SKIP!",
            "Stop.",
            "Hi!",
            "HELLO",
            "Thanks.",
        ]
        for reply in filler_variants:
            with patch.object(
                main,
                "run_analyzer",
                side_effect=AssertionError("analyzer must not run on filler reply"),
            ):
                res = self.client.post(
                    "/chat",
                    json={"message": reply, "conversation_id": conv_id},
                )
            self.assertEqual(res.status_code, 200, reply)
            body = res.json()
            self.assertEqual(body.get("pending_workflow"), "goal_name", reply)
            self.assertEqual(body["response"], REASK_NAME_MSG, reply)
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
                reply,
            )

    def test_wait_list_fund_and_bike_fund_enter_confirmation_without_saving(self) -> None:
        for idx, valid_name in enumerate(("Wait list fund", "bike fund")):
            conv_id = f"conv-confirm-{idx}"
            self._start_duplicate_goal_prompt(
                conv_id,
                new_target=15000,
                new_current=500,
                new_deadline="2027-10-01",
            )
            with patch.object(
                main,
                "run_analyzer",
                side_effect=AssertionError("analyzer must not run"),
            ):
                res = self.client.post(
                    "/chat",
                    json={"message": valid_name, "conversation_id": conv_id},
                )
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body.get("pending_workflow"), "goal_name_confirmation")
            self.assertEqual(
                body["response"],
                f"Save the goal as '{valid_name}' with a target of ₹15,000? Reply yes to save, or no to cancel.",
            )
            wf = main.pending_workflows.get(conv_id)
            self.assertIsNotNone(wf)
            self.assertEqual(wf.kind, "goal_name_confirmation")
            self.assertEqual(
                wf.slots.get("goal"),
                {
                    "name": valid_name,
                    "target": 15000,
                    "current": 500,
                    "deadline": "2027-10-01",
                },
            )
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
            )

    def test_confirmation_yes_saves_exact_goal_row(self) -> None:
        conv_id = "conv-confirm-yes"
        self._start_duplicate_goal_prompt(
            conv_id,
            new_target=15000,
            new_current=500,
            new_deadline="2027-10-01",
        )
        r_name = self.client.post(
            "/chat",
            json={"message": "bike fund", "conversation_id": conv_id},
        )
        self.assertEqual(r_name.json().get("pending_workflow"), "goal_name_confirmation")
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "bike", 5000.0, 1000.0, None)],
        )

        with patch.object(
            main,
            "run_analyzer",
            side_effect=AssertionError("analyzer must not run on confirmation yes"),
        ):
            r_yes = self.client.post(
                "/chat",
                json={"message": "yes", "conversation_id": conv_id},
            )
        self.assertEqual(r_yes.status_code, 200)
        self.assertIsNone(r_yes.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertIn("bike fund", r_yes.json()["response"])
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "bike fund", 15000.0, 500.0, "2027-10-01"),
            ],
        )

    def test_confirmation_no_and_cancel_save_nothing(self) -> None:
        for reply in ("no", "cancel"):
            conv_id = f"conv-confirm-{reply}"
            self._start_duplicate_goal_prompt(conv_id)
            r_name = self.client.post(
                "/chat",
                json={"message": "bike fund", "conversation_id": conv_id},
            )
            self.assertEqual(r_name.json().get("pending_workflow"), "goal_name_confirmation")

            with patch.object(
                main,
                "run_analyzer",
                side_effect=AssertionError("analyzer must not run"),
            ):
                r_stop = self.client.post(
                    "/chat",
                    json={"message": reply, "conversation_id": conv_id},
                )
            self.assertEqual(r_stop.status_code, 200)
            self.assertIsNone(r_stop.json().get("pending_workflow"))
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
            )

    def test_confirmation_other_replies_reask_and_keep_workflow_without_analyzer(self) -> None:
        conv_id = "conv-confirm-reask"
        self._start_duplicate_goal_prompt(conv_id)
        r_name = self.client.post(
            "/chat",
            json={"message": "bike fund", "conversation_id": conv_id},
        )
        self.assertEqual(r_name.json().get("pending_workflow"), "goal_name_confirmation")

        for reply in ("maybe", "how much did I spend?"):
            with patch.object(
                main,
                "run_analyzer",
                side_effect=AssertionError("analyzer must not run"),
            ) as mock_analyzer:
                res = self.client.post(
                    "/chat",
                    json={"message": reply, "conversation_id": conv_id},
                )
            self.assertEqual(res.status_code, 200, reply)
            self.assertEqual(mock_analyzer.call_count, 0, reply)
            body = res.json()
            self.assertEqual(body.get("pending_workflow"), "goal_name_confirmation", reply)
            self.assertEqual(body["response"], REASK_CONFIRM_MSG, reply)
            wf = main.pending_workflows.get(conv_id)
            self.assertIsNotNone(wf)
            self.assertEqual(wf.kind, "goal_name_confirmation")
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
            )

    def test_name_taken_between_prompt_and_yes_returns_to_rename_prompt(self) -> None:
        conv_id = "conv-race"
        self._start_duplicate_goal_prompt(conv_id, new_target=12000, new_current=200, new_deadline="2027-11-01")
        r_name = self.client.post(
            "/chat",
            json={"message": "scooter", "conversation_id": conv_id},
        )
        self.assertEqual(r_name.json().get("pending_workflow"), "goal_name_confirmation")

        # Another request / user takes "scooter" in between
        add_goal("scooter", 9000, current=0)

        r_yes = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(r_yes.status_code, 200)
        body = r_yes.json()
        self.assertEqual(body.get("pending_workflow"), "goal_name")
        self.assertIn("scooter", body["response"])
        wf = main.pending_workflows.get(conv_id)
        self.assertIsNotNone(wf)
        self.assertEqual(wf.kind, "goal_name")
        self.assertEqual(
            self._raw_goal_rows(),
            [
                (1, "bike", 5000.0, 1000.0, None),
                (2, "scooter", 9000.0, 0.0, None),
            ],
        )

    def test_first_message_with_new_goal_name_still_saves_immediately(self) -> None:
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
                json={"message": "add goal Laptop target 50000", "conversation_id": "conv-immediate"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.json().get("pending_workflow"))
        self.assertIsNone(main.pending_workflows.get("conv-immediate"))
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "Laptop", 50000.0, 2000.0, "2027-01-01")],
        )

    def test_missing_target_path_still_works(self) -> None:
        # New goal name with missing target saves immediately once target is provided
        conv_new = "conv-missing-target-new"
        payload_new = {
            "intent": "add_goal",
            "goal": {"name": "Camera", "target": None, "current": 1000, "deadline": "2027-03-01"},
        }
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload_new)):
            r1 = self.client.post(
                "/chat",
                json={"message": "add goal Camera", "conversation_id": conv_new},
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json().get("pending_workflow"), "goal_target")

        r2 = self.client.post(
            "/chat",
            json={"message": "30000", "conversation_id": conv_new},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIsNone(r2.json().get("pending_workflow"))
        self.assertEqual(
            self._raw_goal_rows(),
            [(1, "Camera", 30000.0, 1000.0, "2027-03-01")],
        )

    def test_confirmation_prompt_omits_target_when_target_is_missing(self) -> None:
        conv_id = "conv-no-target-confirm"
        main.pending_workflows.save(
            conv_id,
            PendingWorkflow(
                kind="goal_name",
                original_message="add goal bike",
                slots={"goal": {"name": "bike", "target": None, "current": 0, "deadline": None}},
                missing_fields=["name"],
            ),
        )
        res = self.client.post(
            "/chat",
            json={"message": "bike fund", "conversation_id": conv_id},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body.get("pending_workflow"), "goal_name_confirmation")
        self.assertEqual(
            body["response"],
            "Save the goal as 'bike fund'? Reply yes to save, or no to cancel.",
        )

    def test_goal_name_sentence_and_amount_rejections_still_work(self) -> None:
        conv_id = "conv-sentence-amount"
        self._start_duplicate_goal_prompt(conv_id)

        for bad_reply in ("save 2000 in that goal itself", "2000", "₹2,000", "can we use bike?"):
            res = self.client.post(
                "/chat",
                json={"message": bad_reply, "conversation_id": conv_id},
            )
            self.assertEqual(res.status_code, 200, bad_reply)
            self.assertEqual(res.json().get("pending_workflow"), "goal_name", bad_reply)
            self.assertEqual(res.json()["response"], REASK_NAME_MSG, bad_reply)
            self.assertEqual(
                self._raw_goal_rows(),
                [(1, "bike", 5000.0, 1000.0, None)],
            )
