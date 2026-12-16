"""Keep sidebar rows consistent through theme and zoom changes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from desktop_agent.application.settings_service import SettingsService
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow


class SidebarHeightTests(unittest.TestCase):
    def test_rows_match_settings_button_after_theme_and_zoom_changes(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock())
            settings = SettingsWindow(service, audio, diagnostics)
            window = ResponseWindow(appearance_provider=lambda: settings.appearance_combo.currentData())
            window.set_settings_view(settings)
            window.conversation_list.addItem("Example")
            window.show()
            window._page_stack.setCurrentWidget(settings)
            try:
                for theme in ("light", "dark"):
                    settings.appearance_combo.setCurrentIndex(settings.appearance_combo.findData(theme))
                    for zoom in (0.8, 1.0, 1.3):
                        window._set_zoom(zoom)
                        settings._apply_appearance()
                        app.processEvents()
                        expected = window.settings_button.sizeHint().height()
                        self.assertEqual(window.conversation_list.sizeHintForRow(0), expected)
                        for button in settings._settings_navigation.buttons():
                            self.assertEqual(button.minimumHeight(), expected)
                            self.assertEqual(button.maximumHeight(), expected)
            finally:
                window._settings_page = None
                settings.close()
                window.close()


if __name__ == "__main__":
    unittest.main()
