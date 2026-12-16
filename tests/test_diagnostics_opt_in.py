"""Opt-in diagnostic persistence keeps live request activity available."""

import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock

from desktop_agent.domain.settings import AppSettings
from desktop_agent.infrastructure.voice_request_diagnostics import LocalVoiceRequestDiagnostics


class DiagnosticsOptInTests(unittest.TestCase):
    def test_default_off_keeps_activity_and_usage_in_memory(self):
        self.assertFalse(AppSettings().local_diagnostics_enabled)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "diagnostics"
            diagnostics = LocalVoiceRequestDiagnostics(root, enabled=False)
            listener = Mock()
            diagnostics.set_activity_listener(listener)
            try:
                request = diagnostics.begin_request()
                self.assertIsNone(diagnostics.request_directory(request))
                diagnostics.save_transcript(request, "private transcript")
                diagnostics.save_answer(request, "private response")
                diagnostics.record_event(request, "llm_call_started")
                diagnostics.record_usage(request, "plan", "model", {"input_tokens": 10, "output_tokens": 4})
                diagnostics.queue_model_exchange(request, "plan", {}, {"content": "working"})
                self.assertIsNone(diagnostics.save_image(request, b"image", "image/png", "snapshot.png", 1, 1))
                screenshots = [call.args[1] for call in listener.call_args_list if call.args[1].get("type") == "screenshot"]
                self.assertEqual(screenshots[0]["image_bytes"], b"image")
                self.assertIsNone(screenshots[0]["path"])
                self.assertEqual(diagnostics.request_usage(request)["input_tokens"], 10)
                self.assertEqual(diagnostics.usage_totals()["calls"], 1)
                diagnostics.record_event(request, "request_completed")
            finally:
                diagnostics.close()
            self.assertFalse(root.exists())

    def test_enabled_records_and_disabling_stops_later_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "diagnostics"
            diagnostics = LocalVoiceRequestDiagnostics(root, enabled=True)
            try:
                request = diagnostics.begin_request()
                folder = diagnostics.request_directory(request)
                diagnostics.save_transcript(request, "before")
                before = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
                diagnostics.set_enabled(False)
                diagnostics.save_answer(request, "after")
                diagnostics.save_image(request, b"image", "image/png", "after.png", 1, 1)
                diagnostics.record_event(request, "llm_call_started", content="after")
                diagnostics.record_usage(request, "plan", "model", {"input_tokens": 1, "output_tokens": 1})
                diagnostics.record_event(request, "request_completed")
                self.assertIsNone(diagnostics.request_directory(request))
                after = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
                self.assertEqual(before, after)
                diagnostics.set_enabled(True)
                next_request = diagnostics.begin_request()
                self.assertIsNotNone(diagnostics.save_transcript(next_request, "enabled"))
                diagnostics.record_event(next_request, "request_completed")
            finally:
                diagnostics.close()

    def test_queued_screenshot_does_not_write_after_disabling(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "diagnostics"
            diagnostics = LocalVoiceRequestDiagnostics(root, enabled=True)
            gate = Event()
            started = Event()
            try:
                request = diagnostics.begin_request()
                folder = diagnostics.request_directory(request)
                def block_worker():
                    started.set()
                    gate.wait(5)
                diagnostics._writer.submit(block_worker)
                self.assertTrue(started.wait(5))
                self.assertTrue(diagnostics.queue_artifact(
                    request,
                    lambda: diagnostics.save_image(request, b"image", "image/png", "queued.png", 1, 1),
                    optional_image=True,
                ))
                diagnostics.set_enabled(False)
                gate.set()
                diagnostics.close()
                self.assertFalse((folder / "queued.png").exists())
            finally:
                gate.set()
                diagnostics.close()

    def test_disabled_request_stays_in_memory_when_enabled_mid_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "diagnostics"
            diagnostics = LocalVoiceRequestDiagnostics(root, enabled=False)
            try:
                request = diagnostics.begin_request()
                diagnostics.set_enabled(True)
                self.assertIsNone(diagnostics.save_transcript(request, "private"))
                self.assertIsNone(diagnostics.request_directory(request))
                diagnostics.record_event(request, "request_completed")
            finally:
                diagnostics.close()
            self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
