"""Settings controls size model menus and expose accessible icon actions."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from desktop_agent.application.settings_service import SettingsService
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.settings import AppSettings
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.settings_controls import MODEL_CAPABILITY_ROLE
from desktop_agent.ui.settings_window import SettingsWindow


class SettingsControlTests(unittest.TestCase):
    def test_transcription_platform_can_differ_from_planner(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock())
            settings = SettingsWindow(service, audio, diagnostics)
            try:
                settings.transcription_provider_combo.setCurrentIndex(settings.transcription_provider_combo.findData("openai"))
                settings._on_transcription_provider_changed()
                index = settings.transcription_model_combo.findData("gpt-live-transcribe")
                self.assertGreaterEqual(index, 0)
                settings.transcription_model_combo.setCurrentIndex(index)
                self.assertTrue(settings._save_settings())
                saved = service.load()
                self.assertEqual(saved.transcription_provider, Provider.OPENAI)
                self.assertEqual(saved.transcription_model_for(Provider.OPENAI), "gpt-live-transcribe")
                self.assertEqual(saved.selected_provider, Provider.OPENROUTER)
            finally:
                settings._auto_save_timer.stop()
                settings.deleteLater()
                app.processEvents()

    def test_custom_model_defaults_follow_provider_and_preserve_edits(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            settings = SettingsWindow(SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock()), audio, diagnostics)
            defaults = AppSettings.from_persisted_payload({})
            try:
                for provider in (Provider.OPENROUTER, Provider.OPENAI):
                    with QSignalBlocker(settings.provider_combo), QSignalBlocker(settings.transcription_provider_combo):
                        settings.provider_combo.setCurrentIndex(settings.provider_combo.findData(provider.value))
                        settings.transcription_provider_combo.setCurrentIndex(
                            settings.transcription_provider_combo.findData(provider.value)
                        )
                    settings._populate_provider_models(provider)
                    for combo, expected in (
                        (settings.model_combo, defaults.model_for(provider)),
                        (settings.verification_model_combo, defaults.default_verification_model_for(provider)),
                        (settings.transcription_model_combo, defaults.transcription_model_for(provider)),
                    ):
                        combo.setCurrentIndex(combo.findData("__custom__"))
                        editor = settings._custom_model_fields[combo][0]
                        self.assertEqual(editor.text(), expected)
                        custom = "custom/model" if provider == Provider.OPENROUTER else "custom-model"
                        editor.setText(custom)
                        combo.setCurrentIndex(0)
                        combo.setCurrentIndex(combo.findData("__custom__"))
                        self.assertEqual(editor.text(), custom)
            finally:
                settings._auto_save_timer.stop()
                settings.deleteLater()
                app.processEvents()

    def test_icon_model_custom_picker_and_saved_selection(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock())
            settings = SettingsWindow(service, audio, diagnostics)
            settings.resize(1000, 800)
            settings.show()
            settings._settings_pages.setCurrentIndex(5)
            try:
                settings.icon_model_combo.setCurrentIndex(settings.icon_model_combo.findData("custom"))
                QTest.qWait(100)
                self.assertEqual(settings.icon_model_repository.text(), "shikhar-cs-eng/dekho-ui-clip")
                controls = settings.icon_model_controls
                self.assertGreaterEqual(controls.height(), controls.layout().sizeHint().height())
                settings.icon_model_repository.setText("owner/model")
                self.assertTrue(settings._save_settings())
                self.assertEqual(service.load().icon_model_source, "custom")
                self.assertEqual(service.load().icon_model_repository, "owner/model")
            finally:
                settings._auto_save_timer.stop()
                settings.deleteLater()
                app.processEvents()

    @patch.object(SettingsWindow, "_refresh_model_catalog")
    def test_refresh_action_and_transcription_menu_width(self, _refresh_catalog):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            settings = SettingsWindow(SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock()), audio, diagnostics)
            settings.resize(1050, 850)
            settings.show()
            settings._settings_pages.setCurrentIndex(1)
            QTest.qWait(100)
            try:
                refresh = settings.refresh_microphones_button
                self.assertEqual(refresh.text(), "")
                self.assertEqual(refresh.toolTip(), "Refresh")
                self.assertEqual(refresh.accessibleName(), "Refresh")
                audio.list_available.reset_mock()
                refresh.click()
                audio.list_available.assert_called_once()
                combo = settings.transcription_model_combo
                combo.showPopup()
                QTest.qWait(100)
                view = combo.view()
                index = combo.currentIndex()
                rect = view.visualRect(combo.model().index(index, 0))
                capability = combo.itemData(index, MODEL_CAPABILITY_ROLE) or 0
                reserved = 12 + 30 + (capability * 13 + 8 if capability else 0)
                self.assertGreaterEqual(rect.width() - reserved, view.fontMetrics().horizontalAdvance(combo.currentText()))
                self.assertLess(view.window().width(), 520)
                combo.hidePopup()
            finally:
                settings.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
