"""Capture an individual window with Windows Graphics Capture."""

import ctypes
import os
from ctypes import wintypes
from threading import Event

from desktop_agent.application.errors import ScreenCaptureError


def visible_frame_bounds(handle: int) -> tuple[int, int, int, int]:
    """Return physical desktop bounds corresponding to a WGC window frame."""
    if os.name != "nt" or not handle:
        raise ScreenCaptureError("A Windows window handle is required.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = (wintypes.HWND,)
    user32.IsIconic.restype = wintypes.BOOL
    if not user32.IsWindow(handle) or user32.IsIconic(handle):
        raise ScreenCaptureError("The target window is unavailable or minimized.")
    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    dwm.DwmGetWindowAttribute.argtypes = (
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    rect = wintypes.RECT()
    if dwm.DwmGetWindowAttribute(handle, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
        raise ScreenCaptureError("Windows could not read the visible window bounds.")
    bounds = (rect.left, rect.top, rect.right, rect.bottom)
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        raise ScreenCaptureError("The visible window bounds are invalid.")
    return bounds


def capture_window_frame(handle: int, *, timeout_seconds: float = 2.0, show_border: bool = True):
    """Capture with the requested border; retry with Windows defaults if unsupported."""
    try:
        return _capture_window_frame(
            handle, timeout_seconds=timeout_seconds, show_border=show_border
        )
    except Exception:
        if show_border:
            raise
        return _capture_window_frame(handle, timeout_seconds=timeout_seconds, show_border=True)


def _capture_window_frame(handle: int, *, timeout_seconds: float, show_border: bool):
    """Get one fresh BGRA frame and its verified screen bounds without activating it."""
    from PIL import Image
    from windows_capture import WindowsCapture

    bounds = visible_frame_bounds(handle)
    received = Event()
    frames: list[tuple[int, int, bytes]] = []
    capture = WindowsCapture(
        window_hwnd=handle, cursor_capture=False, draw_border=None if show_border else False
    )

    @capture.event
    def on_frame_arrived(frame, control):
        frames.append((frame.width, frame.height, frame.frame_buffer.copy().tobytes()))
        control.stop()
        received.set()

    @capture.event
    def on_closed():
        received.set()

    control = capture.start_free_threaded()
    if not received.wait(timeout_seconds):
        control.stop()
        raise ScreenCaptureError("Windows Graphics Capture did not produce a frame in time.")
    control.wait()
    if not frames:
        raise ScreenCaptureError("The window capture closed without producing a frame.")
    width, height, pixels = frames[0]
    if (width, height) != (bounds[2] - bounds[0], bounds[3] - bounds[1]):
        raise ScreenCaptureError("Window frame dimensions do not match its screen bounds.")
    if visible_frame_bounds(handle) != bounds:
        raise ScreenCaptureError("The window moved or resized during graphics capture.")
    return Image.frombytes("RGBA", (width, height), pixels, "raw", "BGRA"), bounds
