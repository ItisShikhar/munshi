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


def prefer_rounded_corners(window_id: int) -> bool:
    """Request compositor-rounded corners and report whether Windows accepted it."""
    try:
        value = ctypes.c_int(_DWMWCP_ROUND)
        return ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(window_id), _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(value), ctypes.sizeof(value),
        ) == 0
    except (AttributeError, OSError, TypeError, ValueError):
        return False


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



def exclude_from_desktop_capture(window_id: int) -> bool:
    """Keep our overlay out of the desktop pixels used to paint its backdrop."""
    if not hasattr(ctypes.windll.user32, "SetWindowDisplayAffinity"):
        return False
    return bool(ctypes.windll.user32.SetWindowDisplayAffinity(wintypes.HWND(window_id), 0x11))


def allow_desktop_capture(window_id: int) -> bool:
    """Remove the capture exclusion after a one-time backdrop sample."""
    if not hasattr(ctypes.windll.user32, "SetWindowDisplayAffinity"):
        return False
    return bool(ctypes.windll.user32.SetWindowDisplayAffinity(wintypes.HWND(window_id), 0))


def sample_layered_window_backdrop(window_id: int, radius: int, *, saturation: float = 1.0):
    """Return only the pixels behind a per-pixel-alpha window, blurred locally."""
    import win32api
    import win32con
    import win32gui
    import win32ui
    from PIL import Image, ImageEnhance, ImageFilter

    left, top, right, bottom = win32gui.GetWindowRect(window_id)
    monitor = win32api.MonitorFromWindow(window_id, win32con.MONITOR_DEFAULTTONEAREST)
    ml, mt, mr, mb = win32api.GetMonitorInfo(monitor)["Monitor"]
    padding = radius * 3
    x, y = max(ml, left - padding), max(mt, top - padding)
    width = min(mr, right + padding) - x
    height = min(mb, bottom + padding) - y
    if width <= 0 or height <= 0:
        return None

    desktop_handle = win32gui.GetDC(0)
    memory_dc = bitmap = previous_bitmap = None
    try:
        desktop_dc = win32ui.CreateDCFromHandle(desktop_handle)
        memory_dc = desktop_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(desktop_dc, width, height)
        previous_bitmap = memory_dc.SelectObject(bitmap)
        # SRCCOPY avoids explicitly including other layered windows.
        memory_dc.BitBlt((0, 0), (width, height), desktop_dc, (x, y), win32con.SRCCOPY)
        info = bitmap.GetInfo()
        if info["bmBitsPixel"] != 32:
            return None
        image = Image.frombytes(
            "RGB", (width, height), bitmap.GetBitmapBits(True), "raw", "BGRX", info["bmWidthBytes"], 1,
        )
    finally:
        if memory_dc is not None:
            if previous_bitmap is not None:
                memory_dc.SelectObject(previous_bitmap)
            memory_dc.DeleteDC()
        if bitmap is not None and bitmap.GetHandle():
            win32gui.DeleteObject(bitmap.GetHandle())
        win32gui.ReleaseDC(0, desktop_handle)

    image = image.filter(ImageFilter.GaussianBlur(radius))
    if saturation != 1.0:
        image = ImageEnhance.Color(image).enhance(saturation)
    return image.crop((left - x, top - y, right - x, bottom - y))
