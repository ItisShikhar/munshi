"""Activity labels and collapsible screenshot groups."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QColor, QFont, QImage
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from desktop_agent.ui.activity_screenshot import ActivityScreenshotStack
from desktop_agent.ui.activity_plan import PlanEdge, PlanGraph, PlanGraphScroll, PlanGraphView, proposed_plan_graph
from desktop_agent.ui.design_tokens import SCREENSHOT
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.tertiary_button import TertiaryButton


class ActivityUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_decision_details_are_readable_and_hide_exchange_ids(self):
        window = ResponseWindow()
        container = QWidget()
        layout = QVBoxLayout(container)
        window._append_activity_row(layout, {
            "type": "decision_response",
            "stage": "request_route_abcdef123456-0",
            "response": {
                "model": "example/decision",
                "answers": {"route": {
                    "choice": "conversation",
                    "probabilities": {"conversation": 0.8, "desktop": 0.2},
                }},
            },
        })
        decision = container.findChild(QPushButton)
        self.assertEqual(decision._leading_icon, "git-branch")
        window._append_activity_row(layout, {
            "type": "event", "event": "decision_call_started", "model": "example/decision",
        })
        labels = [label.text() for label in layout.itemAt(2).widget().findChildren(QLabel)]
        self.assertIn("Using decision model example/decision", labels)
        detail = container.findChild(QPlainTextEdit).toPlainText()
        self.assertIn("80.0%", detail)
        self.assertIn("conversation", detail)
        self.assertNotIn('"probabilities"', detail)
        self.assertTrue(all("abcdef123456" not in button.text()
                            for button in container.findChildren(QPushButton)))
        window._exit_requested = True
        window.close()

    def test_model_activity_uses_company_logos_and_a_generic_fallback(self):
        window = ResponseWindow()
        container = QWidget()
        layout = QVBoxLayout(container)
        for event, expected in (
            ({"event": "llm_call_started", "model_id": "openai/gpt-6.1-terra:nitro", "provider": "openrouter"}, "model-openai"),
            ({"event": "llm_call_started", "model_id": "claude-haiku", "provider": "anthropic"}, "model-anthropic"),
            ({"event": "llm_call_started", "model_id": "custom/example", "provider": "openrouter"}, "cpu"),
            ({"event": "decision_call_started", "model": "liquid/d1.3-ultra"}, "git-branch"),
        ):
            with self.subTest(event=event):
                window._append_activity_row(layout, {"type": "event", **event})
                icon = layout.itemAt(layout.count() - 1).widget().findChild(QLabel)
                expected_image = window._lucide_icon(expected, muted=True).pixmap(16, 16).toImage()
                self.assertFalse(icon.pixmap().isNull())
                self.assertEqual(icon.pixmap().toImage(), expected_image)
        window._exit_requested = True
        window.close()

    def test_elapsed_duration_uses_minutes_and_seconds(self):
        self.assertEqual(ResponseWindow._activity_heading({"completed": True, "elapsed_seconds": 130}), "Worked for 2m 10s")
        self.assertEqual(ResponseWindow._activity_heading({"completed": True, "elapsed_seconds": 36}), "Worked for 36s")

    def test_image_group_collapses_and_counts_valid_captures(self):
        window = ResponseWindow()
        container = QWidget()
        layout = QVBoxLayout(container)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.png"
            image = QImage(320, 180, QImage.Format.Format_RGB32)
            image.fill(0)
            self.assertTrue(image.save(str(path)))
            window._append_activity_row(layout, {"type": "screenshot", "path": str(path)}, animate=False)
            window._append_activity_row(layout, {"type": "screenshot", "path": str(path)}, animate=False)
            self.assertEqual(layout._last_screenshot_toggle.text(), "Viewed 2 images")
            stack = layout._last_screenshot_stack
            self.assertIsInstance(stack, ActivityScreenshotStack)
            layout._last_screenshot_toggle.setChecked(False)
            self.assertTrue(stack.parentWidget().isHidden())
        window._exit_requested = True
        window.close()

    def test_all_underlying_screenshots_peek_out_to_the_right(self):
        window = ResponseWindow()
        stack = ActivityScreenshotStack(window._lucide_icon)
        colors = [QColor(color) for color in ("#a94c63", "#4c8658", "#4e6091", "#57777f")]
        with tempfile.TemporaryDirectory() as directory:
            for index, color in enumerate(colors):
                path = Path(directory) / f"capture-{index}.png"
                image = QImage(240, 360, QImage.Format.Format_RGB32)
                image.fill(color)
                self.assertTrue(image.save(str(path)))
                self.assertTrue(stack.add_capture(path, "App", animate=False))
            stack.show()
            self.app.processEvents()
            result = stack.grab().toImage()
            right = stack._card_size.width() - SCREENSHOT.card_padding
            y = result.height() // 2
            self.assertEqual(result.pixelColor(right - SCREENSHOT.stack_peek // 2, y), colors[-1])
            for offset, color in enumerate(reversed(colors[:-1])):
                x = right + offset * SCREENSHOT.stack_peek + SCREENSHOT.stack_peek // 2
                self.assertEqual(result.pixelColor(x, y), color)
            self.assertEqual(stack._counter_font().weight(), QFont.Weight.Bold)
            self.assertIsInstance(stack.previous, TertiaryButton)
            self.assertIsInstance(stack.next, TertiaryButton)
            self.assertFalse(stack.next.isEnabled())
            stack.previous.click()
            self.assertEqual(stack._counter_text(), "3/4")
            self.assertTrue(stack.next.isEnabled())
            stack.close()
        window._exit_requested = True
        window.close()

    def test_proposed_plan_graph_preserves_branches_loops_and_terminal_paths(self):
        calls = [{"name": "submit_task_plan", "args": {"local_plan": {"steps": [
            {"step_id": "scan", "tool_name": "recognize_window_text", "branches": [
                {"condition": {"path": "result.found", "operator": "eq", "value": True}, "next_step": "click"}], "otherwise": "scan"},
            {"step_id": "click", "tool_name": "sequence_pointer", "branches": [], "otherwise": "visual_fallback"},
        ]}}}]
        graph = proposed_plan_graph(calls)
        self.assertEqual([(e.source, e.target) for e in graph.edges], [("scan", "click"), ("scan", "scan"), ("click", "visual_fallback")])
        self.assertIn('n0 -->|"otherwise"| n0', graph.mermaid())
        self.assertIn("result.found eq true", graph.mermaid())
        view = PlanGraphView(graph, True)
        view.show()
        self.app.processEvents()
        self.assertFalse(view.grab().isNull())
        view.close()
        calls[0]["args"]["local_plan"]["steps"][1]["otherwise"] = "missing"
        self.assertIsNone(proposed_plan_graph(calls))

    def test_parallel_branches_fit_with_a_horizontal_scrollbar(self):
        graph = PlanGraph(
            (("read", "read · recognize window text"), ("done", "visual fallback")),
            (
                PlanEdge("read", "done", "read.result.normalized_text[0].value exists"),
                PlanEdge("read", "done", "otherwise"),
            ),
        )
        scroll = PlanGraphScroll(graph, True)
        scroll.resize(210, scroll.height())
        scroll.show()
        self.app.processEvents()
        view = scroll.widget()
        first, second = [rect for _, rect in view._captions]
        self.assertFalse(first.intersects(second))
        self.assertGreaterEqual(min(first.top(), second.top()), 0)
        self.assertLessEqual(max(first.bottom(), second.bottom()), scroll.viewport().height())
        self.assertGreaterEqual(scroll.viewport().height(), view.minimumHeight())
        self.assertTrue(scroll.horizontalScrollBar().isVisible())
        scroll.close()

    def test_activity_discloses_proposal_and_keeps_raw_response_copyable(self):
        window = ResponseWindow()
        container = QWidget()
        layout = QVBoxLayout(container)
        payload = {"type": "model_response", "stage": "request_planning", "tool_calls": [
            {"name": "submit_task_plan", "args": {"local_plan": {"steps": [
                {"step_id": "read", "tool_name": "read_focused_document", "branches": [], "otherwise": "visual_fallback"}
            ]}}}]
        }
        window._append_activity_row(layout, payload)
        view = container.findChild(PlanGraphView)
        self.assertIsNotNone(view)
        copy = next(button for button in container.findChildren(QPushButton) if button.text() == "Mermaid Diagram")
        copy.click()
        self.assertIn("flowchart TD", self.app.clipboard().text())
        detail = container.findChild(QPlainTextEdit)
        self.assertIn("read_focused_document", detail.toPlainText())
        window._exit_requested = True
        window.close()
