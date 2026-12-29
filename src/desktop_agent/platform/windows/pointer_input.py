"""Native Windows pointer movement and verified input injection."""

import ctypes
import time
from collections.abc import Callable
from contextlib import contextmanager
from ctypes import wintypes
from math import ceil

from desktop_agent.application.errors import NativePointerUnavailable, UserInterruptedPointerMove
from desktop_agent.domain.desktop_action import ControlTarget
from desktop_agent.platform.windows.display_refresh import refresh_rate_at
from desktop_agent.platform.windows.pointer_motion import (
    arc_control_point,
    easing_value,
    point_on_arc,
    screen_route,
)


@contextmanager
def _measure_stage(callback: Callable[[str, int, bool], None] | None, stage: str):
    started = time.perf_counter()
    succeeded = False
    try:
        yield
        succeeded = True
    finally:
        if callback is not None:
            try:
                callback(stage, round((time.perf_counter() - started) * 1000), succeeded)
            except Exception:
                pass


class _MouseInput(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _InputUnion(ctypes.Union):
    _fields_ = (("mi", _MouseInput),)


class _Input(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = (("type", wintypes.DWORD), ("union", _InputUnion))


class WindowsPointerInput:
    """Move the real Windows pointer, watching for user interruption."""

    _INPUT_MOUSE = 0
    _MOVE = 0x0001
    _MOVE_NOCOALESCE = 0x2000
    _MOVE_VIRTUAL_DESKTOP_ABSOLUTE = 0xC001
    _LEFTDOWN = 0x0002
    _LEFTUP = 0x0004
    _RIGHTDOWN = 0x0008
    _RIGHTUP = 0x0010
    _MIDDLEDOWN = 0x0020
    _MIDDLEUP = 0x0040
    _WHEEL = 0x0800
    _SM_XVIRTUALSCREEN = 76
    _SM_YVIRTUALSCREEN = 77
    _SM_CXVIRTUALSCREEN = 78
    _SM_CYVIRTUALSCREEN = 79
    _MOVE_DURATION_SECONDS = 0.72
    _MAX_STEP_PIXELS = 42
    _USER_MOVE_TOLERANCE_PIXELS = 8
    _POINTER_IDLE_SECONDS = 0.6
    _POINTER_IDLE_MOVEMENT_PIXELS = 2
    _HOVER_DWELL_SECONDS = 0.4
    _CLICK_SETTLE_SECONDS = 0.1
    _FAST_DRAG_MIN_SECONDS = 0.06
    _FAST_DRAG_MAX_SECONDS = 0.22
    _FAST_DRAG_PIXELS_PER_SECOND = 1500.0
    _HOVER_EVENT_STEPS = 4
    _HOVER_EVENT_INTERVAL_SECONDS = 0.015

    def __init__(
        self,
        movement_duration_provider: Callable[[], float] | None = None,
        easing_provider: Callable[[], str] | None = None,
    ) -> None:
        self._movement_duration_provider = movement_duration_provider
        self._easing_provider = easing_provider
        self._action_feedback = None
        self._target_feedback = None
        self._movement_feedback = None
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._get_cursor_pos = self._user32.GetCursorPos
        self._get_cursor_pos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        self._get_cursor_pos.restype = wintypes.BOOL
        self._set_cursor_pos = self._user32.SetCursorPos
        self._set_cursor_pos.argtypes = (ctypes.c_int, ctypes.c_int)
        self._set_cursor_pos.restype = wintypes.BOOL
        self._send_input = self._user32.SendInput
        self._send_input.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
        self._send_input.restype = wintypes.UINT
        self._get_system_metrics = self._user32.GetSystemMetrics
        self._get_system_metrics.argtypes = (ctypes.c_int,)
        self._get_system_metrics.restype = ctypes.c_int
        self._get_async_key_state = self._user32.GetAsyncKeyState
        self._get_async_key_state.argtypes = (ctypes.c_int,)
        self._get_async_key_state.restype = ctypes.c_short

    def set_action_feedback(self, callback) -> None:
        self._action_feedback = callback

    def set_target_feedback(self, callback) -> None:
        self._target_feedback = callback

    def set_movement_feedback(self, callback) -> None:
        """Report successful animated native movement segments."""
        self._movement_feedback = callback

    def set_action_approval(self, callback) -> None:
        self._action_approval = callback

    def _approve_action(self, title: str, detail: str) -> None:
        callback = getattr(self, "_action_approval", None)
        if callback is not None:
            callback(title, detail)

    def position(self) -> tuple[int, int]:
        """Read the current native cursor in Windows virtual-screen coordinates."""
        point = wintypes.POINT()
        if not self._get_cursor_pos(ctypes.byref(point)):
            raise OSError(ctypes.get_last_error(), "GetCursorPos failed")
        return int(point.x), int(point.y)

    def _hover_entry_point(
        self,
        target: ControlTarget,
        origin: tuple[int, int],
    ) -> tuple[int, int]:
        """Choose the nearest on-screen point just outside the target rectangle."""
        left = self._get_system_metrics(self._SM_XVIRTUALSCREEN)
        top = self._get_system_metrics(self._SM_YVIRTUALSCREEN)
        width = self._get_system_metrics(self._SM_CXVIRTUALSCREEN)
        height = self._get_system_metrics(self._SM_CYVIRTUALSCREEN)
        right = left + width
        bottom = top + height
        target_left, target_top, target_right, target_bottom = target.rectangle
        center_x = (target_left + target_right) // 2
        center_y = (target_top + target_bottom) // 2
        if (
            width < 2
            or height < 2
            or target_right <= target_left
            or target_bottom <= target_top
            or not (left <= center_x < right and top <= center_y < bottom)
        ):
            raise NativePointerUnavailable(
                (center_x, center_y),
                cursor_movement_failed=True,
                failure_stage="target_outside_virtual_desktop",
            )
        candidates = (
            (target_left - 1, center_y),
            (target_right, center_y),
            (center_x, target_top - 1),
            (center_x, target_bottom),
        )
        visible = [
            point for point in candidates if left <= point[0] < right and top <= point[1] < bottom
        ]
        if visible:
            return min(
                visible,
                key=lambda point: (point[0] - origin[0]) ** 2 + (point[1] - origin[1]) ** 2,
            )

        # A target covering the entire virtual desktop has no visible outside point.
        for point in (
            (center_x - 1, center_y),
            (center_x + 1, center_y),
            (center_x, center_y - 1),
            (center_x, center_y + 1),
        ):
            if left <= point[0] < right and top <= point[1] < bottom:
                return point
        raise NativePointerUnavailable(
            (center_x, center_y),
            cursor_movement_failed=True,
            failure_stage="no_hover_entry_point",
        )

    def _send_absolute_move(self, point: tuple[int, int]) -> int:
        """Inject a real mouse-move event in Windows virtual-desktop coordinates."""
        left = self._get_system_metrics(self._SM_XVIRTUALSCREEN)
        top = self._get_system_metrics(self._SM_YVIRTUALSCREEN)
        width = self._get_system_metrics(self._SM_CXVIRTUALSCREEN)
        height = self._get_system_metrics(self._SM_CYVIRTUALSCREEN)
        self._last_hover_move_failure = None
        if (
            width < 2
            or height < 2
            or not (left <= point[0] < left + width and top <= point[1] < top + height)
        ):
            self._last_hover_move_failure = {
                "reason": "outside_virtual_desktop",
                "point": point,
                "virtual_desktop": (left, top, width, height),
            }
            return 0
        normalized_x = round((point[0] - left) * 65_535 / (width - 1))
        normalized_y = round((point[1] - top) * 65_535 / (height - 1))
        move_input = (_Input * 1)(
            _Input(
                type=self._INPUT_MOUSE,
                mi=_MouseInput(
                    normalized_x,
                    normalized_y,
                    0,
                    self._MOVE_VIRTUAL_DESKTOP_ABSOLUTE | self._MOVE_NOCOALESCE,
                    0,
                    0,
                ),
            )
        )
        ctypes.set_last_error(0)
        inserted = int(self._send_input(1, move_input, ctypes.sizeof(_Input)))
        if inserted != 1:
            self._last_hover_move_failure = {
                "reason": "send_input_failed",
                "winerror": ctypes.get_last_error(),
                "point": point,
                "virtual_desktop": (left, top, width, height),
                "input_size": ctypes.sizeof(_Input),
            }
        return inserted

    def move_to_and_click(
        self,
        target: ControlTarget,
        *,
        animate: bool,
        validate_before_click: Callable[[], None],
        click_count: int = 1,
        button: str = "left",
        on_hover: Callable[[], None] | None = None,
        restore_after_action: bool = False,
        timing_callback: Callable[[str, int, bool], None] | None = None,
        dispatch_snapshot_callback: Callable[[str, tuple[int, int], int | None], None]
        | None = None,
        highlight_rectangle: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int]:
        """Move the real Windows cursor, trigger hover, and click one supported button."""
        if click_count not in {1, 2}:
            raise ValueError("click_count must be 1 or 2")
        buttons = {
            "left": (self._LEFTDOWN, self._LEFTUP),
            "right": (self._RIGHTDOWN, self._RIGHTUP),
            "middle": (self._MIDDLEDOWN, self._MIDDLEUP),
        }
        if button not in buttons:
            raise ValueError("button must be left, right, or middle")
        label = target.name or target.control_type or "screen target"
        action = (
            "Double-click" if click_count == 2 else "Right-click" if button == "right" else "Click"
        )
        self._approve_action(action, f"{label} at {target.rectangle}")
        with _measure_stage(timing_callback, "movement_including_interruptions"):
            origin, destination, previous_position = self._animate_to_target(
                target, animate, timing_callback
            )
        self._raise_if_escape_pressed()
        with _measure_stage(timing_callback, "validation_after_movement"):
            validate_before_click()
        self._show_target_feedback(target, highlight_rectangle)
        self._raise_if_escape_pressed()
        self._ensure_cursor_at(destination, previous_position, timing_callback)
        with _measure_stage(timing_callback, "hover_and_dwell"):
            self._emit_hover_move(target, destination, origin)
            time.sleep(self._HOVER_DWELL_SECONDS)
        self._raise_if_escape_pressed()
        self._ensure_cursor_at(destination, previous_position, timing_callback)
        if on_hover is not None:
            with _measure_stage(timing_callback, "hover_callback"):
                on_hover()
        self._raise_if_escape_pressed()
        self._ensure_cursor_at(destination, previous_position, timing_callback)
        with _measure_stage(timing_callback, "validation_before_click"):
            validate_before_click()
        self._raise_if_escape_pressed()
        while (
            self._distance(self._read_position_or_fail(destination, previous_position), destination)
            > self._USER_MOVE_TOLERANCE_PIXELS
        ):
            self._ensure_cursor_at(destination, previous_position, timing_callback)
            validate_before_click()
            self._raise_if_escape_pressed()

        down_flag, up_flag = buttons[button]
        inputs = (_Input * (click_count * 2))(
            *(
                input_event
                for _ in range(click_count)
                for input_event in (
                    _Input(type=self._INPUT_MOUSE, mi=_MouseInput(0, 0, 0, down_flag, 0, 0)),
                    _Input(type=self._INPUT_MOUSE, mi=_MouseInput(0, 0, 0, up_flag, 0, 0)),
                )
            )
        )
        if dispatch_snapshot_callback is not None:
            try:
                dispatch_snapshot_callback("before", self.position(), None)
            except Exception:
                pass
        with _measure_stage(timing_callback, "click_dispatch"):
            inserted = self._send_input(len(inputs), inputs, ctypes.sizeof(_Input))
        if dispatch_snapshot_callback is not None:
            try:
                dispatch_snapshot_callback("after", self.position(), int(inserted))
            except Exception:
                pass
        if inserted != len(inputs):
            if inserted:
                release = (_Input * 1)(
                    _Input(
                        type=self._INPUT_MOUSE,
                        mi=_MouseInput(0, 0, 0, self._LEFTUP, 0, 0),
                    )
                )
                self._send_input(1, release, ctypes.sizeof(_Input))
            raise NativePointerUnavailable(destination, cursor_movement_failed=False)
        callback = getattr(self, "_action_feedback", None)
        if callback is not None:
            callback(button, click_count)
        with _measure_stage(timing_callback, "click_settle"):
            time.sleep(self._CLICK_SETTLE_SECONDS)
        if restore_after_action and not self._set_cursor_pos(*origin):
            raise NativePointerUnavailable(
                origin,
                cursor_movement_failed=True,
                origin_position=destination,
                failure_stage="restore_cursor_after_action",
            )
        return origin

    def scroll_at_pointer(self, wheel_delta: int, validate_before_action: Callable[[], None]) -> None:
        """Perform one approved wheel step on the current surface."""
        if wheel_delta not in (-120, 120):
            raise ValueError("invalid_wheel_step")
        self._approve_action("Scroll", "Up" if wheel_delta > 0 else "Down")
        self.check_interruption()
        validate_before_action()
        scroll_input = (_Input * 1)(
            _Input(type=self._INPUT_MOUSE,
                   mi=_MouseInput(0, 0, ctypes.c_uint32(wheel_delta).value, self._WHEEL, 0, 0))
        )
        if self._send_input(1, scroll_input, ctypes.sizeof(_Input)) != 1:
            raise NativePointerUnavailable(self.position(), cursor_movement_failed=False)

    def move_to_and_scroll(
        self,
        target: ControlTarget,
        *,
        wheel_delta: int,
        animate: bool,
        validate_before_action: Callable[[], None],
        restore_after_action: bool = False,
        timing_callback: Callable[[str, int, bool], None] | None = None,
    ) -> tuple[int, int]:
        """Move to a scrollable region and send a bounded vertical wheel event."""
        if not -1_080 <= wheel_delta <= 1_080 or wheel_delta == 0:
            raise ValueError("wheel_delta must be a nonzero value within 1080")
        self._approve_action(
            "Scroll", f"{target.name or target.control_type} at {target.rectangle}"
        )
        with _measure_stage(timing_callback, "movement_including_interruptions"):
            origin, destination, previous_position = self._animate_to_target(
                target, animate, timing_callback
            )
        self._raise_if_escape_pressed()
        with _measure_stage(timing_callback, "validation_after_movement"):
            validate_before_action()
        self._show_target_feedback(target)
        self._ensure_cursor_at(destination, previous_position, timing_callback)
        with _measure_stage(timing_callback, "hover_and_dwell"):
            self._emit_hover_move(target, destination, origin)
            time.sleep(self._HOVER_DWELL_SECONDS)
        self._raise_if_escape_pressed()
        self._ensure_cursor_at(destination, previous_position, timing_callback)
        with _measure_stage(timing_callback, "validation_before_scroll"):
            validate_before_action()
        scroll_input = (_Input * 1)(
            _Input(
                type=self._INPUT_MOUSE,
                mi=_MouseInput(0, 0, ctypes.c_uint32(wheel_delta).value, self._WHEEL, 0, 0),
            )
        )
        with _measure_stage(timing_callback, "scroll_dispatch"):
            inserted = self._send_input(1, scroll_input, ctypes.sizeof(_Input))
        if inserted != 1:
            raise NativePointerUnavailable(destination, cursor_movement_failed=False)
        with _measure_stage(timing_callback, "scroll_settle"):
            time.sleep(self._CLICK_SETTLE_SECONDS)
        if restore_after_action and not self._set_cursor_pos(*origin):
            raise NativePointerUnavailable(
                origin,
                cursor_movement_failed=True,
                origin_position=destination,
                failure_stage="restore_cursor_after_action",
            )
        return origin

    def move_to_and_drag(
        self,
        source: ControlTarget,
        destination: ControlTarget,
        *,
        animate: bool,
        validate_before_action: Callable[[], None],
        validate_before_release: Callable[[], None],
        restore_after_action: bool = False,
        timing_callback: Callable[[str, int, bool], None] | None = None,
        fast: bool = False,
    ) -> tuple[int, int]:
        """Drag from a validated source to a validated destination and always release."""
        self._approve_action(
            "Drag",
            f"{source.name or source.control_type} to {destination.name or destination.control_type}",
        )
        with _measure_stage(timing_callback, "movement_to_drag_source"):
            if fast:
                left, top, right, bottom = source.rectangle
                source_point = ((left + right) // 2, (top + bottom) // 2)
                current = self._read_position_or_fail(source_point, None)
                if current == source_point and not self._mouse_button_down():
                    origin = previous_position = current
                else:
                    origin, source_point, previous_position = self._animate_to_target(
                        source, False, timing_callback
                    )
            else:
                origin, source_point, previous_position = self._animate_to_target(
                    source, animate, timing_callback
                )
        self._raise_if_escape_pressed()
        validate_before_action()
        self._show_target_feedback(source)
        self._ensure_cursor_at(source_point, previous_position, timing_callback)
        if not fast:
            self._emit_hover_move(source, source_point, origin)
            time.sleep(self._HOVER_DWELL_SECONDS)
        validate_before_action()
        down = (_Input * 1)(
            _Input(type=self._INPUT_MOUSE, mi=_MouseInput(0, 0, 0, self._LEFTDOWN, 0, 0))
        )
        if self._send_input(1, down, ctypes.sizeof(_Input)) != 1:
            raise NativePointerUnavailable(source_point, cursor_movement_failed=False)
        released = False
        self._drag_button_down = True
        try:
            # Give the destination app one input cycle to establish mouse capture.
            with _measure_stage(timing_callback, "drag_press_settle"):
                time.sleep(self._CLICK_SETTLE_SECONDS)
            with _measure_stage(timing_callback, "drag_movement"):
                _, destination_point, destination_previous = self._animate_to_target(
                    destination, animate or fast, timing_callback, curved=False, fast_drag=fast
                )
            self._ensure_cursor_at(
                destination_point, destination_previous, timing_callback, curved=False
            )
            self._raise_if_escape_pressed()
            with _measure_stage(timing_callback, "validation_before_release"):
                validate_before_release()
            self._show_target_feedback(destination)
            up = (_Input * 1)(
                _Input(type=self._INPUT_MOUSE, mi=_MouseInput(0, 0, 0, self._LEFTUP, 0, 0))
            )
            with _measure_stage(timing_callback, "drag_release"):
                if self._send_input(1, up, ctypes.sizeof(_Input)) != 1:
                    raise NativePointerUnavailable(destination_point, cursor_movement_failed=False)
            released = True
            with _measure_stage(timing_callback, "drag_release_settle"):
                time.sleep(self._CLICK_SETTLE_SECONDS)
            if restore_after_action and not self._set_cursor_pos(*origin):
                raise NativePointerUnavailable(
                    origin,
                    cursor_movement_failed=True,
                    origin_position=destination_point,
                    failure_stage="restore_cursor_after_action",
                )
            return origin
        finally:
            self._drag_button_down = False
            if not released:
                up = (_Input * 1)(
                    _Input(type=self._INPUT_MOUSE, mi=_MouseInput(0, 0, 0, self._LEFTUP, 0, 0))
                )
                self._send_input(1, up, ctypes.sizeof(_Input))

    def _emit_hover_move(
        self,
        target: ControlTarget,
        destination: tuple[int, int],
        origin: tuple[int, int],
    ) -> None:
        """Inject a real move from outside the target bounds into the target."""
        hover_start = self._hover_entry_point(target, origin)
        if not self._set_cursor_pos(*hover_start):
            raise NativePointerUnavailable(
                destination,
                cursor_movement_failed=True,
                origin_position=origin,
                failure_stage="set_cursor_before_hover",
            )
        for step in range(1, self._HOVER_EVENT_STEPS + 1):
            point = (
                round(
                    hover_start[0]
                    + (destination[0] - hover_start[0]) * step / self._HOVER_EVENT_STEPS
                ),
                round(
                    hover_start[1]
                    + (destination[1] - hover_start[1]) * step / self._HOVER_EVENT_STEPS
                ),
            )
            if self._send_absolute_move(point) != 1:
                raise NativePointerUnavailable(
                    destination,
                    cursor_movement_failed=True,
                    origin_position=origin,
                    failure_stage="hover_move_event_rejected",
                    native_details=getattr(self, "_last_hover_move_failure", None),
                )
            if step < self._HOVER_EVENT_STEPS:
                time.sleep(self._HOVER_EVENT_INTERVAL_SECONDS)
        if self.position() != destination and not self._set_cursor_pos(*destination):
            raise NativePointerUnavailable(
                destination,
                cursor_movement_failed=True,
                origin_position=origin,
                failure_stage="set_cursor_after_hover",
            )
        if self.position() != destination:
            raise NativePointerUnavailable(
                destination,
                cursor_movement_failed=True,
                origin_position=origin,
                failure_stage="hover_destination_mismatch",
            )
        self._ensure_cursor_at(destination, destination)

    def move_to(
        self,
        target: ControlTarget,
        *,
        animate: bool,
        validate_after_move: Callable[[], None],
        highlight_rectangle: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int]:
        """Move to a grounded control and stop without sending a click."""
        self._approve_action(
            "Move pointer", f"{target.name or target.control_type} at {target.rectangle}"
        )
        origin, destination, previous_position = self._animate_to_target(target, animate)
        self._raise_if_escape_pressed()
        validate_after_move()
        self._raise_if_escape_pressed()
        self._ensure_cursor_at(destination, previous_position)
        self._emit_hover_move(target, destination, origin)
        time.sleep(self._HOVER_DWELL_SECONDS)
        self._raise_if_escape_pressed()
        self._ensure_cursor_at(destination, previous_position)
        validate_after_move()
        self._show_target_feedback(target, highlight_rectangle)
        return origin

    def _show_target_feedback(self, target, rectangle=None) -> None:
        callback = getattr(self, "_target_feedback", None)
        if callback is not None:
            try:
                callback(
                    rectangle or target.rectangle,
                    getattr(target, "companion_message", None) or target.name,
                )
            except Exception:
                pass

    def _animate_to_target(
        self,
        target: ControlTarget,
        animate: bool,
        timing_callback: Callable[[str, int, bool], None] | None = None,
        *,
        curved: bool = True,
        fast_drag: bool = False,
    ) -> tuple[tuple[int, int], tuple[int, int], tuple[int, int]]:
        """Animate to the center of a target while watching for user interruption."""
        left, top, right, bottom = target.rectangle
        destination = ((left + right) // 2, (top + bottom) // 2)
        origin = (
            self._read_position_or_fail(destination, None)
            if getattr(self, "_drag_button_down", False)
            else self._wait_for_pointer_idle_impl(destination)
        )
        self._move_along_route(
            origin, destination, animate, timing_callback, curved=curved, fast_drag=fast_drag
        )
        previous_position = self._read_position_or_fail(destination, origin)
        self._ensure_cursor_at(destination, previous_position, timing_callback, curved=curved)
        return origin, destination, destination

    def _monitor_bounds(self) -> list[tuple[int, int, int, int]]:
        """Read physical desktop rectangles in the process's DPI coordinate space."""
        bounds = []
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        @callback_type
        def collect(_monitor, _dc, rect, _data):
            value = rect.contents
            bounds.append((value.left, value.top, value.right, value.bottom))
            return True

        enum_monitors = self._user32.EnumDisplayMonitors
        enum_monitors.argtypes = (
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            callback_type,
            wintypes.LPARAM,
        )
        enum_monitors.restype = wintypes.BOOL
        if not enum_monitors(None, None, collect, 0):
            return []
        return bounds

    def _move_along_route(
        self, origin, destination, animate, timing_callback=None, *, curved=True, fast_drag=False
    ):
        """Move through visible monitor rectangles and resume after user input."""
        duration = self._MOVE_DURATION_SECONDS
        if self._movement_duration_provider is not None:
            try:
                duration = max(0.2, min(3.0, float(self._movement_duration_provider())))
            except (OSError, TypeError, ValueError):
                duration = self._MOVE_DURATION_SECONDS
        easing = "linear"
        if self._easing_provider is not None:
            try:
                easing = self._easing_provider()
            except (OSError, TypeError, ValueError):
                pass
        if fast_drag:
            duration = max(
                self._FAST_DRAG_MIN_SECONDS,
                min(self._FAST_DRAG_MAX_SECONDS,
                    self._distance(origin, destination) / self._FAST_DRAG_PIXELS_PER_SECOND),
            )
            easing = "linear"
        while True:
            monitors = self._monitor_bounds() if animate else []
            route = screen_route(origin, destination, monitors) if animate else [destination]
            # Unknown or disconnected layouts retain Windows' native movement behavior.
            route = route or [destination]
            points = [origin, *route]
            lengths = [self._distance(a, b) for a, b in zip(points, points[1:], strict=False)]
            total_length = max(1, sum(lengths))
            previous = origin
            interrupted = False
            for start, end, length in zip(points, points[1:], lengths, strict=False):
                segment_duration = duration * length / total_length
                midpoint = ((start[0] + end[0]) // 2, (start[1] + end[1]) // 2)
                refresh = refresh_rate_at(midpoint) if animate else 60.0
                steps = (
                    max(
                        1,
                        min(
                            720,
                            max(
                                ceil(length / self._MAX_STEP_PIXELS),
                                ceil(segment_duration * refresh),
                            ),
                        ),
                    )
                    if animate
                    else 1
                )
                control = (
                    arc_control_point(start, end, monitors)
                    if curved and animate
                    else (
                        (start[0] + end[0]) / 2,
                        (start[1] + end[1]) / 2,
                    )
                )
                segment_started = time.perf_counter()
                for step in range(1, steps + 1):
                    self._raise_if_escape_pressed()
                    current = self._read_position_or_fail(destination, previous)
                    if self._distance(current, previous) > self._USER_MOVE_TOLERANCE_PIXELS:
                        origin = self._wait_for_pointer_idle(destination, timing_callback)
                        interrupted = True
                        break
                    ratio = easing_value(easing, step / steps)
                    point = point_on_arc(start, end, control, ratio)
                    if not self._set_cursor_pos(*point):
                        raise NativePointerUnavailable(
                            destination, cursor_movement_failed=True, origin_position=previous
                        )
                    # Windows can clamp requests in monitor gaps. Do not mistake its own
                    # actual cursor position for user movement on the next iteration.
                    previous = self._read_position_or_fail(destination, previous)
                    callback = getattr(self, "_movement_feedback", None)
                    if animate and callback is not None and previous != current:
                        try:
                            callback(current, previous)
                        except Exception:
                            pass  # Optional visual feedback must not interrupt input.
                    if animate and length:
                        remaining = (
                            segment_started + segment_duration * step / steps - time.perf_counter()
                        )
                        if remaining > 0:
                            time.sleep(remaining)
                if interrupted:
                    break
            if not interrupted:
                return

    def _ensure_cursor_at(
        self,
        destination: tuple[int, int],
        previous_position: tuple[int, int],
        timing_callback: Callable[[str, int, bool], None] | None = None,
        *,
        curved: bool = True,
    ) -> None:
        """Resume the route from the user's latest cursor position after motion."""
        current = self._read_position_or_fail(destination, previous_position)
        if self._distance(current, destination) > self._USER_MOVE_TOLERANCE_PIXELS:
            origin = self._wait_for_pointer_idle(destination, timing_callback)
            self._animate_from(origin, destination, timing_callback, curved=curved)
            current = self._read_position_or_fail(destination, origin)
            if self._distance(current, destination) > self._USER_MOVE_TOLERANCE_PIXELS:
                raise NativePointerUnavailable(
                    destination, cursor_movement_failed=True, origin_position=current
                )

    def _wait_for_pointer_idle(
        self,
        destination: tuple[int, int],
        timing_callback: Callable[[str, int, bool], None] | None = None,
    ) -> tuple[int, int]:
        """Pause for the user to stop moving, then return the actual cursor position."""
        with _measure_stage(timing_callback, "pointer_interruption_pause"):
            return self._wait_for_pointer_idle_impl(destination)

    def _wait_for_pointer_idle_impl(self, destination: tuple[int, int]) -> tuple[int, int]:
        if getattr(self, "_drag_button_down", False):
            # Release an in-flight drag before yielding the pointer.
            raise UserInterruptedPointerMove("pointer_interrupted_during_drag")
        current = self._read_position_or_fail(destination, None)
        stable_since = time.monotonic()
        while True:
            self._raise_if_cancelled()
            time.sleep(0.05)
            updated = self._read_position_or_fail(destination, current)
            now = time.monotonic()
            if self._mouse_button_down() or (
                self._distance(updated, current) > self._POINTER_IDLE_MOVEMENT_PIXELS
            ):
                current = updated
                stable_since = now
            elif now - stable_since >= self._POINTER_IDLE_SECONDS:
                return updated

    def wait_for_pointer_idle(self) -> None:
        self._wait_for_pointer_idle_impl(self.position())

    def _animate_from(
        self,
        origin: tuple[int, int],
        destination: tuple[int, int],
        timing_callback: Callable[[str, int, bool], None] | None = None,
        *,
        curved: bool = True,
    ) -> None:
        """Animate a resumed route from the cursor's current position."""
        self._move_along_route(origin, destination, True, timing_callback, curved=curved)

    def _read_position_or_fail(
        self,
        destination: tuple[int, int],
        origin_position: tuple[int, int] | None,
    ) -> tuple[int, int]:
        try:
            return self.position()
        except OSError:
            raise NativePointerUnavailable(
                destination,
                cursor_movement_failed=True,
                origin_position=origin_position,
            ) from None

    def check_interruption(self) -> None:
        """Stop a pending pointer chain if Escape is pressed."""
        self._raise_if_escape_pressed()

    def _raise_if_cancelled(self) -> None:
        if getattr(self, "_cancel_requested", lambda: False)():
            raise UserInterruptedPointerMove("The user cancelled the request.")
        if self._get_async_key_state(0x1B) & 0x8000:
            raise UserInterruptedPointerMove("Escape cancelled the pointer action.")

    def _mouse_button_down(self) -> bool:
        # An injected drag holds the left button until Windows gets the release.
        buttons = (0x02, 0x04) if getattr(self, "_drag_button_down", False) else (0x01, 0x02, 0x04)
        return any(self._get_async_key_state(button) & 0x8000 for button in buttons)

    def _raise_if_escape_pressed(self) -> None:
        self._raise_if_cancelled()
        if self._mouse_button_down():
            if getattr(self, "_drag_button_down", False):
                raise UserInterruptedPointerMove("pointer_interrupted_during_drag")
            self.wait_for_pointer_idle()

    @staticmethod
    def _distance(first: tuple[int, int], second: tuple[int, int]) -> int:
        return max(abs(first[0] - second[0]), abs(first[1] - second[1]))
