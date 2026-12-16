"""Read a monitor's current refresh rate without accessing Qt from a worker."""

import ctypes
from ctypes import wintypes


class _MonitorInfoEx(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    )


def refresh_rate_at(point: tuple[int, int]) -> float:
    """Return the current rate at a physical desktop point, or 60 Hz on failure."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(_MonitorInfoEx))
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        gdi32.CreateDCW.argtypes = (
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
        )
        gdi32.CreateDCW.restype = wintypes.HDC
        gdi32.GetDeviceCaps.argtypes = (wintypes.HDC, ctypes.c_int)
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        gdi32.DeleteDC.argtypes = (wintypes.HDC,)
        gdi32.DeleteDC.restype = wintypes.BOOL
        monitor = user32.MonitorFromPoint(wintypes.POINT(*point), 2)
        info = _MonitorInfoEx()
        info.cbSize = ctypes.sizeof(info)
        if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return 60.0
        dc = gdi32.CreateDCW("DISPLAY", info.szDevice, None, None)
        if not dc:
            return 60.0
        try:
            rate = gdi32.GetDeviceCaps(dc, 116)
        finally:
            gdi32.DeleteDC(dc)
        return float(min(240, rate)) if 30 <= rate <= 500 else 60.0
    except (AttributeError, OSError, TypeError, ValueError):
        return 60.0
