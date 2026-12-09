from __future__ import annotations

import contextlib
import io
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
from database.operations import add_transaction  # noqa: E402


class ErrorLoggingTests(unittest.TestCase):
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

    def test_analyzer_failure_logs_step_and_exception_class_without_secret(self) -> None:
        with (
            patch.object(main, "run_analyzer", side_effect=RuntimeError("bad SECRET-4821 input")),
            self.assertLogs("finwise", level="INFO") as logs,
        ):
            res = self.client.post(
                "/chat",
                json={"message": "I spent 500 on SECRET-4821", "conversation_id": "conv-log-1"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "I couldn't safely understand that request right now. "
            "Please try again with the amount and description included.",
        )
        joined = "\n".join(logs.output)
        self.assertIn("analyzer", joined.lower())
        self.assertIn("RuntimeError", joined)
        self.assertNotIn("SECRET-4821", joined)

    def test_validation_failure_logs_without_input_values(self) -> None:
        bad_payload = {
            "intent": "add_transaction",
            "transactions": [{"description": "SECRET-4821", "amount": -50, "type": "expense"}],
        }
        with (
            patch.object(main, "run_analyzer", return_value=json.dumps(bad_payload)),
            self.assertLogs("finwise", level="INFO") as logs,
        ):
            res = self.client.post(
                "/chat",
                json={"message": "I spent -50 on SECRET-4821", "conversation_id": "conv-log-2"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "I couldn't safely understand that request right now. "
            "Please try again with the amount and description included.",
        )
        joined = "\n".join(logs.output)
        self.assertIn("ValueError", joined)
        self.assertNotIn("SECRET-4821", joined)

    def test_advisor_failure_returns_fallback_and_logs_step(self) -> None:
        add_transaction({
            "description": "Salary",
            "amount": 50000,
            "type": "income",
            "category": "Income",
            "frequency": "one_time",
            "date": "2026-12-01",
        })
        with (
            patch.object(main, "run_analyzer", return_value=json.dumps({"intent": "analyze"})),
            patch.object(main, "advise", side_effect=RuntimeError("advisor SECRET-4821 boom")),
            self.assertLogs("finwise", level="INFO") as logs,
        ):
            res = self.client.post(
                "/chat",
                json={"message": "analyze SECRET-4821", "conversation_id": "conv-log-3"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["response"],
            "Your financial figures have been calculated, but I couldn't "
            "generate an explanation right now. Please try again shortly.",
        )
        joined = "\n".join(logs.output)
        self.assertIn("advisor", joined.lower())
        self.assertIn("RuntimeError", joined)
        self.assertNotIn("SECRET-4821", joined)

    def test_successful_request_logs_single_timing_line_and_nothing_on_stdout(self) -> None:
        add_transaction({
            "description": "Salary",
            "amount": 50000,
            "type": "income",
            "category": "Income",
            "frequency": "one_time",
            "date": "2026-12-01",
        })
        stdout_buf = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout_buf),
            patch.object(main, "run_analyzer", return_value=json.dumps({"intent": "analyze"})),
            patch.object(main, "advise", return_value="All good."),
            self.assertLogs("finwise", level="INFO") as logs,
        ):
            res = self.client.post(
                "/chat",
                json={"message": "analyze SECRET-4821", "conversation_id": "conv-log-4"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(stdout_buf.getvalue(), "")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("analyze", logs.output[0])
        self.assertIn("ms", logs.output[0].lower())
        self.assertNotIn("SECRET-4821", logs.output[0])


if __name__ == "__main__":
    unittest.main()
