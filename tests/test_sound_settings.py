"""Sound preferences apply to all cues and retain the activation preference."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from threading import Event
from PySide6.QtWidgets import QApplication, QWidget
from desktop_agent.application.settings_service import SettingsService
from desktop_agent.application.sound_policy import SoundPolicy
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.settings_window import SettingsWindow
from desktop_agent.ui.action_approval import ActionApprovalPrompt, _PendingApproval


class SoundSettingsTests(unittest.TestCase):
    def test_policy_reads_latest_settings_for_every_cue(self):
        settings = SimpleNamespace(sounds_enabled=True, activation_sound_enabled=False)
        policy = SoundPolicy(lambda: settings)
        self.assertFalse(policy.enabled("activation"))
        for cue in ("permission", "completed", "error"):
            self.assertTrue(policy.enabled(cue))
        settings.sounds_enabled = False
        for cue in ("activation", "permission", "completed", "error"):
            self.assertFalse(policy.enabled(cue))
        settings.sounds_enabled = True
        self.assertFalse(policy.enabled("activation"))
        self.assertTrue(policy.enabled("permission"))

    def test_permission_sound_obeys_live_master_setting(self):
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        window.show_workspace = Mock()
        window.show_approval_card = Mock()
        window.clear_approval_card = Mock()
        enabled = [False]
        prompt = ActionApprovalPrompt(window, lambda _title: None, lambda: enabled[0])
        with patch("desktop_agent.platform.windows.sounds.play_feedback_sound") as play:
            for value in (False, True):
                enabled[0] = value
                request = _PendingApproval("Click", "detail", Event(), None)
                prompt._show_request(request)
                if value:
                    play.assert_called_once_with("permission")
                else:
                    play.assert_not_called()
                prompt._finish(request, False)
        window.close()
        app.processEvents()

    @patch.object(SettingsWindow, "_refresh_model_catalog")
    def test_master_toggle_persists_without_losing_activation_choice(self, _refresh):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secure, audio, diagnostics = Mock(), Mock(), Mock()
            secure.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secure, Mock())
            window = SettingsWindow(service, audio, diagnostics)
            try:
                self.assertTrue(window.sounds_enabled_checkbox.isChecked())
                window.sound_checkbox.setChecked(False)
                window.sounds_enabled_checkbox.setChecked(False)
                self.assertFalse(window.sound_checkbox.isEnabled())
                self.assertTrue(window._save_settings())
                saved = service.load()
                self.assertFalse(saved.sounds_enabled)
                self.assertFalse(saved.activation_sound_enabled)
                window.sounds_enabled_checkbox.setChecked(True)
                self.assertTrue(window.sound_checkbox.isEnabled())
                self.assertFalse(window.sound_checkbox.isChecked())
                self.assertTrue(window._save_settings())
                self.assertTrue(service.load().sounds_enabled)
                self.assertFalse(service.load().activation_sound_enabled)
            finally:
                window._auto_save_timer.stop()
                window.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
