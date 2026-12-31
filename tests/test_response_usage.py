"""Critical checks for per-response provider usage."""

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from desktop_agent.infrastructure.voice_request_diagnostics import LocalVoiceRequestDiagnostics
from desktop_agent.ui.response_window import ResponseWindow


class ResponseUsageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_sums_reported_counts_and_marks_missing_values(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = LocalVoiceRequestDiagnostics(Path(directory))
            request_id = "20261216T123456_123456_abcdef1234"
            (Path(directory) / request_id).mkdir()
            diag.record_usage(request_id, "plan", "model", {"input_tokens": 100, "output_tokens": 20})
            diag.record_usage(request_id, "vision", "model", {"input_tokens": 30})
            self.assertEqual(diag.request_usage(request_id), {
                "input_tokens": 130, "output_tokens": 20, "incomplete": True,
            })

    def test_usage_is_attached_to_matching_response(self):
        window = ResponseWindow()
        try:
            window.set_request_usage_provider(lambda request_id: {
                "input_tokens": 130, "output_tokens": 20, "incomplete": False,
            })
            window.begin_activity("request", "hello")
            window._render_messages((("user", "hello"), ("assistant", "answer")))
            window.finish_activity("request")
            response = window._activity_records["temporary"][0]["_usage_widget"]
            self.assertIn("130", response.usage_label.text())
            self.assertIn("20", response.usage_label.text())
            self.assertFalse(response.usage_label.isHidden())
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
