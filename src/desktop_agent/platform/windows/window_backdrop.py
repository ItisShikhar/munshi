"""Style the Windows backdrop and native caption of a Qt window."""

import ctypes
from ctypes import wintypes

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
_DWMWA_SYSTEMBACKDROP_TYPE = 38
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMSBT_TRANSIENTWINDOW = 3  # Desktop Acrylic on Windows 11.
_DWMWCP_ROUND = 2
_WCA_ACCENT_POLICY = 19
_ACCENT_ENABLE_ACRYLIC = 4


class _Margins(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int),
        ("right", ctypes.c_int),
        ("top", ctypes.c_int),
        ("bottom", ctypes.c_int),
    ]


class _AccentPolicy(ctypes.Structure):
    _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_uint),
                ("color", ctypes.c_uint), ("animation", ctypes.c_int)]


class _AccentData(ctypes.Structure):
    _fields_ = [("attribute", ctypes.c_int), ("data", ctypes.c_void_p),
                ("size", ctypes.c_size_t)]


def prefer_rounded_corners(window_id: int) -> None:
    """Request compositor-rounded corners, with a no-op on older Windows."""
    try:
        value = ctypes.c_int(_DWMWCP_ROUND)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(window_id), _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(value), ctypes.sizeof(value),
        )
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def enable_acrylic_backdrop(window_id: int, *, tint_color: str | None = None, tint_alpha: int = 128) -> bool:
    """Enable a tinted compositor backdrop, falling back to the system backdrop."""
    try:
        if tint_color is not None:
            # Accent colors are ABGR, unlike the RGB colors used by the theme.
            rgb = bytes.fromhex(tint_color.removeprefix("#"))
            if len(rgb) != 3 or not 0 <= tint_alpha <= 255:
                raise ValueError("Invalid acrylic tint")
            color = (tint_alpha << 24) | int.from_bytes(rgb, "little")
            policy = _AccentPolicy(_ACCENT_ENABLE_ACRYLIC, 0, color, 0)
            data = _AccentData(_WCA_ACCENT_POLICY, ctypes.cast(ctypes.pointer(policy), ctypes.c_void_p), ctypes.sizeof(policy))
            setter = ctypes.windll.user32.SetWindowCompositionAttribute
            setter.argtypes = (wintypes.HWND, ctypes.POINTER(_AccentData))
            setter.restype = wintypes.BOOL
            if setter(wintypes.HWND(window_id), ctypes.byref(data)):
                return True
    except (AttributeError, OSError, TypeError, ValueError):
        pass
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
