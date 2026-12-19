from __future__ import annotations

import json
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
from database.operations import add_budget, add_goal, add_transaction  # noqa: E402
from pending_workflows import PENDING_WORKFLOW_TTL  # noqa: E402


class ChatHistoryTests(unittest.TestCase):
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

    def _query_db(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def test_messages_and_title_saved_after_one_turn_with_ist_timestamps(self) -> None:
        conv_id = "conv-first-turn"
        raw_message = "   Spent   250   on   morning   coffee   at   a   great   local   cafe   today   "
        analyzer_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Morning coffee",
                    "amount": 250,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": "2026-12-19",
                }
            ],
        }

        with patch("main.run_analyzer", return_value=json.dumps(analyzer_payload)):
            res = self.client.post(
                "/chat",
                json={"message": raw_message, "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(set(body.keys()), {"response", "transactions_added", "conversation_id"})
        self.assertEqual(body["conversation_id"], conv_id)

        convs = self._query_db(
            "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
            (conv_id,),
        )
        self.assertEqual(len(convs), 1)
        stored_id, title, created_at, updated_at = convs[0]
        self.assertEqual(stored_id, conv_id)
        expected_title = " ".join(raw_message.split())[:50]
        self.assertEqual(title, expected_title)
        self.assertLessEqual(len(title), 50)
        self.assertTrue(created_at.endswith("+05:30"))
        self.assertTrue(updated_at.endswith("+05:30"))

        msgs = self._query_db(
            "SELECT role, content, pending_workflow, created_at FROM chat_messages "
            "WHERE conversation_id = ? ORDER BY id ASC",
            (conv_id,),
        )
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0][0], "user")
        self.assertEqual(msgs[0][1], raw_message)
        self.assertIsNone(msgs[0][2])
        self.assertTrue(msgs[0][3].endswith("+05:30"))

        self.assertEqual(msgs[1][0], "assistant")
        self.assertEqual(msgs[1][1], body["response"])
        self.assertIsNone(msgs[1][2])
        self.assertTrue(msgs[1][3].endswith("+05:30"))

    def test_long_conversation_id_is_capped_for_storage_without_rejecting(self) -> None:
        long_conv_id = "c" * 120
        analyzer_payload = {
            "intent": "question",
            "transactions": [],
        }
        with patch("main.run_analyzer", return_value=json.dumps(analyzer_payload)), patch(
            "main.advise", return_value="You spent 0 this month."
        ):
            res = self.client.post(
                "/chat",
                json={"message": "How much did I spend?", "conversation_id": long_conv_id},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["conversation_id"], long_conv_id)

        capped_id = long_conv_id[:100]
        convs = self._query_db("SELECT id FROM conversations WHERE id = ?", (capped_id,))
        self.assertEqual(len(convs), 1)
        msgs = self._query_db(
            "SELECT role FROM chat_messages WHERE conversation_id = ? ORDER BY id ASC",
            (capped_id,),
        )
        self.assertEqual([m[0] for m in msgs], ["user", "assistant"])

    def test_error_reply_is_saved(self) -> None:
        conv_id = "conv-error-save"
        with patch("main.run_analyzer", side_effect=RuntimeError("LLM down")):
            res = self.client.post(
                "/chat",
                json={"message": "Spent 100 on tea", "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIn("couldn't safely understand", body["response"].lower())

        msgs = self._query_db(
            "SELECT role, content FROM chat_messages WHERE conversation_id = ? ORDER BY id ASC",
            (conv_id,),
        )
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0], ("user", "Spent 100 on tea"))
        self.assertEqual(msgs[1], ("assistant", body["response"]))

    def test_two_turns_are_stored_in_order(self) -> None:
        conv_id = "conv-two-turns"
        turn1_payload = {
            "intent": "add_transaction",
            "transactions": [
                {
                    "description": "Lunch",
                    "amount": 300,
                    "type": "expense",
                    "category": "Food",
                    "frequency": "one_time",
                    "date": "2026-12-19",
                }
            ],
        }
        turn2_payload = {
            "intent": "question",
            "transactions": [],
        }

        with patch("main.run_analyzer", return_value=json.dumps(turn1_payload)):
            res1 = self.client.post(
                "/chat",
                json={"message": "Spent 300 on lunch", "conversation_id": conv_id},
            )
        with patch("main.run_analyzer", return_value=json.dumps(turn2_payload)), patch(
            "main.advise", return_value="Your total spending is 300."
        ):
            res2 = self.client.post(
                "/chat",
                json={"message": "What is my total spending?", "conversation_id": conv_id},
            )

        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res2.status_code, 200)

        convs = self._query_db(
            "SELECT title FROM conversations WHERE id = ?",
            (conv_id,),
        )
        self.assertEqual(convs, [("Spent 300 on lunch",)])

        msgs = self._query_db(
            "SELECT id, role, content FROM chat_messages WHERE conversation_id = ? ORDER BY id ASC",
            (conv_id,),
        )
        self.assertEqual(len(msgs), 4)
        self.assertEqual(
            [(m[1], m[2]) for m in msgs],
            [
                ("user", "Spent 300 on lunch"),
                ("assistant", res1.json()["response"]),
                ("user", "What is my total spending?"),
                ("assistant", res2.json()["response"]),
            ],
        )

    def test_failed_save_logs_and_still_returns_reply(self) -> None:
        add_transaction(
            {
                "description": "Salary",
                "amount": 50000,
                "type": "income",
                "category": "Income",
                "frequency": "recurring",
                "date": "2026-12-01",
            }
        )
        conv_id = "conv-save-failure"
        payload = {"intent": "question", "transactions": []}

        with patch("main.run_analyzer", return_value=json.dumps(payload)), patch(
            "main.advise", return_value="All good!"
        ), patch("main.save_chat_turn", side_effect=RuntimeError("db locked")), patch(
            "main._log_step_failure"
        ) as mock_log:
            res = self.client.post(
                "/chat",
                json={"message": "How am I doing?", "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["response"], "All good!")
        mock_log.assert_called_once()
        self.assertEqual(mock_log.call_args.args[0], "chat_history_save")

    def test_get_conversations_ordering_and_limit(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("conv-old", "Oldest", "2026-12-19T08:00:00+05:30", "2026-12-19T08:00:00+05:30"),
            )
            conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("conv-mid", "Middle", "2026-12-19T08:30:00+05:30", "2026-12-19T09:00:00+05:30"),
            )
            conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("conv-new", "Newest", "2026-12-19T08:45:00+05:30", "2026-12-19T10:00:00+05:30"),
            )
            conn.commit()
        finally:
            conn.close()

        res_all = self.client.get("/conversations")
        self.assertEqual(res_all.status_code, 200)
        items = res_all.json()
        self.assertEqual([item["id"] for item in items], ["conv-new", "conv-mid", "conv-old"])
        self.assertEqual(set(items[0].keys()), {"id", "title", "updated_at"})

        res_limited = self.client.get("/conversations?limit=2")
        self.assertEqual(res_limited.status_code, 200)
        self.assertEqual(
            [item["id"] for item in res_limited.json()],
            ["conv-new", "conv-mid"],
        )

    def test_get_conversation_detail_with_and_without_pending_workflow_and_404(self) -> None:
        # Unknown conversation -> 404
        res_404 = self.client.get("/conversations/does-not-exist")
        self.assertEqual(res_404.status_code, 404)

        # With pending workflow
        conv_pending = "conv-with-pending"
        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "affordability", "amount": None}),
        ):
            chat_res = self.client.post(
                "/chat",
                json={"message": "Can I afford a laptop?", "conversation_id": conv_pending},
            )
        self.assertEqual(chat_res.status_code, 200)
        self.assertEqual(chat_res.json().get("pending_workflow"), "affordability_amount")

        detail_pending = self.client.get(f"/conversations/{conv_pending}")
        self.assertEqual(detail_pending.status_code, 200)
        data = detail_pending.json()
        self.assertEqual(data["id"], conv_pending)
        self.assertEqual(data["title"], "Can I afford a laptop?")
        self.assertEqual(data["pending_workflow"], "affordability_amount")
        self.assertEqual(len(data["messages"]), 2)
        self.assertEqual(data["messages"][0]["role"], "user")
        self.assertIsNone(data["messages"][0]["pending_workflow"])
        self.assertEqual(data["messages"][1]["role"], "assistant")
        self.assertEqual(data["messages"][1]["pending_workflow"], "affordability_amount")
        self.assertEqual(
            set(data["messages"][0].keys()),
            {"id", "role", "content", "pending_workflow", "created_at"},
        )

        # Without pending workflow (null)
        conv_plain = "conv-no-pending"
        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "question", "transactions": []}),
        ), patch("main.advise", return_value="Summary here."):
            self.client.post(
                "/chat",
                json={"message": "Show summary", "conversation_id": conv_plain},
            )

        detail_plain = self.client.get(f"/conversations/{conv_plain}")
        self.assertEqual(detail_plain.status_code, 200)
        self.assertIsNone(detail_plain.json()["pending_workflow"])

    def test_get_conversation_readonly_lookup_does_not_extend_or_consume_workflow(self) -> None:
        conv_id = "conv-ttl-check"
        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "affordability", "amount": None}),
        ):
            self.client.post(
                "/chat",
                json={"message": "Can I afford a bike?", "conversation_id": conv_id},
            )

        wf_before = main.pending_workflows.get(conv_id)
        self.assertIsNotNone(wf_before)
        original_created_at = wf_before.created_at

        # GET /conversations/{id} must not consume or refresh created_at
        detail = self.client.get(f"/conversations/{conv_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["pending_workflow"], "affordability_amount")

        wf_after = main.pending_workflows.get(conv_id)
        self.assertIsNotNone(wf_after)
        self.assertEqual(wf_after.created_at, original_created_at)

        # Simulate TTL expiry by backdating created_at beyond PENDING_WORKFLOW_TTL
        wf_after.created_at = datetime.now(timezone.utc) - PENDING_WORKFLOW_TTL - timedelta(seconds=5)
        expired_detail = self.client.get(f"/conversations/{conv_id}")
        self.assertEqual(expired_detail.status_code, 200)
        self.assertIsNone(expired_detail.json()["pending_workflow"])

    def test_delete_conversation_removes_messages_pending_workflow_and_returns_404(self) -> None:
        res_404 = self.client.delete("/conversations/missing-conv")
        self.assertEqual(res_404.status_code, 404)

        conv_id = "conv-to-delete"
        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "affordability", "amount": None}),
        ):
            self.client.post(
                "/chat",
                json={"message": "Can I afford a phone?", "conversation_id": conv_id},
            )

        self.assertIsNotNone(main.pending_workflows.get(conv_id))

        del_res = self.client.delete(f"/conversations/{conv_id}")
        self.assertEqual(del_res.status_code, 200)

        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(
            self._query_db("SELECT id FROM conversations WHERE id = ?", (conv_id,)),
            [],
        )
        self.assertEqual(
            self._query_db("SELECT id FROM chat_messages WHERE conversation_id = ?", (conv_id,)),
            [],
        )
        self.assertEqual(self.client.get(f"/conversations/{conv_id}").status_code, 404)

    def test_reset_wipes_everything_including_chat_and_pending_workflows(self) -> None:
        add_transaction(
            {
                "description": "Salary",
                "amount": 50000,
                "type": "income",
                "category": "Income",
                "frequency": "recurring",
                "date": "2026-12-01",
            }
        )
        add_budget("Food", 5000)
        add_goal("Emergency", 20000, 1000, "2027-01-01")

        conv_id = "conv-reset-check"
        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "affordability", "amount": None}),
        ):
            self.client.post(
                "/chat",
                json={"message": "Can I afford a watch?", "conversation_id": conv_id},
            )

        self.assertIsNotNone(main.pending_workflows.get(conv_id))
        self.assertEqual(
            len(self._query_db("SELECT id FROM conversations")),
            1,
        )
        self.assertEqual(
            len(self._query_db("SELECT id FROM chat_messages")),
            2,
        )

        reset_res = self.client.post("/reset")
        self.assertEqual(reset_res.status_code, 200)

        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(self._query_db("SELECT id FROM transactions"), [])
        self.assertEqual(self._query_db("SELECT id FROM budgets"), [])
        self.assertEqual(self._query_db("SELECT id FROM goals"), [])
        self.assertEqual(self._query_db("SELECT id FROM conversations"), [])
        self.assertEqual(self._query_db("SELECT id FROM chat_messages"), [])

    def test_chat_response_shape_unchanged(self) -> None:
        conv_id = "conv-shape-check"
        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "question", "transactions": []}),
        ), patch("main.advise", return_value="Shape reply"):
            res_normal = self.client.post(
                "/chat",
                json={"message": "Hello?", "conversation_id": conv_id},
            )
        self.assertEqual(res_normal.status_code, 200)
        self.assertEqual(set(res_normal.json().keys()), {"response", "plan", "conversation_id"})

        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "affordability", "amount": None}),
        ):
            res_pending = self.client.post(
                "/chat",
                json={"message": "Can I afford a car?", "conversation_id": conv_id},
            )
        self.assertEqual(res_pending.status_code, 200)
        self.assertEqual(
            set(res_pending.json().keys()),
            {"response", "awaiting_affordability_amount", "pending_workflow", "conversation_id"},
        )

    def test_history_never_reaches_run_analyzer_or_advise(self) -> None:
        add_transaction(
            {
                "description": "Salary",
                "amount": 50000,
                "type": "income",
                "category": "Income",
                "frequency": "recurring",
                "date": "2026-12-01",
            }
        )
        conv_id = "conv-no-history-to-llm"
        turn1_msg = "FIRST_TURN_SECRET_MARKER_12345"
        turn2_msg = "How much did I spend?"

        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "question", "transactions": []}),
        ), patch("main.advise", return_value="FIRST_TURN_ASSISTANT_MARKER_67890"):
            self.client.post(
                "/chat",
                json={"message": turn1_msg, "conversation_id": conv_id},
            )

        with patch(
            "main.run_analyzer",
            return_value=json.dumps({"intent": "question", "transactions": []}),
        ) as mock_analyzer, patch(
            "main.advise", return_value="Second turn reply"
        ) as mock_advise:
            res = self.client.post(
                "/chat",
                json={"message": turn2_msg, "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        mock_analyzer.assert_called_once_with(turn2_msg, main.llm)
        mock_advise.assert_called_once()
        advise_args = mock_advise.call_args.args
        self.assertEqual(advise_args[0], turn2_msg)
        self.assertNotIn(turn1_msg, repr(advise_args))
        self.assertNotIn("FIRST_TURN_ASSISTANT_MARKER_67890", repr(advise_args))


if __name__ == "__main__":
    unittest.main()
