"""Activity labels and collapsible screenshot groups."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from desktop_agent.ui.activity_screenshot import ActivityScreenshotStack
from desktop_agent.ui.activity_plan import PlanGraphView, proposed_plan_graph
from desktop_agent.ui.response_window import ResponseWindow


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
        detail = container.findChild(QPlainTextEdit).toPlainText()
        self.assertIn("80.0%", detail)
        self.assertIn("conversation", detail)
        self.assertNotIn('"probabilities"', detail)
        self.assertTrue(all("abcdef123456" not in button.text()
                            for button in container.findChildren(QPushButton)))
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
