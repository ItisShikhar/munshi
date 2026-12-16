"""Manage the system cursor and companion during a request."""

import logging
import os
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication

from desktop_agent.platform.windows.system_cursor import WindowsSystemCursor


class CursorSession(QObject):
    """Apply the configured cursor and notify the animated companion."""

    session_active_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self._session_active = False
        self._system_cursor = WindowsSystemCursor()
        self._cursor_style = "default"
        self._sound_enabled_provider = lambda: True

    def set_sound_enabled_provider(self, provider) -> None:
        self._sound_enabled_provider = provider

    def activate(self) -> None:
        self._session_active = True
        self.session_active_changed.emit(True)
        if self._cursor_style == "glow" and not self._system_cursor.install():
            logging.getLogger(__name__).warning("Could not install the active cursor")
        if os.name == "nt" and self._sound_enabled_provider():
            try:
                import winsound

                sound = Path(__file__).resolve().parents[2] / "assets" / "sounds" / "activation.wav"
                winsound.PlaySound(
                    str(sound), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
                )
            except OSError:
                logging.getLogger(__name__).warning("Could not play the activation sound")

    @Slot(str)
    def set_cursor_style(self, style: str) -> None:
        self._cursor_style = style
        if not self._session_active:
            return
        succeeded = (
            self._system_cursor.install() if style == "glow" else self._system_cursor.restore()
        )
        if not succeeded:
            logging.getLogger(__name__).warning("Could not update the system cursor")

    def end_session(self) -> None:
        self._session_active = False
        self.session_active_changed.emit(False)
        if not self._system_cursor.restore():
            logging.getLogger(__name__).error("Could not restore the system cursor")

    @staticmethod
    def _native_to_qt_position(position: tuple[int, int]) -> tuple[int, int]:
        """Map Windows physical screen pixels to the matching Qt logical display."""
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = (
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            )

        point = wintypes.POINT(*position)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        monitor_from_point = user32.MonitorFromPoint
        monitor_from_point.argtypes = (wintypes.POINT, wintypes.DWORD)
        monitor_from_point.restype = wintypes.HANDLE
        monitor = monitor_from_point(point, 2)
        if not monitor:
            return position

        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        get_monitor_info = user32.GetMonitorInfoW
        get_monitor_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(MonitorInfo))
        get_monitor_info.restype = wintypes.BOOL
        if not get_monitor_info(monitor, ctypes.byref(info)):
            return position

        screen = next(
            (
                candidate
                for candidate in QGuiApplication.screens()
                if candidate.name().casefold() == info.szDevice.casefold()
            ),
            None,
        )
        if screen is None:
            # Qt may expose a monitor's friendly name instead of its Windows
            # device name. Qt keeps the native monitor origin in its geometry.
            screen = next(
                (
                    candidate
                    for candidate in QGuiApplication.screens()
                    if candidate.geometry().x() == info.rcMonitor.left
                    and candidate.geometry().y() == info.rcMonitor.top
                ),
                None,
            )
        if screen is None:
            return position
        geometry = screen.geometry()
        scale = screen.devicePixelRatio()
        return (
            geometry.x() + round((position[0] - info.rcMonitor.left) / scale),
            geometry.y() + round((position[1] - info.rcMonitor.top) / scale),
        )
