import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from desktop_agent.application.errors import VisualTargetPlanningError
from desktop_agent.application.screen_text import ScreenTextElement, ScreenTextMap
from desktop_agent.application.screenshot_action_grounder import (
    ScreenshotActionGrounder,
    _VisualDecision,
)
from desktop_agent.application.snapshot_store import SnapshotStore
from desktop_agent.application.snapshot_tools import snapshot_screen
from desktop_agent.application.tool_registry import ToolRegistry, register_accessible_control_lookup
from desktop_agent.application.window_tool_session import WindowToolSession, window_tool_session
from desktop_agent.domain.desktop_action import ActionRisk, ControlTarget, RequestIntent, RequestPlan
from desktop_agent.domain.screen_capture import CapturedScreen, VisualTargetProposal
from desktop_agent.infrastructure.providers.screen_text_planner import (
    finish_from_screen_map,
    select_screen_map_element,
)

from desktop_agent.platform.windows.ui_automation import WindowsUIAutomation

class WindowObservationsTests(unittest.TestCase):
    def test_uia_lookup_uses_unique_label_variants_and_automation_ids(self):
        def element(name, automation_id, *, visible=True):
            info = SimpleNamespace(
                name=name, automation_id=automation_id, process_id=8, control_type="Button",
            )
            wrapper = Mock(element_info=info)
            wrapper.is_enabled.return_value = True
            wrapper.is_visible.return_value = visible
            wrapper.rectangle.return_value = SimpleNamespace(left=10, top=10, right=30, bottom=30)
            return info, wrapper

        for label, controls, expected in (
            ("Open Navigation", [element("Expand navigation pane", "")], "Expand navigation pane"),
            ("Open Filters", [element("Expand filters panel", "")], "Expand filters panel"),
            ("Export Report", [element("", "ExportReportButton")], ""),
            ("Open Navigation", [element("Close navigation", "OpenNavigationButton")], None),
            ("Open Navigation", [element("Navigation menu", ""), element("Navigation pane", "")], None),
            ("Open Navigation", [element("Navigation menu", "", visible=False)], None),
        ):
            with self.subTest(label=label, expected=expected):
                observer = WindowsUIAutomation()
                root = Mock()
                root.element.FindAll.return_value.Length = 0
                root.descendants.return_value = [info for info, _ in controls]
                wrappers = {id(info): wrapper for info, wrapper in controls}
                with (
                    patch.object(observer, "_process_id_for_window", return_value=8),
                    patch("pywinauto.uia_defines.IUIA", return_value=Mock(tree_scope={"descendants": 4})),
                    patch("pywinauto.uia_element_info.UIAElementInfo", return_value=root),
                    patch("pywinauto.controls.uiawrapper.UIAWrapper", side_effect=lambda info: wrappers[id(info)]),
                    patch.object(observer, "_wait_for_accessibility_change") as wait,
                ):
                    target = observer.find_named_control((7, 8), label)
                self.assertEqual(target.name if target else None, expected)
                if target is not None:
                    wait.assert_not_called()

        observer = WindowsUIAutomation()
        info, wrapper = element("Open Navigation", "")
        root = Mock()
        root.descendants.return_value = []
        appeared = Mock(Length=1)
        appeared.GetElement.return_value = info
        root.element.FindAll.side_effect = [Mock(Length=0), appeared]
        with (
            patch.object(observer, "_process_id_for_window", return_value=8),
            patch("pywinauto.uia_defines.IUIA", return_value=Mock(tree_scope={"descendants": 4})),
            patch("pywinauto.uia_element_info.UIAElementInfo", side_effect=[root, info]),
            patch("pywinauto.controls.uiawrapper.UIAWrapper", return_value=wrapper),
            patch.object(
                observer, "_wait_for_accessibility_change", side_effect=lambda identity, probe, **kwargs: probe(),
            ) as wait,
        ):
            target = observer.find_named_control((7, 8), "Open Navigation")
        self.assertEqual(target.name, "Open Navigation")
        wait.assert_called_once()

    def test_uia_tree_lookup_revalidates_model_selection_before_returning_a_point(self):
        target = ControlTarget("target", "Filters", "Button", "FiltersBtn", True, (10, 10, 30, 30))
        for choice, validation, found in (
            ("c1", None, True), ("c1", "target_changed", False), ("outside-tree", None, False),
        ):
            with self.subTest(choice=choice, validation=validation):
                observer = WindowsUIAutomation()
                registry = ToolRegistry()
                select = Mock(return_value=choice)
                session = WindowToolSession(Mock(), select_accessible_control=select)
                window_id = session.register((7, 8))
                token = window_tool_session.set(session)
                try:
                    with (
                        patch.object(WindowsUIAutomation, "find_named_control", return_value=None),
                        patch.object(WindowsUIAutomation, "observe_control_tree", return_value=[(target, "Toolbar")]),
                        patch.object(WindowsUIAutomation, "validate_cached_target", return_value=validation) as validate,
                    ):
                        register_accessible_control_lookup(registry, observer)
                        arguments = {"window_id": window_id, "name": "Filter list"}
                        result = registry.call("find_accessible_control", arguments)
                        registry.call("find_accessible_control", arguments)
                    self.assertEqual(result.found, found)
                    self.assertEqual(result.point, (20, 20) if found else None)
                    self.assertEqual(validate.call_count, 1 if choice == "c1" else 0)
                    select.assert_called_once_with(
                        "Filter list",
                        [{"id": "c1", "name": "Filters", "role": "Button", "automation_id": "FiltersBtn", "group": "Toolbar"}],
                    )
                finally:
                    window_tool_session.reset(token)
                    session.close()

    def test_uia_window_capture_waits_for_scoped_accessibility_attempt(self):
        session = WindowToolSession(Mock(), select_accessible_control=Mock())
        self.addCleanup(session.close)
        first = session.register((7, 8))
        second = session.register((9, 10))
        self.assertTrue(session.needs_uia_before_pixels(first))
        session.uia_lookup_windows.add((7, 8))
        self.assertFalse(session.needs_uia_before_pixels(first))
        self.assertTrue(session.needs_uia_before_pixels(second))
        session.uia_preflight_windows.add((9, 10))
        self.assertFalse(session.needs_uia_before_pixels(second))

    def test_native_invoke_requires_verified_tree_not_pointer_coordinates(self):
        observer = WindowsUIAutomation()
        target = ControlTarget("spotify-home", "Home", "Button", "Home", True, (0, 0, 20, 20))
        wrapper = Mock()
        observer._current_controls[target.target_id] = (wrapper, target, (7, 8))
        with patch.object(observer, "_validate_native_tree_target", return_value=None):
            self.assertTrue(observer.prepare_tree_action(target.target_id, (7, 8), "invoke"))
        with patch.object(observer, "_validate_native_tree_target", return_value="target_window_changed"):
            self.assertFalse(observer.prepare_tree_action(target.target_id, (7, 8), "invoke"))

    def test_accessibility_event_wakes_probe_before_next_poll(self):
        observer = WindowsUIAutomation()
        user32 = Mock()
        user32.SetWinEventHook.return_value = 42
        probe = Mock(side_effect=[False, True])
        now = 0.0

        def sleep(duration):
            nonlocal now
            now += duration

        def pump_messages():
            if now:
                callback = user32.SetWinEventHook.call_args.args[3]
                callback(42, 0x8002, 7, 0, 0, 0, 0)

        with (
            patch("desktop_agent.platform.windows.ui_automation.ctypes.WinDLL", return_value=user32),
            patch("win32gui.PumpWaitingMessages", side_effect=pump_messages),
            patch("desktop_agent.platform.windows.ui_automation.time.monotonic", side_effect=lambda: now),
            patch("desktop_agent.platform.windows.ui_automation.time.sleep", side_effect=sleep),
        ):
            self.assertTrue(
                observer._wait_for_accessibility_change((7, 8), probe, timeout=0.4, check=Mock())
            )
        self.assertEqual(probe.call_count, 2)
        self.assertLess(now, 0.4)
        user32.UnhookWinEvent.assert_called_once_with(42)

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

    def test_screen_text_completion_ignores_supplemental_icons(self):
        screen_map = ScreenTextMap(
            surfaces=("Example app",),
            elements=(
                ScreenTextElement("e1", "Export complete", 0, (1, 1, 2, 2)),
                ScreenTextElement("e2", "Download", 0, (3, 3, 4, 4), kind="icon"),
            ),
            omitted_lines=0,
            unavailable_surfaces=(),
        )

        proposal = finish_from_screen_map(
            {"summary": "Export complete.", "evidence_ids": ["e2", "e1"]},
            screen_map,
        )
        self.assertTrue(proposal.complete)
        self.assertEqual(proposal.message, "Export complete.")

        for evidence_ids in (["e2"], ["e1", "missing"]):
            with self.subTest(evidence_ids=evidence_ids):
                with self.assertRaises(VisualTargetPlanningError) as error:
                    finish_from_screen_map(
                        {"summary": "Export complete.", "evidence_ids": evidence_ids},
                        screen_map,
                    )
                self.assertEqual(error.exception.failure_code, "screen_text_completion_invalid")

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
