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
from database.operations import get_transactions  # noqa: E402


class Fix2ErrorStatusCodesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self._original_db = db_module.DB
        db_module.DB = os.path.join(self._temp_dir.name, "test_finance.db")
        db_module.init_db()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        db_module.DB = self._original_db
        self._temp_dir.cleanup()

    def test_import_csv_non_csv_returns_400(self) -> None:
        res = self.client.post(
            "/import-csv",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json(), {"detail": "Please upload a CSV file."})

    def test_preview_csv_non_csv_returns_400(self) -> None:
        res = self.client.post(
            "/preview-csv",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json(), {"detail": "Please upload a CSV file."})

    def test_quick_analysis_preview_non_csv_returns_400(self) -> None:
        res = self.client.post(
            "/quick-analysis/preview",
            files={"file": ("statement.pdf", b"%PDF", "application/pdf")},
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "Quick Analysis currently supports CSV files only."},
        )

    def test_quick_analysis_report_empty_transactions_returns_400(self) -> None:
        res = self.client.post("/quick-analysis/report", json={"transactions": []})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "Upload a statement with at least one readable transaction first."},
        )

    def test_quick_analysis_insights_missing_report_returns_400(self) -> None:
        res = self.client.post("/quick-analysis/insights", json={"report": None})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "Generate a statement report before requesting insights."},
        )

    def test_quick_analysis_question_empty_question_returns_400(self) -> None:
        res = self.client.post(
            "/quick-analysis/question",
            json={"question": "   ", "report": {"transaction_count": 1}},
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "Enter a question about this statement."},
        )

    def test_quick_analysis_question_missing_report_returns_400(self) -> None:
        res = self.client.post(
            "/quick-analysis/question",
            json={"question": "How much did I spend?", "report": {}},
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "Generate a statement report before asking a question."},
        )

    def test_quick_analysis_question_affordability_without_amount_returns_400(self) -> None:
        analyzer_json = json.dumps({"intent": "affordability", "amount": None})
        with patch.object(main, "run_analyzer", return_value=analyzer_json):
            res = self.client.post(
                "/quick-analysis/question",
                json={
                    "question": "Can I afford a laptop?",
                    "report": {
                        "transaction_count": 1,
                        "income": 50000,
                        "expenses": 10000,
                        "savings": 5000,
                        "refunds": 0,
                        "available_balance": 35000,
                        "category_breakdown": [],
                        "largest_expenses": [],
                        "recurring_expenses": [],
                        "monthly_breakdown": [],
                        "undated_transactions": 0,
                    },
                },
            )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "Please include the purchase amount in your question."},
        )

    def test_quick_analysis_import_empty_transactions_returns_400(self) -> None:
        res = self.client.post("/quick-analysis/import", json={"transactions": []})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            res.json(),
            {"detail": "There are no new statement transactions to import."},
        )

    def test_success_paths_still_work(self) -> None:
        csv_bytes = b"date,description,amount\n2026-12-01,Coffee,-200\n2026-12-02,Salary,50000\n"

        prev = self.client.post(
            "/preview-csv",
            files={"file": ("stmt.csv", csv_bytes, "text/csv")},
        )
        self.assertEqual(prev.status_code, 200)
        self.assertEqual(prev.json()["new_transactions"], 2)

        imp = self.client.post(
            "/import-csv",
            files={"file": ("stmt.csv", csv_bytes, "text/csv")},
        )
        self.assertEqual(imp.status_code, 200)
        self.assertEqual(imp.json()["imported"], 2)
        self.assertEqual(len(get_transactions()), 2)

        qa_prev = self.client.post(
            "/quick-analysis/preview",
            files={"file": ("stmt.csv", csv_bytes, "text/csv")},
            data={"amount_direction": "positive_income"},
        )
        self.assertEqual(qa_prev.status_code, 200)
        analysis_txs = qa_prev.json()["analysis_transactions"]
        self.assertEqual(len(analysis_txs), 2)

        qa_rep = self.client.post(
            "/quick-analysis/report",
            json={"transactions": analysis_txs},
        )
        self.assertEqual(qa_rep.status_code, 200)
        report = qa_rep.json()
        self.assertEqual(report["transaction_count"], 2)

        with patch.object(main, "advise", return_value="Mocked insights"):
            qa_ins = self.client.post(
                "/quick-analysis/insights",
                json={"report": report},
            )
        self.assertEqual(qa_ins.status_code, 200)
        self.assertEqual(qa_ins.json()["insights"], "Mocked insights")

        with patch.object(main, "advise", return_value="Yes, you can afford it."):
            qa_q = self.client.post(
                "/quick-analysis/question",
                json={"question": "Can I afford 5000?", "report": report},
            )
        self.assertEqual(qa_q.status_code, 200)
        self.assertEqual(qa_q.json()["response"], "Yes, you can afford it.")

        qa_imp = self.client.post(
            "/quick-analysis/import",
            json={
                "transactions": [
                    {
                        "description": "Tea",
                        "amount": 50,
                        "type": "expense",
                        "date": "2026-12-03",
                    }
                ]
            },
        )
        self.assertEqual(qa_imp.status_code, 200)
        self.assertEqual(qa_imp.json()["imported"], 1)


if __name__ == "__main__":
    unittest.main()
