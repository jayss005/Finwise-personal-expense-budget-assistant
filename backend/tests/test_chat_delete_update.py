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
    get_goals,
    get_transactions,
)


class ChatDeleteUpdateTests(unittest.TestCase):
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

    def _seed_transaction(self) -> int:
        add_transaction(
            {
                "description": "Coffee",
                "amount": 250,
                "type": "expense",
                "category": "Food",
                "frequency": "one_time",
                "date": "2026-11-15",
            }
        )
        return get_transactions()[0]["id"]

    def _seed_goal(self) -> int:
        add_goal("Laptop", 150000, current=25000, deadline="2027-01-01")
        return get_goals()[0]["id"]

    def test_chat_delete_shows_entry_and_deletes_only_after_yes(self) -> None:
        tx_id = self._seed_transaction()
        conv_id = "conv-del-yes"
        payload = {"intent": "delete", "transaction_id": tx_id}

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={"message": f"delete transaction {tx_id}", "conversation_id": conv_id},
            )

        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertEqual(first_body.get("pending_workflow"), "delete_confirmation")
        self.assertIn("Coffee", first_body["response"])
        self.assertIn("250", first_body["response"])
        self.assertEqual(len(get_transactions()), 1)

        second = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(second.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertEqual(len(get_transactions()), 0)

    def test_chat_delete_no_and_cancel_keep_entry_and_other_reasks(self) -> None:
        tx_id = self._seed_transaction()
        payload = {"intent": "delete", "transaction_id": tx_id}

        for reply in ("no", "cancel"):
            conv_id = f"conv-del-{reply}"
            with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
                first = self.client.post(
                    "/chat",
                    json={"message": f"delete transaction {tx_id}", "conversation_id": conv_id},
                )
            self.assertEqual(first.json().get("pending_workflow"), "delete_confirmation")

            second = self.client.post(
                "/chat",
                json={"message": reply, "conversation_id": conv_id},
            )
            self.assertEqual(second.status_code, 200)
            self.assertIsNone(main.pending_workflows.get(conv_id))
            self.assertEqual(len(get_transactions()), 1)

        conv_reask = "conv-del-reask"
        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={"message": f"delete transaction {tx_id}", "conversation_id": conv_reask},
            )
        self.assertEqual(first.json().get("pending_workflow"), "delete_confirmation")

        reask = self.client.post(
            "/chat",
            json={"message": "maybe later", "conversation_id": conv_reask},
        )
        self.assertEqual(reask.status_code, 200)
        self.assertEqual(reask.json().get("pending_workflow"), "delete_confirmation")
        self.assertEqual(len(get_transactions()), 1)

        confirm = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_reask},
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_reask))
        self.assertEqual(len(get_transactions()), 0)

    def test_chat_delete_missing_id_returns_not_found(self) -> None:
        conv_id = "conv-del-missing"
        payload = {"intent": "delete", "transaction_id": 9999}

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "delete transaction 9999", "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body.get("pending_workflow"))
        self.assertIn("not found", body["response"].lower())

    def test_chat_update_partial_fields_preserves_existing_fields(self) -> None:
        tx_id = self._seed_transaction()
        conv_id = "conv-upd-ok"
        payload = {
            "intent": "update",
            "transaction_id": tx_id,
            "update": {"amount": 300},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": f"update transaction {tx_id} amount to 300", "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        self.assertIn("updated", res.json()["response"].lower())
        updated_tx = get_transactions()[0]
        self.assertEqual(updated_tx["amount"], 300)
        self.assertEqual(updated_tx["description"], "Coffee")
        self.assertEqual(updated_tx["category"], "Food")
        self.assertEqual(updated_tx["frequency"], "one_time")

    def test_chat_update_missing_id_returns_not_found(self) -> None:
        conv_id = "conv-upd-missing"
        payload = {
            "intent": "update",
            "transaction_id": 9999,
            "update": {"amount": 300},
        }

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            res = self.client.post(
                "/chat",
                json={"message": "update transaction 9999 amount to 300", "conversation_id": conv_id},
            )

        self.assertEqual(res.status_code, 200)
        self.assertIn("not found", res.json()["response"].lower())

    def test_http_404_for_missing_transaction_put_delete_and_goal_delete(self) -> None:
        put_res = self.client.put("/transactions/9999", json={"amount": 300})
        self.assertEqual(put_res.status_code, 404)

        del_tx_res = self.client.delete("/transactions/9999")
        self.assertEqual(del_tx_res.status_code, 404)

        del_goal_res = self.client.delete("/goals/9999")
        self.assertEqual(del_goal_res.status_code, 404)

    def test_http_200_for_existing_transaction_put_delete_and_goal_delete(self) -> None:
        tx_id = self._seed_transaction()
        goal_id = self._seed_goal()

        put_res = self.client.put(f"/transactions/{tx_id}", json={"amount": 350})
        self.assertEqual(put_res.status_code, 200)

        del_tx_res = self.client.delete(f"/transactions/{tx_id}")
        self.assertEqual(del_tx_res.status_code, 200)
        self.assertEqual(len(get_transactions()), 0)

        del_goal_res = self.client.delete(f"/goals/{goal_id}")
        self.assertEqual(del_goal_res.status_code, 200)
        self.assertEqual(len(get_goals()), 0)

    def test_chat_delete_row_already_removed_before_confirming_returns_not_found(self) -> None:
        tx_id = self._seed_transaction()
        conv_id = "conv-del-race"
        payload = {"intent": "delete", "transaction_id": tx_id}

        with patch.object(main, "run_analyzer", return_value=json.dumps(payload)):
            first = self.client.post(
                "/chat",
                json={"message": f"delete transaction {tx_id}", "conversation_id": conv_id},
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json().get("pending_workflow"), "delete_confirmation")

        del_res = self.client.delete(f"/transactions/{tx_id}")
        self.assertEqual(del_res.status_code, 200)

        confirm = self.client.post(
            "/chat",
            json={"message": "yes", "conversation_id": conv_id},
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertIsNone(main.pending_workflows.get(conv_id))
        self.assertIn("not found", confirm.json()["response"].lower())
