"""Windows window-style support for a custom title bar."""

import ctypes
from ctypes import wintypes


def capture_caption_pointer(window_id: int) -> bool:
    """Keep the button's release on this window after a non-client press."""
    try:
        user32 = ctypes.windll.user32
        user32.SetCapture.argtypes = (wintypes.HWND,)
        user32.SetCapture.restype = wintypes.HWND
        user32.GetCapture.argtypes = ()
        user32.GetCapture.restype = wintypes.HWND
        user32.SetCapture(wintypes.HWND(window_id))
        return user32.GetCapture() == window_id
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def release_caption_pointer() -> None:
    try:
        ctypes.windll.user32.ReleaseCapture()
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def track_nonclient_mouse_leave(window_id: int) -> None:
    """Request a leave event for custom caption-button hover feedback."""

    class TrackMouseEvent(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("hwndTrack", wintypes.HWND),
            ("dwHoverTime", wintypes.DWORD),
        )

    try:
        event = TrackMouseEvent(
            ctypes.sizeof(TrackMouseEvent), 0x00000002 | 0x00000010, wintypes.HWND(window_id), 0
        )
        ctypes.windll.user32.TrackMouseEvent(ctypes.byref(event))
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def enable_snap_frame(window_id: int) -> bool:
    """Give the frameless window the system styles required for Snap."""
    try:
        user32 = ctypes.windll.user32
        get_style = user32.GetWindowLongW
        get_style.argtypes = (wintypes.HWND, ctypes.c_int)
        get_style.restype = ctypes.c_long
        set_style = user32.SetWindowLongW
        set_style.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
        set_style.restype = ctypes.c_long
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
        hwnd = wintypes.HWND(window_id)
        style = get_style(hwnd, -16)
        # WS_POPUP disables normal Windows Snap. Keep Qt's custom client area,
        # while restoring the resizable frame, system menu and caption actions.
        new_style = (style & ~0x80000000) | 0x00040000 | 0x00080000 | 0x00020000 | 0x00010000
        ctypes.set_last_error(0)
        previous = set_style(hwnd, -16, ctypes.c_long(new_style).value)
        if not previous and ctypes.get_last_error():
            return False
        flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020
        if not set_pos(hwnd, None, 0, 0, 0, 0, flags):
            set_style(hwnd, -16, style)
            set_pos(hwnd, None, 0, 0, 0, 0, flags)
            return False
        return True
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def maximized_work_area(window_id: int):
    """Return the current monitor's work area for a maximized custom frame."""

    class MonitorInfo(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        )

    try:
        user32 = ctypes.windll.user32
        hwnd = wintypes.HWND(window_id)
        user32.IsZoomed.argtypes = (wintypes.HWND,)
        user32.IsZoomed.restype = wintypes.BOOL
        if not user32.IsZoomed(hwnd):
            return None
        user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        monitor = user32.MonitorFromWindow(hwnd, 2)
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    return None
