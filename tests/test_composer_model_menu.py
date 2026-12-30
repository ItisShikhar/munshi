"""Regression coverage for composer model choices and request isolation."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QSlider

from desktop_agent.application.usage_context import model_overrides_context
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.infrastructure.pending_requests import load_pending, save_pending
from desktop_agent.infrastructure.providers.langchain_action_planner import LangChainActionPlanner
from desktop_agent.infrastructure.providers.openrouter_decisions import OpenRouterDecisions
from desktop_agent.ui.composer_model_menu import ComposerModelMenu
from desktop_agent.ui.voice_request_controller import _TextProcessWorker


class ComposerModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_composer_choices_survive_reopening_pending_state(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = JsonSettingsRepository(Path(directory) / "settings.json")
            path = Path(directory) / "pending_requests.sqlite3"
            controller = SimpleNamespace(
                _queued_text_requests=[("queued", "Already queued")],
                _queued_models={"queued": {"planner": "openai/gpt-6.1-terra"}},
                _queued_selections={}, _floating_text_ids=set(), _sync_request_ui=Mock(),
            )

            def response_for(menu):
                return SimpleNamespace(
                    model_overrides=menu.overrides,
                    restore_model_overrides=menu.restore_overrides,
                    request_input=QPlainTextEdit(),
                )

            menu = ComposerModelMenu(repo.load)
            menu.restore_overrides({
                "planner": "openai/gpt-6.2-sol", "planner_effort": "high", "planner_speed": "off",
            })
            save_pending(path, controller, response_for(menu))

            reopened = ComposerModelMenu(repo.load)
            load_pending(path, controller, response_for(reopened))
            self.assertEqual(reopened.overrides(), menu.overrides())
            self.assertEqual(controller._queued_models["queued"]["planner"], "openai/gpt-6.1-terra")
            token = model_overrides_context.set(reopened.overrides())
            try:
                self.assertEqual(repo.load().model_for(), "openai/gpt-6.2-sol")
            finally:
                model_overrides_context.reset(token)

            reopened.restore_overrides({})
            save_pending(path, controller, response_for(reopened))
            load_pending(path, controller, response_for(menu))
            self.assertEqual(menu.overrides(), {})

            with closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE pending_state SET payload = ?", ('{"queue":[],"chat_draft":"Old draft"}',))
                db.commit()
            response = response_for(menu)
            load_pending(path, controller, response)
            self.assertEqual(response.request_input.toPlainText(), "Old draft")
            self.assertEqual(menu.overrides(), {})

    def test_choices_are_request_scoped_and_worker_receives_them(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = JsonSettingsRepository(Path(directory) / "settings.json")
            baseline = repo.load()
            choices = {"conversation": "openai/gpt-6-luna:nitro", "planner": "openai/gpt-6.1-terra:nitro", "decision": "liquid/d1.2"}
            class Service:
                def prepare(self):
                    self.settings = repo.load()
                    return None
                def process_text(self, profile, text, request_id):
                    return repo.load()
            service = Service()
            worker = _TextProcessWorker(service, "hello", "test", model_overrides=choices)
            results, errors = [], []
            worker.completed.connect(results.append)
            worker.failed.connect(errors.append)
            worker.run()
            self.assertEqual(errors, [])
            self.assertEqual(results[0].conversation_model_for(), choices["conversation"])
            self.assertEqual(results[0].model_for(), choices["planner"])
            self.assertEqual(results[0].text_model_for(), choices["planner"])
            self.assertEqual(results[0].decision_model, choices["decision"])
            self.assertEqual(service.settings.model_for(), choices["planner"])
            self.assertIsNone(model_overrides_context.get())
            self.assertEqual(repo.load(), baseline)

    def test_tool_filter_uses_the_same_model_as_other_decisions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            repo = JsonSettingsRepository(path)
            planner = LangChainActionPlanner.__new__(LangChainActionPlanner)
            planner._tool_filter_decisions = Mock()
            self.assertEqual(planner._tool_filter_model(repo.load()), repo.load().decision_model)

            # A previously saved model ID enables filtering without selecting a second model.
            path.write_text('{"decisionModelForToolFiltering": "typesafe/jev-1.14"}', encoding="utf-8")
            self.assertEqual(planner._tool_filter_model(repo.load()), repo.load().decision_model)
            token = model_overrides_context.set({"decision": "liquid/d1.2"})
            try:
                self.assertEqual(planner._tool_filter_model(repo.load()), "liquid/d1.2")
                path.write_text('{"decisionModelForToolFiltering": "off"}', encoding="utf-8")
                self.assertEqual(planner._tool_filter_model(repo.load()), "off")
            finally:
                model_overrides_context.reset(token)

            self.assertIn("decisionModelForToolFiltering", json.loads(path.read_text(encoding="utf-8")))
            repo.save(repo.load())
            persisted = json.loads(path.read_text(encoding="utf-8"))
            self.assertIs(persisted["tool_filtering_enabled"], False)
            self.assertNotIn("decisionModelForToolFiltering", persisted)

    def test_explicit_decision_choice_does_not_fall_back_to_another_model(self):
        decisions = OpenRouterDecisions(Mock(), Mock())
        decisions._key = Mock(return_value="test-key")
        decisions._request = Mock(return_value=(None, True))
        token = model_overrides_context.set({"decision": "liquid/d1.2"})
        try:
            self.assertEqual(decisions(
                state={}, questions={}, model_id="liquid/d1.3-ultra",
                job_id="test", prefetch=False, stage="planner_tool_filter",
            ), {})
            decisions._request.assert_called_once_with(
                "test-key", {}, {}, "liquid/d1.2", "test-0", False, "planner_tool_filter",
            )
        finally:
            model_overrides_context.reset(token)

    def test_speed_override_and_auto_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = JsonSettingsRepository(Path(directory) / "settings.json")
            baseline = repo.load()
            for mode in ("on", "off"):
                token = model_overrides_context.set({"planner_speed": mode})
                try:
                    settings = repo.load()
                    self.assertEqual(settings.model_for().endswith(":nitro"), mode == "on")
                    self.assertEqual(settings.text_model_for(), settings.model_for())
                finally:
                    model_overrides_context.reset(token)
            self.assertEqual(repo.load(), baseline)
            anchor = QPushButton("Auto")
            anchor.show()
            menu = ComposerModelMenu(repo.load, anchor)
            menu.open_at(anchor)
            menu._show_category("planner")
            QTest.qWait(220)
            speed = menu._stack.currentWidget().findChild(QPushButton, "modelSpeedButton")
            self.assertTrue(speed.isEnabled())
            speed.click()
            self.assertIn("planner_speed", menu.overrides())
            slider = menu._stack.currentWidget().findChild(QSlider, "modelThinkingSlider")
            self.assertIsNotNone(slider)
            self.assertEqual(slider.maximum(), 5)
            slider.setValue(slider.maximum())
            self.assertEqual(menu.overrides()["planner_effort"], "max")
            token = model_overrides_context.set(menu.overrides())
            try:
                planner = LangChainActionPlanner.__new__(LangChainActionPlanner)
                planner._settings_repository = repo
                model = Mock()
                planner._model(model, repo.load().model_for(), "unused")
                self.assertEqual(model.call_args.kwargs["extra_body"]["reasoning"], {"effort": "max"})
                planner._model(model, "openai/gpt-oss-120b", "unused", reasoning_effort="high")
                self.assertEqual(model.call_args.kwargs["extra_body"]["reasoning"], {"effort": "high"})
            finally:
                model_overrides_context.reset(token)
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=QPoint(1, 1))
            self.assertTrue(menu.isVisible())
            menu._select("planner", "")
            self.assertNotIn("planner_speed", menu.overrides())
            anchor.close()

    def test_popover_selects_and_resets_all_categories(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = JsonSettingsRepository(Path(directory) / "settings.json")
            anchor = QPushButton("Auto")
            anchor.show()
            menu = ComposerModelMenu(repo.load, anchor)
            for index, category in enumerate(("conversation", "planner", "decision")):
                menu.open_at(anchor)
                menu._stack.widget(0).findChildren(QPushButton, "modelMenuOption")[index].click()
                QTest.qWait(220)
                page = menu._stack.currentWidget()
                back = next((b for b in page.findChildren(QPushButton) if b.property("modelMenuBack")), None)
                self.assertIsNotNone(back)
                choose = next(b for b in page.findChildren(QPushButton) if b.property("modelChoiceButton"))
                choose.click()
                QTest.qWait(220)
                choices = menu._stack.currentWidget().findChildren(QPushButton, "modelMenuOption")
                self.assertGreater(len(choices), 1)
                choices[1].click()
                QTest.qWait(220)
                self.assertTrue(menu.isVisible())
                self.assertTrue(menu._stack.currentWidget().property("modelControls"))
                self.assertIn(category, menu.overrides())
                choose = next(b for b in menu._stack.currentWidget().findChildren(QPushButton) if b.property("modelChoiceButton"))
                choose.click()
                QTest.qWait(220)
                menu._stack.currentWidget().findChildren(QPushButton, "modelMenuOption")[0].click()
                QTest.qWait(220)
                self.assertNotIn(category, menu.overrides())
                back = next(b for b in menu._stack.currentWidget().findChildren(QPushButton) if b.property("modelMenuBack"))
                back.click()
                QTest.qWait(220)
                self.assertIs(menu._stack.currentWidget(), menu._stack.widget(0))
                menu.close()
            anchor.close()


if __name__ == "__main__":
    unittest.main()
