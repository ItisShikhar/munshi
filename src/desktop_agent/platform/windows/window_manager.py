"""Windows foreground activation for applications named in an action request."""

import ctypes
import ntpath
import os
import re
import shutil
import time
from pathlib import Path
from threading import Event, RLock
from typing import Any

from desktop_agent.application.errors import WindowActivationError
from desktop_agent.application.usage_context import check_request_cancelled, launch_trace_context
from desktop_agent.domain.desktop_action import WindowActivation
from desktop_agent.i18n import PRODUCT_NAME
from desktop_agent.platform.windows.application_catalog import WindowsApplicationCatalog
from desktop_agent.platform.windows.window_state import (
    cloaked_status,
    usable_app_candidate,
    window_state,
)


class WindowsWindowManager:
    """Resolve app names from a startup catalog and manage their top-level windows."""

    def __init__(self) -> None:
        self._application_catalog = WindowsApplicationCatalog.load_snapshot()
        self._catalog_lock = RLock()
        self._initial_catalog_scan = Event()
        if self._application_catalog.application_names:
            self._initial_catalog_scan.set()
        self._last_catalog_refresh_status: str | None = None

    def set_action_approval(self, callback) -> None:
        self._action_approval = callback

    def _approve_action(self, title: str, detail: str) -> None:
        callback = getattr(self, "_action_approval", None)
        if callback is not None:
            callback(title, detail)

    @staticmethod
    def process_status(process_id: int) -> str:
        """Return running, exited, or unknown using a zero-timeout OS process wait."""
        if os.name != "nt" or process_id <= 0:
            return "unknown"
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        wait_for_single_object = kernel32.WaitForSingleObject
        wait_for_single_object.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait_for_single_object.restype = wintypes.DWORD
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        # SYNCHRONIZE is sufficient for WaitForSingleObject and avoids reading
        # process memory or requiring broad query permissions.
        handle = open_process(0x00100000, False, process_id)
        if not handle:
            return "exited" if ctypes.get_last_error() == 87 else "unknown"
        try:
            wait_result = wait_for_single_object(handle, 0)
            if wait_result == 0x00000102:  # WAIT_TIMEOUT
                return "running"
            if wait_result == 0x00000000:  # WAIT_OBJECT_0
                return "exited"
            return "unknown"
        finally:
            close_handle(handle)

    def window_dpi(self, identity: tuple[int, int]) -> int:
        """Return the current DPI for a verified window."""
        from ctypes import wintypes

        from desktop_agent.platform.windows.ui_automation import WindowsUIAutomation

        WindowsUIAutomation().window_bounds_for_identity(identity)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_dpi = user32.GetDpiForWindow
        get_dpi.argtypes = (wintypes.HWND,)
        get_dpi.restype = wintypes.UINT
        dpi = get_dpi(wintypes.HWND(identity[0]))
        if not dpi:
            raise OSError(ctypes.get_last_error(), "GetDpiForWindow failed")
        return int(dpi)

    def minimize_own_window(self, identity: tuple[int, int]) -> None:
        """Minimize a verified window owned by this process without closing it."""
        from ctypes import wintypes

        if identity[1] != os.getpid():
            raise ValueError("The window does not belong to this process")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = wintypes.HWND(identity[0])
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or pid.value != identity[1]:
            raise RuntimeError("The window identity changed")
        user32.PostMessageW.argtypes = (
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        user32.PostMessageW.restype = wintypes.BOOL
        if not user32.PostMessageW(hwnd, 0x0112, 0xF020, 0):  # WM_SYSCOMMAND, SC_MINIMIZE
            raise OSError(ctypes.get_last_error(), "Could not minimize the assistant window")

    def show_desktop(self) -> tuple[tuple[int, int], ...]:
        """Minimize visible task windows and return the windows actually minimized."""
        self._approve_action("Show desktop", "Minimize the visible application windows.")
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetWindow.restype = wintypes.HWND
        user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        candidates: list[tuple[int, int]] = []

        @callback_type
        def collect(hwnd, _parameter):
            name = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, name, len(name))
            ex_style = user32.GetWindowLongW(hwnd, -20)
            if (
                not user32.IsWindowVisible(hwnd)
                or user32.IsIconic(hwnd)
                or name.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
                or (ex_style & 0x80 and not ex_style & 0x40000)
                or (user32.GetWindow(hwnd, 4) and not ex_style & 0x40000)
            ):
                return True
            pid = wintypes.DWORD()
            if user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
                candidates.append((int(hwnd), int(pid.value)))
            return True

        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL
        if not user32.EnumWindows(collect, 0):
            raise OSError(ctypes.get_last_error(), "Could not enumerate windows")
        for handle, _pid in candidates:
            user32.ShowWindowAsync(wintypes.HWND(handle), 6)  # SW_MINIMIZE
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if all(user32.IsIconic(wintypes.HWND(handle)) for handle, _ in candidates):
                break
            time.sleep(0.05)
        minimized = tuple(
            identity for identity in candidates if user32.IsIconic(wintypes.HWND(identity[0]))
        )
        if len(minimized) != len(candidates):
            self.restore_desktop_windows(minimized)
            raise RuntimeError("Some windows did not minimize; restored the windows that did")
        return minimized

    def restore_desktop_windows(self, identities: tuple[tuple[int, int], ...]) -> None:
        """Restore captured windows still minimized and still owned by the same process."""
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
        for handle, expected_pid in reversed(identities):
            hwnd = wintypes.HWND(handle)
            pid = wintypes.DWORD()
            if (
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                and pid.value == expected_pid
                and user32.IsIconic(hwnd)
            ):
                user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE

    def is_desktop_window(self, identity: tuple[int, int]) -> bool:
        """Check that the foreground target is a Windows desktop shell surface."""
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = wintypes.HWND(identity[0])
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.restype = ctypes.c_int
        name = ctypes.create_unicode_buffer(256)
        return bool(
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            and pid.value == identity[1]
            and user32.GetClassNameW(hwnd, name, len(name))
            and name.value in {"Progman", "WorkerW", "SHELLDLL_DefView"}
        )

    def minimize_window_covering_point(self, point: tuple[int, int]) -> tuple[int, int] | None:
        """Minimize the top-level window covering a desktop point, if it is an app window."""
        self._approve_action("Minimize window", f"The window covering {point}.")
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
        handle = user32.WindowFromPoint(wintypes.POINT(*point))
        root = user32.GetAncestor(handle, 2) if handle else None
        if not root:
            return None
        pid = wintypes.DWORD()
        name = ctypes.create_unicode_buffer(256)
        if not user32.GetWindowThreadProcessId(root, ctypes.byref(pid)):
            return None
        user32.GetClassNameW(root, name, len(name))
        if name.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
            return None
        if user32.IsIconic(root):
            return None
        identity = (int(root), int(pid.value))
        user32.ShowWindowAsync(root, 6)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if user32.IsIconic(root):
                return identity
            time.sleep(0.05)
        raise RuntimeError("The window covering the desktop icon did not minimize")

    def set_window_bounds(
        self,
        identity: tuple[int, int],
        expected_bounds: tuple[int, int, int, int],
        new_bounds: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int]:
        """Move a normal window without activating it, after checking its identity and bounds."""
        self._approve_action("Move or resize window", f"Window {identity[0]} to {new_bounds}.")
        from ctypes import wintypes

        from desktop_agent.platform.windows.ui_automation import WindowsUIAutomation

        if os.name != "nt":
            raise RuntimeError("Window movement is available only on Windows")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = wintypes.HWND(identity[0])
        user32.IsZoomed.argtypes = (wintypes.HWND,)
        user32.IsZoomed.restype = wintypes.BOOL
        if user32.IsZoomed(hwnd):
            raise RuntimeError("Cannot reposition a maximized window")
        observer = WindowsUIAutomation()
        if observer.window_bounds_for_identity(identity) != expected_bounds:
            raise RuntimeError("Window changed before repositioning")
        left, top, right, bottom = new_bounds
        if right <= left or bottom <= top:
            raise ValueError("Invalid requested window bounds")
        set_pos = user32.SetWindowPos
        set_pos.argtypes = (
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        )
        set_pos.restype = wintypes.BOOL
        if not set_pos(hwnd, None, left, top, right - left, bottom - top, 0x0004 | 0x0010):
            raise OSError(ctypes.get_last_error(), "SetWindowPos failed")
        return observer.window_bounds_for_identity(identity)

    def replace_application_catalog(self, catalog: WindowsApplicationCatalog) -> bool:
        """Publish a refreshed catalog in one atomic reference swap."""
        with self._catalog_lock:
            published = bool(catalog.application_names) and (
                not self._application_catalog.application_names or catalog.can_publish_refresh
            )
            if published:
                self._application_catalog = catalog
            self._last_catalog_refresh_status = str(
                catalog.diagnostics_context["application_catalog_status"],
            )
            self._initial_catalog_scan.set()
            return published

    def application_context(self, *, wait_for_initial: bool = False) -> dict[str, object]:
        """Return sanitized names for launchable apps, without executable paths."""
        if wait_for_initial:
            self._initial_catalog_scan.wait(WindowsApplicationCatalog.REFRESH_QUERY_TIMEOUT_SECONDS)
        with self._catalog_lock:
            catalog = self._application_catalog
            last_refresh_status = self._last_catalog_refresh_status
        diagnostics = catalog.diagnostics_context
        if last_refresh_status is None and not catalog.application_names:
            diagnostics["application_catalog_status"] = "initializing"
        return {
            "launchable_applications": list(catalog.application_names),
            "application_catalog_details": catalog.application_details,
            "application_catalog_last_refresh_status": last_refresh_status,
            **diagnostics,
        }

    def wait_for_application_catalog(self, cancel_requested=None) -> bool:
        while not self._initial_catalog_scan.wait(0.2):
            if cancel_requested is not None and cancel_requested():
                return False
        with self._catalog_lock:
            return bool(self._application_catalog.application_names)

    def resolve_catalog_application_name(self, reference: str) -> str | None:
        with self._catalog_lock:
            application = self._application_catalog.resolve(reference)
        return application.name if application is not None else None

    def agent_window_info(
        self, identity: tuple[int, int], *, include_title: bool = False
    ) -> dict[str, object]:
        """Read fresh window state and reject handles whose owner has changed."""
        import win32gui
        import win32process

        handle, expected_pid = identity
        if not win32gui.IsWindow(handle):
            raise ValueError("window_closed")
        _, pid = win32process.GetWindowThreadProcessId(handle)
        if pid != expected_pid:
            raise ValueError("window_identity_changed")
        minimized = bool(win32gui.IsIconic(handle))
        visible = bool(win32gui.IsWindowVisible(handle))
        cloaked = cloaked_status(handle)
        result = {
            "handle": handle,
            "process_id": pid,
            "bounds": tuple(win32gui.GetWindowRect(handle)),
            "minimized": minimized,
            "visible": visible,
            "state": window_state(
                visible=visible,
                minimized=minimized,
                cloaked=cloaked,
                foreground=handle == win32gui.GetForegroundWindow(),
            ),
        }
        if include_title:
            result["title"] = win32gui.GetWindowText(handle)[:512]
        return result

    def set_agent_window_state(
        self, identity: tuple[int, int], *, minimize: bool
    ) -> dict[str, object]:
        """Minimize or restore a verified window and confirm the resulting state."""
        import win32con
        import win32gui

        before = self.agent_window_info(identity)
        if before["minimized"] == minimize:
            return before
        self._approve_action(
            "Minimize window" if minimize else "Restore window",
            before.get("title") or f"Window {identity[0]}",
        )
        before = self.agent_window_info(identity)
        if before["minimized"] == minimize:
            return before
        win32gui.ShowWindowAsync(
            identity[0], win32con.SW_MINIMIZE if minimize else win32con.SW_RESTORE
        )
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            current = self.agent_window_info(identity)
            if current["minimized"] == minimize:
                return current
            time.sleep(0.05)
        raise RuntimeError("window_state_change_not_confirmed")

    def list_agent_windows(self, *, include_titles: bool = False) -> list[dict[str, object]]:
        """Enumerate individual visible top-level windows for an agent request."""
        import win32gui
        import win32process

        windows = []

        def collect(handle, _context):
            if not win32gui.IsWindowVisible(handle) or not win32gui.GetWindowTextLength(handle):
                return
            try:
                _, pid = win32process.GetWindowThreadProcessId(handle)
                if pid and pid != os.getpid():
                    windows.append(
                        self.agent_window_info((handle, pid), include_title=include_titles)
                    )
            except Exception:
                pass  # A window can close while enumeration is in progress.

        win32gui.EnumWindows(collect, None)
        return windows

    @staticmethod
    def _process_executable(process_id: int) -> str:
        """Read the executable path of a running Windows process."""
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, process_id)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def running_window_context(self) -> list[dict[str, object]]:
        """List visible top-level windows without exposing document titles."""
        if os.name != "nt":
            return []
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetForegroundWindow.restype = wintypes.HWND
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found: dict[str, dict[str, object]] = {}

        def collect(hwnd: Any, _param: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value or pid.value == os.getpid():
                return True
            path = self._process_executable(pid.value)
            if path:
                name = Path(path).stem
                key = name.casefold()
                minimized = bool(user32.IsIconic(hwnd))
                state = window_state(
                    visible=True,
                    minimized=minimized,
                    cloaked=cloaked_status(int(hwnd)),
                    foreground=int(hwnd) == int(user32.GetForegroundWindow() or 0),
                )
                priority = {
                    "foreground": 4,
                    "background": 3,
                    "minimized": 2,
                    "cloaked": 1,
                    "unknown": 0,
                }
                if key not in found or priority[state] > priority[str(found[key]["state"])]:
                    found[key] = {"process_name": name, "minimized": minimized, "state": state}
            return True

        callback = callback_type(collect)
        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL
        if not user32.EnumWindows(callback, 0):
            raise WindowActivationError("window_enumeration_failed")
        return sorted(found.values(), key=lambda item: str(item["process_name"]).casefold())

    # These fixed launch targets cover apps whose Start menu entry is not exposed
    # as a regular .lnk file on every Windows installation. Never derive a target
    # or executable command from model output.
    _DIRECT_START_APP_IDS = {
        frozenset({"paint"}): "Microsoft.Paint_8wekyb3d8bbwe!App",
    }
    _DIRECT_EXECUTABLES = {
        frozenset({"paint"}): "mspaint.exe",
    }
    _DIRECT_PROTOCOLS = {frozenset({"settings"}): "ms-settings:"}

    _STOP_WORDS = frozenset(
        {
            "about",
            "app",
            "application",
            "button",
            "can",
            "change",
            "click",
            "color",
            "colour",
            "create",
            "desktop",
            "display",
            "edit",
            "file",
            "for",
            "from",
            "here",
            "how",
            "image",
            "in",
            "into",
            "menu",
            "me",
            "monitor",
            "microsoft",
            "my",
            "new",
            "of",
            "on",
            "open",
            "palette",
            "please",
            "screen",
            "show",
            "start",
            "that",
            "the",
            "this",
            "to",
            "what",
            "where",
            "with",
            "windows",
            "colors",
            "colours",
        }
    )

    def activate_referenced_window(
        self,
        application_reference: str,
    ) -> WindowActivation | None:
        """Restore a minimized or background window for the named application."""
        if os.name != "nt":
            return None

        reference_tokens = self._reference_tokens(application_reference)
        if not reference_tokens:
            return None

        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        candidates = self._matching_windows(user32, wintypes, reference_tokens)
        if not candidates:
            return None

        best_score = max(candidate[0] for candidate in candidates)
        best_matches = [candidate for candidate in candidates if candidate[0] == best_score]
        _score, handle, _title, was_minimized, process_id = best_matches[0]
        self._approve_action("Activate window", application_reference)
        current = self.find_referenced_window(application_reference)
        if current is None or current.identity != (handle, process_id):
            raise WindowActivationError("window_changed_during_approval")
        self._activate_window(user32, wintypes, handle, was_minimized)
        return WindowActivation(
            identity=(handle, process_id),
            candidate_count=len(best_matches),
        )

    def find_referenced_window(
        self,
        application_reference: str,
    ) -> WindowActivation | None:
        """Locate a matching app window without changing the user's foreground app."""
        if os.name != "nt":
            return None

        reference_tokens = self._reference_tokens(application_reference)
        if not reference_tokens:
            return None
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        candidates = self._matching_windows(user32, wintypes, reference_tokens)
        if not candidates:
            return None
        best_score = max(candidate[0] for candidate in candidates)
        best_matches = [candidate for candidate in candidates if candidate[0] == best_score]
        _score, handle, _title, _was_minimized, process_id = best_matches[0]
        return WindowActivation(
            identity=(handle, process_id),
            candidate_count=len(best_matches),
            activated=False,
        )

    def _launchable_catalog_application(self, reference: str):
        with self._catalog_lock:
            return self._application_catalog.resolve_launch_name(reference)

    def find_catalog_launch_mention(self, text: str) -> tuple[str, str] | None:
        with self._catalog_lock:
            return self._application_catalog.find_launch_mention(text)

    def has_catalog_launch_match(self, reference: str) -> bool:
        return self._launchable_catalog_application(reference) is not None

    def ambiguous_catalog_product_names(self, reference: str) -> tuple[str, ...]:
        with self._catalog_lock:
            return self._application_catalog.ambiguous_product_names(reference)

    def open_catalog_application(self, reference: str) -> str:
        """Dispatch an exact catalog match without waiting for a foreground window."""
        application = self._launchable_catalog_application(reference)
        if application is None:
            raise WindowActivationError("catalog_launch_target_stale")

        self._approve_action("Launch application", application.name)
        check_request_cancelled()
        if self._launchable_catalog_application(reference) != application:
            raise WindowActivationError("catalog_launch_target_stale")

        for target in application.targets:
            check_request_cancelled()
            if WindowsApplicationCatalog.revalidate(target) != "resolved":
                continue
            try:
                self._dispatch_launch_target(target.launch_method, target.launch_target)
            except WindowActivationError:
                continue
            return application.name
        raise WindowActivationError("catalog_launch_target_stale")

    def _dispatch_launch_target(self, method: str, target: str) -> None:
        if method == "shortcut":
            self._open_start_menu_shortcut(Path(target))
        elif method == "start_app_id":
            self._open_start_app_id(target)
        else:
            self._shell_open(target, "known_executable_launch_failed")

    _KNOWN_FOLDER_TARGETS = {
        "Desktop": "shell:Desktop",
        "Documents": "shell:Personal",
        "Downloads": "shell:Downloads",
        "Music": "shell:My Music",
        "Pictures": "shell:My Pictures",
        "Videos": "shell:My Video",
    }

    def open_known_folder(self, name: str) -> None:
        """Let Windows resolve the current path, including folder redirection."""
        target = self._KNOWN_FOLDER_TARGETS[name]
        self._approve_action("Open folder", name)
        check_request_cancelled()
        self._shell_open(target, "known_folder_launch_failed")

    def find_switch_window(self, reference: str) -> tuple[int, int] | None:
        """Match a full window title or a unique running instance of a cataloged app."""
        reference = " ".join(reference.casefold().split())
        if not reference:
            return None
        windows = [
            info for info in self.list_agent_windows(include_titles=True)
            if info["state"] in {"foreground", "background", "minimized"}
        ]
        with self._catalog_lock:
            application = self._application_catalog.resolve_launch_name(reference)
            if application is None and self._application_catalog.has_ambiguous_name(reference):
                return None
        if application is None:
            matches = [
                (info["handle"], info["process_id"]) for info in windows
                if " ".join(info["title"].casefold().split()) == reference
            ]
            return matches[0] if len(matches) == 1 else None

        destinations = {
            ntpath.normcase(ntpath.normpath(target.destination))
            for target in application.targets
            if target.destination and ntpath.isabs(target.destination)
            and target.destination.casefold().endswith(".exe")
        }
        families = (
            target.app_id.split("!", 1)[0].casefold()
            for target in application.targets if "!" in target.app_id
        )
        packages = {tuple(family.rsplit("_", 1)) for family in families if "_" in family}
        matches = []
        paths = {}
        for info in windows:
            pid = info["process_id"]
            if pid not in paths:
                paths[pid] = ntpath.normcase(ntpath.normpath(self._process_executable(pid)))
            path = paths[pid]
            directories = Path(path).parts[:-1]
            is_packaged_app = "windowsapps" in directories and any(
                segment.startswith(name + "_") and segment.endswith("_" + publisher)
                for segment in directories
                for name, publisher in packages
            )
            if path in destinations or is_packaged_app:
                matches.append((info["handle"], pid))
        return matches[0] if len(matches) == 1 else None

    def switch_to_window(self, reference: str, identity: tuple[int, int]) -> None:
        def validate():
            if self.find_switch_window(reference) != identity:
                raise WindowActivationError("window_changed_before_switch")

        validate()
        if self.activate_window(identity, validate_after_approval=validate) is None:
            raise WindowActivationError("window_changed_before_switch")

    def launch_application(self, application_reference: str) -> WindowActivation | None:
        """Launch only a catalog-resolved app or a fixed, locally approved fallback."""
        self._approve_action("Launch application", application_reference)
        trace = launch_trace_context.get()
        started = time.perf_counter()
        if os.name != "nt":
            return None

        reference_tokens = self._reference_tokens(application_reference)
        with self._catalog_lock:
            catalog = self._application_catalog
        application = catalog.resolve(application_reference)
        launch_targets = []
        if application is not None:
            catalog_name = application.targets[0].name
            reference_tokens = self._reference_tokens(catalog_name) or set(
                re.findall(r"[a-z0-9+#.-]+", catalog_name.casefold())
            )
            launch_targets = [
                (target.launch_method, target.launch_target, target)
                for target in application.targets
            ]
        elif catalog.has_ambiguous_name(application_reference):
            raise WindowActivationError("catalog_application_ambiguous")
        elif reference_tokens:
            executable = self._known_direct_executable(reference_tokens)
            executable_path = shutil.which(executable) if executable is not None else None
            start_app_id = self._known_start_app_id(reference_tokens)
            protocol = next(
                (
                    value
                    for tokens, value in self._DIRECT_PROTOCOLS.items()
                    if tokens.issubset(reference_tokens)
                ),
                None,
            )
            launch_targets = [
                (method, target, None)
                for method, target in (
                    ("executable", executable_path),
                    ("start_app_id", start_app_id),
                    ("protocol", protocol),
                )
                if target is not None
            ]
        if trace:
            trace(
                "launch_targets_resolved",
                duration_ms=round((time.perf_counter() - started) * 1000),
                launch_methods=[method for method, _, _ in launch_targets],
                catalog_application=application.name if application else None,
                catalog_kind=application.kind if application else None,
            )
        if not launch_targets:
            return None

        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        revalidation_failed = False
        for target_type, target, catalog_entry in launch_targets:
            if catalog_entry is not None:
                check_started = time.perf_counter()
                status = catalog.revalidate(catalog_entry)
                if trace:
                    trace(
                        "launch_target_revalidated",
                        launch_method=target_type,
                        catalog_entry=catalog_entry.name,
                        status=status,
                        duration_ms=round((time.perf_counter() - check_started) * 1000),
                    )
                if status != "resolved":
                    revalidation_failed = True
                    continue
            dispatch_started = time.perf_counter()
            if trace:
                trace("launch_dispatch_started", launch_method=target_type)
            try:
                self._dispatch_launch_target(target_type, target)
            except WindowActivationError as exc:
                if trace:
                    trace(
                        "launch_dispatch_finished",
                        launch_method=target_type,
                        status="error",
                        duration_ms=round((time.perf_counter() - dispatch_started) * 1000),
                        failure_code=exc.failure_code,
                    )
                continue

            if trace:
                trace(
                    "launch_dispatch_finished",
                    launch_method=target_type,
                    status="ok",
                    duration_ms=round((time.perf_counter() - dispatch_started) * 1000),
                )

            deadline = time.monotonic() + 8.0
            poll_count = 0
            while time.monotonic() < deadline:
                poll_count += 1
                poll_started = time.perf_counter()
                candidates = self._matching_windows(user32, wintypes, reference_tokens)
                if trace:
                    trace(
                        "launch_window_poll",
                        launch_method=target_type,
                        attempt=poll_count,
                        duration_ms=round((time.perf_counter() - poll_started) * 1000),
                        candidate_count=len(candidates),
                    )
                if candidates:
                    best_window_score = max(candidate[0] for candidate in candidates)
                    best_windows = [
                        candidate for candidate in candidates if candidate[0] == best_window_score
                    ]
                    _score, handle, _title, was_minimized, process_id = best_windows[0]
                    activation_started = time.perf_counter()
                    try:
                        self._activate_window(user32, wintypes, handle, was_minimized)
                        activated = True
                    except WindowActivationError as exc:
                        if exc.failure_code != "foreground_activation_denied":
                            raise
                        activated = False
                    if trace:
                        trace(
                            "launch_window_activation",
                            launch_method=target_type,
                            duration_ms=round((time.perf_counter() - activation_started) * 1000),
                            activated=activated,
                            process_id=process_id,
                            window_handle=handle,
                        )
                    return WindowActivation(
                        identity=(handle, process_id),
                        candidate_count=len(best_windows),
                        launched=True,
                        activated=activated,
                        launch_method=target_type,
                    )
                time.sleep(0.2)
            if trace:
                trace(
                    "launch_window_wait_exhausted",
                    launch_method=target_type,
                    attempt_count=poll_count,
                )
            if application is not None:
                # A second equivalent catalog entry can open another window.
                raise WindowActivationError("launched_application_window_unavailable")
        if revalidation_failed:
            raise WindowActivationError("catalog_launch_target_stale")
        raise WindowActivationError("launched_application_window_unavailable")

    def activate_window(
        self,
        identity: tuple[int, int],
        *,
        validate_after_approval=None,
    ) -> WindowActivation | None:
        """Restore a previously captured HWND only if it still belongs to its process."""
        self._approve_action("Activate window", f"Window {identity[0]}")
        check_request_cancelled()
        if validate_after_approval is not None:
            validate_after_approval()
        if os.name != "nt":
            return None
        from ctypes import wintypes

        handle, expected_process_id = identity
        if handle <= 0 or expected_process_id <= 0:
            return None

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        is_window = user32.IsWindow
        is_window.argtypes = (wintypes.HWND,)
        is_window.restype = wintypes.BOOL
        window_handle = wintypes.HWND(handle)
        if not is_window(window_handle):
            return None

        process_id = wintypes.DWORD()
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD
        if (
            not get_window_thread_process_id(window_handle, ctypes.byref(process_id))
            or int(process_id.value) != expected_process_id
        ):
            return None

        is_iconic = user32.IsIconic
        is_iconic.argtypes = (wintypes.HWND,)
        is_iconic.restype = wintypes.BOOL
        self._activate_window(user32, wintypes, handle, bool(is_iconic(window_handle)))
        return WindowActivation(identity=identity, candidate_count=1)

    @classmethod
    def _known_start_app_id(cls, reference_tokens: set[str]) -> str | None:
        matches = [
            (len(alias_tokens), app_id)
            for alias_tokens, app_id in cls._DIRECT_START_APP_IDS.items()
            if alias_tokens.issubset(reference_tokens)
        ]
        if not matches:
            return None
        return max(matches, key=lambda item: item[0])[1]

    @classmethod
    def _known_direct_executable(cls, reference_tokens: set[str]) -> str | None:
        matches = [
            (len(alias_tokens), executable)
            for alias_tokens, executable in cls._DIRECT_EXECUTABLES.items()
            if alias_tokens.issubset(reference_tokens)
        ]
        if not matches:
            return None
        return max(matches, key=lambda item: item[0])[1]

    @classmethod
    def _reference_tokens(cls, application_reference: str) -> set[str]:
        tokens = re.findall(r"[a-z0-9+#.-]+", application_reference.casefold())
        return {token for token in tokens if len(token) >= 4 and token not in cls._STOP_WORDS}

    @staticmethod
    def _open_start_menu_shortcut(shortcut: Path) -> None:
        WindowsWindowManager._shell_open(str(shortcut), "start_menu_shortcut_launch_failed")

    @staticmethod
    def _open_start_app_id(app_id: str) -> None:
        WindowsWindowManager._shell_open(
            "explorer.exe",
            "start_app_catalog_launch_failed",
            parameters=f"shell:AppsFolder\\{app_id}",
        )

    @staticmethod
    def _shell_open(
        target: str,
        failure_code: str,
        *,
        parameters: str | None = None,
    ) -> None:
        from ctypes import wintypes

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell_execute = shell32.ShellExecuteW
        shell_execute.argtypes = (
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_int,
        )
        shell_execute.restype = ctypes.c_void_p
        result = shell_execute(None, "open", target, parameters, None, 5)
        if not result or int(result) <= 32:
            raise WindowActivationError(failure_code)

    @staticmethod
    def _matching_windows(
        user32: Any,
        wintypes: Any,
        reference_tokens: set[str],
    ) -> list[tuple[int, int, str, bool, int]]:
        is_window_visible = user32.IsWindowVisible
        is_window_visible.argtypes = (wintypes.HWND,)
        is_window_visible.restype = wintypes.BOOL
        is_iconic = user32.IsIconic
        is_iconic.argtypes = (wintypes.HWND,)
        is_iconic.restype = wintypes.BOOL
        get_window_text_length = user32.GetWindowTextLengthW
        get_window_text_length.argtypes = (wintypes.HWND,)
        get_window_text_length.restype = ctypes.c_int
        get_window_text = user32.GetWindowTextW
        get_window_text.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        get_window_text.restype = ctypes.c_int
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD

        candidates: list[tuple[int, int, str, bool, int]] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def collect_window(window_handle: Any, _parameter: int) -> bool:
            try:
                minimized = bool(is_iconic(window_handle))
                if not usable_app_candidate(
                    visible=bool(is_window_visible(window_handle)),
                    minimized=minimized,
                    cloaked=cloaked_status(int(window_handle)),
                ):
                    return True
                title_length = get_window_text_length(window_handle)
                if title_length <= 0:
                    return True
                title_buffer = ctypes.create_unicode_buffer(title_length + 1)
                get_window_text(window_handle, title_buffer, len(title_buffer))
                title = title_buffer.value.strip()
                product_tokens = set(re.findall(r"[a-z0-9+#.-]+", PRODUCT_NAME.casefold()))
                product_settings_title = f"{PRODUCT_NAME} settings".casefold()
                if title.casefold() == product_settings_title and not product_tokens.issubset(
                    reference_tokens
                ):
                    return True
                title_tokens = set(re.findall(r"[a-z0-9+#.-]+", title.casefold()))
                if not reference_tokens.issubset(title_tokens):
                    return True
                score = len(reference_tokens)
                if (
                    "paint" in reference_tokens
                    and "3d" not in reference_tokens
                    and "3d" in title_tokens
                ):
                    return True
                if not title or score == 0:
                    return True

                process_id = wintypes.DWORD()
                if not get_window_thread_process_id(
                    window_handle,
                    ctypes.byref(process_id),
                ):
                    return True
                candidates.append(
                    (score, int(window_handle), title, minimized, int(process_id.value))
                )
            except Exception:
                return True
            return True

        callback = callback_type(collect_window)
        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL
        if not user32.EnumWindows(callback, 0):
            raise WindowActivationError("window_enumeration_failed")
        return candidates

    @staticmethod
    def _activate_window(
        user32: Any,
        wintypes: Any,
        handle: int,
        was_minimized: bool,
    ) -> None:
        show_window = user32.ShowWindow
        show_window.argtypes = (wintypes.HWND, ctypes.c_int)
        show_window.restype = wintypes.BOOL
        show_window(handle, 9 if was_minimized else 5)

        bring_window_to_top = user32.BringWindowToTop
        bring_window_to_top.argtypes = (wintypes.HWND,)
        bring_window_to_top.restype = wintypes.BOOL
        bring_window_to_top(handle)

        set_foreground_window = user32.SetForegroundWindow
        set_foreground_window.argtypes = (wintypes.HWND,)
        set_foreground_window.restype = wintypes.BOOL
        set_foreground_window(handle)

        get_foreground_window = user32.GetForegroundWindow
        get_foreground_window.argtypes = ()
        get_foreground_window.restype = wintypes.HWND
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if int(get_foreground_window() or 0) == handle:
                return
            time.sleep(0.05)
        raise WindowActivationError("foreground_activation_denied")
