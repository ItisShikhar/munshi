"""Conservative Task View activation for one uniquely identified Windows window."""

import ctypes
import os
import time
from ctypes import wintypes

from desktop_agent.application.errors import ActionTargetChanged, UserInterruptedPointerMove
from desktop_agent.domain.desktop_action import ControlTarget
from desktop_agent.platform.windows.text_input import _Input, _KeyboardInput


class WindowsTaskViewActivation:
    """Select a Task View item only when its identity can be checked locally."""

    _SHELL_CLASSES = frozenset({"MultitaskingViewFrame", "Windows.UI.Core.CoreWindow"})
    _SHELL_EXECUTABLES = frozenset({"explorer.exe", "shellexperiencehost.exe"})
    _TASK_VIEW_TITLES = frozenset({"task view", "task switching"})

    def __init__(self, observer, pointer, diagnostics, visual_cursor_presenter) -> None:
        self._observer = observer
        self._pointer = pointer
        self._diagnostics = diagnostics
        self._present = visual_cursor_presenter
        self._action_feedback = None

    def set_action_feedback(self, callback) -> None:
        self._action_feedback = callback

    def set_action_approval(self, callback) -> None:
        self._action_approval = callback

    @staticmethod
    def _window_title(handle: int) -> str:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        length = user32.GetWindowTextLengthW(wintypes.HWND(handle))
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(wintypes.HWND(handle), buffer, len(buffer))
        return buffer.value.strip()

    @classmethod
    def _unique_window_title(cls, identity: tuple[int, int]) -> str | None:
        """Reject empty or duplicated titles instead of guessing between windows."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if not user32.IsWindow(wintypes.HWND(identity[0])):
            return None
        pid = wintypes.DWORD()
        if (
            not user32.GetWindowThreadProcessId(wintypes.HWND(identity[0]), ctypes.byref(pid))
            or pid.value != identity[1]
        ):
            return None
        title = cls._window_title(identity[0])
        if not title:
            return None
        matching = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def collect(handle, _param):
            if user32.IsWindowVisible(handle) and cls._window_title(int(handle)) == title:
                matching.append(int(handle))
            return True

        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL
        if not user32.EnumWindows(collect, 0) or matching != [identity[0]]:
            return None
        return title

    @classmethod
    def _is_task_view(cls, identity: tuple[int, int]) -> bool:
        """Accept only recognized shell windows; unknown variants fail closed."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        class_buffer = ctypes.create_unicode_buffer(256)
        if not user32.GetClassNameW(wintypes.HWND(identity[0]), class_buffer, len(class_buffer)):
            return False
        if class_buffer.value not in cls._SHELL_CLASSES:
            return False
        title = cls._window_title(identity[0]).casefold()
        if class_buffer.value != "MultitaskingViewFrame" and title not in cls._TASK_VIEW_TITLES:
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        process = kernel32.OpenProcess(0x1000, False, identity[1])
        if not process:
            return False
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            kernel32.QueryFullProcessImageNameW.argtypes = (
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            )
            if not kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length)):
                return False
            return os.path.basename(path.value).casefold() in cls._SHELL_EXECUTABLES
        finally:
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel32.CloseHandle(process)

    @staticmethod
    def _send_keys(*events: tuple[int, bool]) -> bool:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send_input = user32.SendInput
        send_input.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
        send_input.restype = wintypes.UINT
        inputs = (_Input * len(events))(
            *(
                _Input(type=1, ki=_KeyboardInput(key, 0, 0x0002 if up else 0, 0, 0))
                for key, up in events
            )
        )
        sent = send_input(len(inputs), inputs, ctypes.sizeof(_Input))
        if sent != len(inputs):
            keys = tuple(dict.fromkeys(key for key, up in reversed(events) if not up))
            releases = (_Input * len(keys))(
                *(_Input(type=1, ki=_KeyboardInput(key, 0, 0x0002, 0, 0)) for key in keys)
            )
            send_input(len(releases), releases, ctypes.sizeof(_Input))
        return sent == len(inputs)

    def activate(
        self,
        identity: tuple[int, int],
        request_id: str,
        *,
        animate: bool,
        use_native_cursor: bool,
        preserve_view_on_failure: bool = False,
    ) -> bool:
        if os.name != "nt":
            return False
        title = self._unique_window_title(identity)
        if not title:
            self._diagnostics.record_event(
                request_id, "task_view_unavailable", reason="window_title_ambiguous"
            )
            return False
        if self._is_task_view(self._observer.foreground_identity()):
            return False
        callback = getattr(self, "_action_approval", None)
        if callback is not None:
            callback("Open Task View", "Press Windows + Tab to switch windows.")
        if not self._send_keys((0x5B, False), (0x09, False), (0x09, True), (0x5B, True)):
            return False
        if self._action_feedback is not None:
            self._action_feedback(["WIN", "TAB"])
        task_view_identity = None
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                current = self._observer.foreground_identity()
                if self._is_task_view(current):
                    task_view_identity = current
                    break
                time.sleep(0.1)
            if task_view_identity is None:
                self._diagnostics.record_event(
                    request_id, "task_view_unavailable", reason="shell_not_identified"
                )
                return False
            from pywinauto import Desktop

            task_view = Desktop(backend="uia").window(handle=task_view_identity[0]).wrapper_object()
            matches = []
            for index, item in enumerate(task_view.iter_descendants()):
                if index >= 800:
                    break
                try:
                    if (
                        str(item.element_info.name or "").strip() == title
                        and str(item.element_info.control_type or "") in {"Button", "ListItem"}
                        and item.is_visible()
                        and item.is_enabled()
                    ):
                        matches.append(item)
                except Exception:
                    continue
            if len(matches) != 1:
                self._diagnostics.record_event(
                    request_id,
                    "task_view_unavailable",
                    reason="thumbnail_not_unique",
                    match_count=len(matches),
                )
                return False
            tile = matches[0]
            rect = tile.rectangle()
            bounds = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
            if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                return False
            point = ((bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2)

            def validate_tile() -> None:
                if (
                    self._observer.foreground_identity() != task_view_identity
                    or not self._is_task_view(task_view_identity)
                ):
                    raise ActionTargetChanged("task_view_changed")
                if self._unique_window_title(identity) != title:
                    raise ActionTargetChanged("task_view_target_changed")
                current = tile.rectangle()
                if (
                    (current.left, current.top, current.right, current.bottom) != bounds
                    or not tile.is_enabled()
                    or not tile.is_visible()
                ):
                    raise ActionTargetChanged("task_view_tile_changed")
                hit = Desktop(backend="uia").from_point(*point).element_info
                for _ in range(32):
                    if hit is None:
                        break
                    if hit == tile.element_info:
                        return
                    hit = hit.parent
                raise ActionTargetChanged("task_view_tile_obscured")

            target = ControlTarget("task-view-tile", title, "Button", "", True, bounds)
            origin = self._pointer.position()
            self._present((origin, point), animate)
            self._pointer.move_to_and_click(
                target,
                animate=animate,
                validate_before_click=validate_tile,
                restore_after_action=not use_native_cursor,
            )
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                if self._observer.foreground_identity() == identity:
                    return True
                time.sleep(0.05)
            return False
        except UserInterruptedPointerMove:
            raise
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "task_view_failed",
                exception_type=type(exc).__name__,
                reason=str(exc)[:200],
            )
            return False
        finally:
            if not preserve_view_on_failure:
                try:
                    if (
                        task_view_identity is not None
                        and self._observer.foreground_identity() == task_view_identity
                    ):
                        if self._send_keys((0x1B, False), (0x1B, True)):
                            if self._action_feedback is not None:
                                self._action_feedback(["ESC"])
                except Exception:
                    pass
