from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402


class ConfigModelTests(unittest.TestCase):
    def test_default_model_when_llm_model_unset(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LLM_MODEL", None)
            self.assertEqual(config.get_model_name(), "gemini/gemini-3.5-flash-lite")

    def test_override_model_when_llm_model_set(self) -> None:
        with patch.dict(os.environ, {"LLM_MODEL": "gemini/gemini-2.5-flash"}, clear=False):
            self.assertEqual(config.get_model_name(), "gemini/gemini-2.5-flash")

    def test_blank_or_whitespace_falls_back_to_default(self) -> None:
        for blank in ("", "   ", "\t\n "):
            with self.subTest(blank=blank):
                with patch.dict(os.environ, {"LLM_MODEL": blank}, clear=False):
                    self.assertEqual(config.get_model_name(), "gemini/gemini-3.5-flash-lite")

    def test_whitespace_around_model_is_stripped(self) -> None:
        with patch.dict(os.environ, {"LLM_MODEL": "  gemini/gemini-2.5-pro \n"}, clear=False):
            self.assertEqual(config.get_model_name(), "gemini/gemini-2.5-pro")


if __name__ == "__main__":
    unittest.main()
