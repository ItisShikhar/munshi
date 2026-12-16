import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from desktop_agent import i18n
from desktop_agent.application.settings_service import SettingsService
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.language_controls import connect_language_controls
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow


class LanguageSelectionTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        i18n.set_language("en")
        i18n.install_translation(self.app)

    def tearDown(self):
        i18n.set_language("system")
        i18n.reload_catalogs()

    def test_menu_and_settings_switch_live_and_preserve_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = JsonSettingsRepository(Path(directory) / "settings.json")
            secret = Mock()
            secret.get.return_value = None
            service = SettingsService(repo, secret, Mock())
            audio, diagnostics = Mock(), Mock()
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError("unavailable")
            settings = SettingsWindow(service, audio, diagnostics)
            window = ResponseWindow(conversation_history=Mock(), appearance_provider=lambda: "dark")
            connect_language_controls(settings, window, "system")
            try:
                window._render_messages(())
                window.language_selected.emit("hi")
                self.assertEqual(repo.load().language, "hi")
                self.assertEqual(settings.language_combo.currentData(), "hi")
                self.assertTrue(window._language_actions["hi"].isChecked())
                self.assertEqual(window.new_chat_button.text(), "नई चैट")
                self.assertEqual(settings._settings_navigation.button(0).text(), "प्राथमिकताएं")
                self.assertNotEqual(
                    window.request_input.placeholderText(), "Ask Munshi to help with a task..."
                )
                self.assertEqual(QCoreApplication.translate("Munshi", "New chat"), "नई चैट")
                for code, expected in (
                    ("es", "Nuevo chat"),
                    ("fr", "Nouvelle discussion"),
                    ("ko", "새 채팅"),
                    ("ja", "新しいチャット"),
                    ("en", "New chat"),
                ):
                    settings.language_combo.setCurrentIndex(settings.language_combo.findData(code))
                    settings.language_combo.activated.emit(settings.language_combo.currentIndex())
                    self.assertEqual(window.new_chat_button.text(), expected)
                    self.assertTrue(window._language_actions[code].isChecked())
                    self.assertEqual(repo.load().language, code)
                self.assertEqual(settings._settings_navigation.button(0).text(), "Preferences")
                self.assertEqual(repo.load().appearance, "system")
            finally:
                settings.close()
                window.close()
                self.app.processEvents()


    def test_user_catalog_overrides_and_invalid_placeholders_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundled, user = root / "bundled", root / "user"
            bundled.mkdir()
            user.mkdir()
            (bundled / "en.json").write_text(
                json.dumps({"Hello {name}": "Hello {name}", "New chat": "New chat"}),
                encoding="utf-8",
            )
            (bundled / "de.json").write_text(
                json.dumps({"__language_name__": "Deutsch", "Hello {name}": "Hallo {name}"}),
                encoding="utf-8",
            )
            catalog = user / "de.json"
            catalog.write_text(
                json.dumps({"New chat": "Neue Unterhaltung", "Hello {name}": "Hallo"}),
                encoding="utf-8",
            )
            with (
                patch.object(i18n, "_CATALOG_DIRECTORY", bundled),
                patch.object(i18n, "user_catalog_directory", return_value=user),
            ):
                i18n.reload_catalogs()
                i18n.set_language("de")
                self.assertEqual(i18n.translate("New chat"), "Neue Unterhaltung")
                self.assertEqual(i18n.translate("Hello {name}", name="A"), "Hallo A")
                catalog.write_text(json.dumps({"New chat": "Neuer Chat"}), encoding="utf-8")
                i18n.reload_catalogs()
                self.assertEqual(i18n.translate("New chat"), "Neuer Chat")
        i18n.set_language("system")


if __name__ == "__main__":
    unittest.main()
