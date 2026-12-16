"""Only animated Munshi pointer input produces visible trail segments."""

import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from desktop_agent.platform.windows.pointer_input import WindowsPointerInput
from desktop_agent.ui.mouse_trail import MouseTrail


class PointerTrailTests(unittest.TestCase):
    def test_reports_successful_animated_moves_only(self):
        pointer = WindowsPointerInput.__new__(WindowsPointerInput)
        pointer._movement_duration_provider = lambda: 0.2
        pointer._easing_provider = lambda: "linear"
        pointer._monitor_bounds = lambda: []
        pointer._raise_if_escape_pressed = lambda: None
        current = [0, 0]
        pointer._read_position_or_fail = lambda *_args: tuple(current)
        pointer._set_cursor_pos = lambda x, y: (current.__setitem__(slice(None), [x, y]) or True)
        callback = Mock()
        pointer.set_movement_feedback(callback)
        with patch("desktop_agent.platform.windows.pointer_input.refresh_rate_at", return_value=30), patch(
            "desktop_agent.platform.windows.pointer_input.time.sleep"
        ):
            pointer._move_along_route((0, 0), (100, 0), True)
            segments = list(callback.call_args_list)
            self.assertTrue(segments)
            self.assertEqual(segments[0].args[0], (0, 0))
            self.assertEqual(segments[-1].args[1], (100, 0))
            callback.reset_mock()
            pointer._move_along_route((100, 0), (200, 0), False)
            callback.assert_not_called()

    def test_disabled_and_reduced_motion_do_not_show_segments(self):
        app = QApplication.instance() or QApplication([])
        trail = MouseTrail(False, coordinate_mapper=lambda p: (p[0] + 1, p[1] + 1))
        surface = Mock()
        trail._surface = Mock(return_value=surface)
        try:
            with patch("desktop_agent.ui.mouse_trail.reduce_motion", return_value=False):
                trail._add_segment((10, 10), (20, 20))
                surface.add_segment.assert_not_called()
                trail.set_enabled(True)
                trail.segment_requested.emit((10, 10), (20, 20))
                app.processEvents()
                surface.add_segment.assert_called_once()
                start, end, _ = surface.add_segment.call_args.args
                self.assertEqual((start.x(), start.y(), end.x(), end.y()), (11, 11, 21, 21))
            surface.reset_mock()
            with patch("desktop_agent.ui.mouse_trail.reduce_motion", return_value=True):
                trail._add_segment((10, 10), (20, 20))
                surface.add_segment.assert_not_called()
        finally:
            trail.close()


if __name__ == "__main__":
    unittest.main()
