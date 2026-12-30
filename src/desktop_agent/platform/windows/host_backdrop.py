"""Host a clipped Windows Composition visual behind the floating bar."""

import ctypes
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from desktop_agent.platform.windows.window_backdrop import desktop_transparency_enabled


class HostBackdrop:
    def __init__(self, *, topmost=True):
        if not desktop_transparency_enabled():
            raise OSError("Windows transparency is unavailable")
        library = ctypes.WinDLL(str(Path(__file__).with_suffix(".dll")))
        self._attach = library.attach_host_backdrop
        self._attach.argtypes = (
            wintypes.HWND, ctypes.c_float, ctypes.c_float, ctypes.POINTER(ctypes.c_float),
            ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
        )
        self._attach.restype = ctypes.c_long
        self._detach = library.detach_host_backdrop
        self._detach.argtypes = (ctypes.c_void_p,)
        self._detach.restype = None
        self._set_window_pos = ctypes.windll.user32.SetWindowPos
        self._set_window_pos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
        self._set_window_pos.restype = wintypes.BOOL
        user = ctypes.windll.user32
        self._get_window = user.GetWindow
        self._get_window.argtypes = (wintypes.HWND, wintypes.UINT)
        self._get_window.restype = wintypes.HWND
        self._get_window_rect = user.GetWindowRect
        self._get_window_rect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        self._get_window_rect.restype = wintypes.BOOL
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        if topmost:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self._window = QWidget(None, flags)
        self._window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._window.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self._instance = ctypes.c_void_p()
        self._geometry = None
        self._attached_hwnd = None

    def _native_rect(self, hwnd):
        rect = wintypes.RECT()
        if not self._get_window_rect(hwnd, ctypes.byref(rect)):
            return None
        return rect.left, rect.top, rect.right, rect.bottom

    def sync(self, bar, *, restack=False) -> bool:
        """Keep both HWNDs aligned in physical pixels and in the same z-order band."""
        owner = int(bar.winId())
        hwnd = int(self._window.winId())
        target = self._native_rect(owner)
        if target is None:
            return False
        if self._native_rect(hwnd) != target or not self._window.isVisible():
            # Let Qt track the screen and its scale before correcting native bounds.
            self._window.setGeometry(bar.geometry())
        if self._window.isHidden():
            self._window.show()
            restack = True
        hwnd = int(self._window.winId())
        bounds_match = self._native_rect(hwnd) == target
        # GW_HWNDNEXT is the window directly below the bar.
        if restack or not bounds_match or self._get_window(owner, 2) != hwnd:
            x, y, right, bottom = target
            if not self._set_window_pos(hwnd, owner, x, y, right - x, bottom - y, 0x0010):
                return False  # SWP_NOACTIVATE
        return self._native_rect(hwnd) == target and self._get_window(owner, 2) == hwnd

    def present(self, bar, outline, *, restack=False) -> bool:
        if self.sync(bar, restack=restack) and self.apply_clip(outline):
            return True
        self.hide()
        return False

    def apply_clip(self, outline):
        scale = self._window.devicePixelRatioF()
        coordinates = []
        for i in range(outline.elementCount()):
            point = outline.elementAt(i)
            coordinates.extend((point.type.value, point.x * scale, point.y * scale))
        hwnd = int(self._window.winId())
        if hwnd != self._attached_hwnd and self._instance:
            self._detach(self._instance)
            self._instance = ctypes.c_void_p()
            self._geometry = None
        bounds = self._native_rect(hwnd)
        if bounds is None or outline.elementCount() < 2:
            return False
        left, top, right, bottom = bounds
        width, height = right - left, bottom - top
        geometry = (width, height, tuple(coordinates))
        if geometry == self._geometry:
            return True
        path = (ctypes.c_float * len(coordinates))(*coordinates)
        status = self._attach(hwnd, width, height, path,
                              outline.elementCount(), ctypes.byref(self._instance))
        if status != 0:
            return False
        self._geometry = geometry
        self._attached_hwnd = hwnd
        return True

    def hide(self):
        self._window.hide()

    def close(self):
        self.hide()
        if self._instance:
            self._detach(self._instance)
            self._instance = ctypes.c_void_p()
        self._window.deleteLater()
