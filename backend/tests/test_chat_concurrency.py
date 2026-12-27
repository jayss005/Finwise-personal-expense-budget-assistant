from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import database.db as db_module  # noqa: E402
import main  # noqa: E402
from database.operations import get_transactions, list_conversations  # noqa: E402
from date_utils import today_ist  # noqa: E402


class ChatConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()

    def tearDown(self) -> None:
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def test_20_parallel_chat_requests_have_no_lost_writes_or_lock_errors(self) -> None:
        def send_request(index: int) -> tuple[int, str]:
            client = TestClient(main.app)
            res = client.post(
                "/chat",
                json={
                    "message": f"spent {100 + index} on item {index}",
                    "conversation_id": f"conc_test_{index:02d}",
                },
            )
            return res.status_code, res.text

        def fake_analyzer(message: str, _llm) -> str:
            idx = int(message.rsplit(" ", 1)[-1])
            return json.dumps(
                {
                    "intent": "add_transaction",
                    "transactions": [
                        {
                            "description": f"Item {idx}",
                            "amount": 100 + idx,
                            "type": "expense",
                            "category": "food",
                            "date": str(today_ist())[:10],
                        }
                    ],
                }
            )

        with patch.object(main, "run_analyzer", side_effect=fake_analyzer):
            with ThreadPoolExecutor(max_workers=20) as executor:
                results = list(executor.map(send_request, range(20)))

        failures = [(idx, status, body) for idx, (status, body) in enumerate(results) if status != 200]
        self.assertEqual(failures, [])
        self.assertEqual(len(get_transactions()), 20)
        self.assertEqual(len(list_conversations(limit=50)), 20)


if __name__ == "__main__":
    unittest.main()
