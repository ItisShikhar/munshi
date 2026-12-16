"""Read Windows window visibility without confusing cloaking with visibility."""

import ctypes
from ctypes import wintypes


def cloaked_status(handle: int) -> bool | None:
    """Return None if Windows cannot report the composition state."""
    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    query = dwm.DwmGetWindowAttribute
    query.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    query.restype = ctypes.c_long
    value = wintypes.DWORD()
    if query(wintypes.HWND(handle), 14, ctypes.byref(value), ctypes.sizeof(value)) != 0:
        return None
    return bool(value.value)


def window_state(*, visible: bool, minimized: bool, cloaked: bool | None, foreground: bool) -> str:
    """Classify a window using platform-neutral state labels."""
    if minimized:
        return "minimized"
    if cloaked is True:
        return "cloaked"
    if not visible:
        return "hidden"
    if cloaked is None:
        return "unknown"
    return "foreground" if foreground else "background"


def usable_app_candidate(*, visible: bool, minimized: bool, cloaked: bool | None) -> bool:
    """A minimized window can be restored; a cloaked frame cannot be captured."""
    return minimized or (visible and cloaked is False)
