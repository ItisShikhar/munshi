"""The companion selector represents and preserves the existing saved settings."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from desktop_agent.application.settings_service import SettingsService
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.settings_window import SettingsWindow


class CompanionSettingTests(unittest.TestCase):
    def test_combined_modes_persist_and_reopen(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock())
            window = SettingsWindow(service, audio, diagnostics)
            try:
                combo = window.cursor_companion_combo
                self.assertEqual([combo.itemData(i) for i in range(combo.count())], ["off", "active", "always"])
                self.assertEqual(combo.currentData(), "active")
                for mode, style, visibility in (
                    ("always", "mascot", "always"),
                    ("off", "off", "always"),
                    ("active", "mascot", "active"),
                ):
                    combo.setCurrentIndex(combo.findData(mode))
                    self.assertTrue(window._save_settings())
                    saved = service.load()
                    self.assertEqual((saved.cursor_companion, saved.cursor_companion_visibility), (style, visibility))
                    reopened = SettingsWindow(service, audio, diagnostics)
                    try:
                        self.assertEqual(reopened.cursor_companion_combo.currentData(), mode)
                    finally:
                        reopened.close()
                        app.processEvents()
            finally:
                window.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
