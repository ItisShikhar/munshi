"""Style the Windows backdrop and native caption of a Qt window."""

import ctypes
from ctypes import wintypes

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
_DWMWA_SYSTEMBACKDROP_TYPE = 38
_DWMSBT_TRANSIENTWINDOW = 3  # Desktop Acrylic on Windows 11.


class _Margins(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int),
        ("right", ctypes.c_int),
        ("top", ctypes.c_int),
        ("bottom", ctypes.c_int),
    ]


def enable_acrylic_backdrop(window_id: int) -> bool:
    """Extend the compositor surface through the client area when supported."""
    window = wintypes.HWND(window_id)
    try:
        dwm = ctypes.windll.dwmapi
        extend_frame = dwm.DwmExtendFrameIntoClientArea
        set_attribute = dwm.DwmSetWindowAttribute
        margins = _Margins(-1, -1, -1, -1)  # Use the entire client area.
        if extend_frame(window, ctypes.byref(margins)) != 0:
            return False
        backdrop = ctypes.c_int(_DWMSBT_TRANSIENTWINDOW)
        if (
            set_attribute(
                window,
                _DWMWA_SYSTEMBACKDROP_TYPE,
                ctypes.byref(backdrop),
                ctypes.sizeof(backdrop),
            )
            == 0
        ):
            return True
        extend_frame(window, ctypes.byref(_Margins()))
    except (AttributeError, OSError):
        pass
    return False


def set_title_bar_appearance(window_id: int, *, dark: bool, caption_color: str) -> None:
    """Match the native caption colors to the Settings surface."""
    window = wintypes.HWND(window_id)
    try:
        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
        value = ctypes.c_int(int(dark))
        set_attribute(
            window,
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
        # COLORREF stores red in the least significant byte.
        caption = int.from_bytes(bytes.fromhex(caption_color.removeprefix("#")), "little")
        for attribute, colorref in (
            (_DWMWA_CAPTION_COLOR, caption),
            (_DWMWA_TEXT_COLOR, 0xEDEDED if dark else 0x202020),
        ):
            color = wintypes.DWORD(colorref)
            set_attribute(window, attribute, ctypes.byref(color), ctypes.sizeof(color))
    except (AttributeError, OSError):
        pass
