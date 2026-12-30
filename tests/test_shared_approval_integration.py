"""Permission choices stay synchronized across the two shared entry points."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QPushButton
from desktop_agent.application.settings_service import SettingsService
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow


class SharedApprovalIntegrationTests(unittest.TestCase):
    def test_cancel_confirm_and_sync_both_entry_points(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock())
            settings = SettingsWindow(service, audio, diagnostics)
            window = ResponseWindow()
            window.set_settings_view(settings)
            settings.approval_mode_saved.connect(window.set_approval_mode)
            window.approval_mode_selected.connect(settings.save_approval_mode)
            try:
                combo = settings.approval_mode_combo
                menu = combo.approval_menu
                self.assertEqual(service.load().approval_mode, "autonomous")
                self.assertEqual(combo.currentText(), "Auto Approve")
                settings.save_approval_mode("ask")
                self.assertEqual(service.load().approval_mode, "ask")
                for answer in (False, True):
                    menu.configure(combo.currentData(), True)
                    full = next(x for x in menu.findChildren(QPushButton, "approvalOption") if x.accessibleName() == "Auto Approve")
                    with patch("desktop_agent.ui.full_access_dialog.confirm_full_access", return_value=answer), patch(
                        "desktop_agent.ui.approval_menu.QTimer.singleShot", side_effect=lambda _delay, callback: callback()
                    ):
                        full.click()
                    expected = "autonomous" if answer else "ask"
                    self.assertEqual(service.load().approval_mode, expected)
                    self.assertEqual(combo.currentData(), expected)
                    self.assertEqual(window._approval_mode, expected)
                settings.save_approval_mode("ask")
                full = next(x for x in window.approval_menu.findChildren(QPushButton, "approvalOption") if x.accessibleName() == "Auto Approve")
                with patch("desktop_agent.ui.full_access_dialog.confirm_full_access", return_value=True), patch(
                    "desktop_agent.ui.approval_menu.QTimer.singleShot", side_effect=lambda _delay, callback: callback()
                ):
                    full.click()
                self.assertEqual((service.load().approval_mode, combo.currentData(), window._approval_mode), ("autonomous",) * 3)
            finally:
                window._settings_page = None
                settings.close()
                window.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
