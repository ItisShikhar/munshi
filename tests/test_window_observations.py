import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image

from desktop_agent.application.screen_text import ScreenTextElement
from desktop_agent.application.screenshot_action_grounder import (
    ScreenshotActionGrounder,
    _VisualDecision,
)
from desktop_agent.application.snapshot_store import SnapshotStore
from desktop_agent.application.snapshot_tools import snapshot_screen
from desktop_agent.application.window_tool_session import WindowToolSession, window_tool_session
from desktop_agent.domain.desktop_action import ActionRisk, RequestIntent, RequestPlan
from desktop_agent.domain.screen_capture import CapturedScreen, VisualTargetProposal
from desktop_agent.infrastructure.providers.screen_text_planner import select_screen_map_element


class WindowObservationsTests(unittest.TestCase):
    def test_reuse_requires_matching_window_pixels_and_geometry(self):
        store = SnapshotStore()
        self.addCleanup(store.close)
        bounds = (10, 20, 30, 40)
        identity = (7, 8)

        def add(color, *, position=bounds, window=identity, dpi=96):
            return store.add_window_frame(
                Image.new("RGB", (20, 20), color), position, identity=window, dpi=dpi
            )

        first, reused = add("white")
        self.assertFalse(reused)
        recognize = Mock(return_value=((), ("en",), ("en",), ()))
        result = store.read_ocr(first, ("en",), recognize)
        identical, reused = add("white")
        self.assertTrue(reused)
        self.assertIs(identical, first)
        self.assertIs(store.read_ocr(identical, ("en",), recognize), result)
        recognize.assert_called_once()
        self.assertFalse(add("white", window=(9, 8))[1])
        self.assertFalse(add("black")[1])
        self.assertFalse(add("white")[1])
        self.assertFalse(add("white", position=(11, 20, 31, 40))[1])
        self.assertFalse(add("white", position=(11, 20, 31, 40), dpi=120)[1])

    def test_target_pixel_comparison_reads_unencoded_snapshot(self):
        session = WindowToolSession(Mock())
        self.addCleanup(session.close)
        token = window_tool_session.set(session)
        self.addCleanup(window_tool_session.reset, token)
        bounds = (0, 0, 20, 20)
        screens = []
        for color in ("white", "white", "black"):
            snapshot = session.snapshots.add(Image.new("RGB", (20, 20), color), bounds, source="window")
            screens.append(snapshot_screen(snapshot, SimpleNamespace()))
        self.assertEqual(screens[0].image_bytes, b"")
        box = (100, 100, 600, 600)
        self.assertTrue(ScreenshotActionGrounder._target_pixels_match(*screens[:2], box))
        self.assertFalse(ScreenshotActionGrounder._target_pixels_match(screens[0], screens[2], box))

    def test_hover_diagnostics_capture_only_the_app_for_a_known_target(self):
        grounder = ScreenshotActionGrounder.__new__(ScreenshotActionGrounder)
        grounder._pointer = Mock()
        grounder._window_manager = Mock()
        grounder._window_manager.is_desktop_window.return_value = False
        grounder._observer = Mock()
        grounder._diagnostics = Mock()
        grounder._tool_registry = Mock()
        screen = CapturedScreen("App", "app.webp", b"frame", "image/webp", 20, 20, (0, 0, 20, 20))
        grounder._tool_registry.call.return_value = SimpleNamespace(screen=screen)
        grounder._capture_hover_diagnostics(
            request_id="request", step_number=1, point=(10, 10), target_identity=(7, 8)
        )
        grounder._tool_registry.call.assert_called_once_with("capture_window", {"handle": 7})
        grounder._diagnostics.save_image.assert_called_once()

    def test_screen_text_tool_distinguishes_pointing_from_inspection(self):
        screen_map = Mock()
        screen_map.find.return_value = ScreenTextElement("e1", "Downloads", 0, (1, 1, 2, 2))
        arguments = {
            "element_id": "e1",
            "action": "hover",
            "risk": "navigation",
            "expected_change": "Point out the Downloads item.",
            "companion_message": "Downloads is in the sidebar.",
        }
        self.assertFalse(select_screen_map_element(arguments, screen_map).finish_after_hover)
        self.assertTrue(
            select_screen_map_element(
                {**arguments, "finish_after_hover": True}, screen_map
            ).finish_after_hover
        )
        self.assertFalse(
            select_screen_map_element(
                {**arguments, "action": "click", "finish_after_hover": True}, screen_map
            ).finish_after_hover
        )


    def test_successful_final_hover_returns_the_answer_without_replanning(self):
        grounder = ScreenshotActionGrounder(
            observer=Mock(),
            planner=Mock(),
            pointer=Mock(),
            text_input=Mock(),
            screen_capture=Mock(),
            window_manager=Mock(),
            diagnostics=Mock(),
            visual_cursor_presenter=Mock(),
            tool_registry=Mock(),
        )
        bounds = (0, 0, 200, 200)
        identity = (7, 8)
        answer = "Downloads is in the sidebar."
        screen = CapturedScreen("App", "app.webp", b"frame", "image/webp", 200, 200, bounds)
        proposal = VisualTargetProposal(
            action_kind="hover",
            box_1000=(100, 100, 300, 300),
            confidence=1.0,
            risk=ActionRisk.NAVIGATION,
            description="Downloads",
            companion_message=answer,
            finish_after_hover=True,
        )
        decision = _VisualDecision((screen,), identity, bounds, identity, proposal)
        grounder._capture_and_plan_with_retries = Mock(side_effect=[decision])
        grounder._capture_pre_action_snapshot = Mock()
        grounder._dispatch_click = Mock(return_value=((10, 10), (40, 40)))

        result, _ = grounder._run_guided_task(
            transcript="Where is Downloads?",
            plan=RequestPlan(intent=RequestIntent.GUIDE),
            api_key="",
            model_id="",
            request_id="request",
            expected_foreground_identity=identity,
            pointer_animation_enabled=False,
            use_native_cursor=True,
        )

        self.assertEqual(result, answer)
        grounder._capture_and_plan_with_retries.assert_called_once()
        grounder._capture_pre_action_snapshot.assert_not_called()
        grounder._dispatch_click.assert_called_once()
