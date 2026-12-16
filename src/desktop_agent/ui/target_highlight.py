"""Temporary click-through feedback for a pointed desktop target."""

import logging
import math
import os
import time

from PySide6.QtCore import QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from desktop_agent.ui.motion import reduce_motion
from desktop_agent.ui.theme import BLACK, WHITE

logger = logging.getLogger(__name__)


def highlight_geometry(
    rectangle: tuple[int, int, int, int],
) -> tuple[tuple[int, int, int, int], bool]:
    """Use a ring for point-sized or implausibly large target rectangles."""
    left, top, right, bottom = rectangle
    width, height = right - left, bottom - top
    if 8 <= width <= 600 and 8 <= height <= 600:
        return rectangle, False
    x, y = (left + right) // 2, (top + bottom) // 2
    return (x - 20, y - 20, x + 20, y + 20), True


class TargetHighlight(QWidget):
    """Render a brief outline without taking focus or receiving mouse events."""

    requested = Signal(object, str)
    message_requested = Signal(str)
    _DURATION = 3.5
    _PADDING = 12

    def __init__(self, coordinate_mapper=None):
        super().__init__()
        self._coordinate_mapper = coordinate_mapper or (lambda point: point)
        self._started = 0.0
        self._circle = False
        self._outline_rect = QRectF()
        self.setWindowFlags(
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self.requested.connect(self.show_target)

    @Slot(object, str)
    def show_target(self, rectangle, label=""):
        if not isinstance(rectangle, (tuple, list)) or len(rectangle) != 4:
            return
        left, top, right, bottom = rectangle
        if right <= left or bottom <= top:
            return
        bounds, self._circle = highlight_geometry((left, top, right, bottom))
        x1, y1 = self._coordinate_mapper(bounds[:2])
        x2, y2 = self._coordinate_mapper(bounds[2:])
        if x2 <= x1 or y2 <= y1:
            return
        pad = self._PADDING
        self.setGeometry(x1 - pad, y1 - pad, x2 - x1 + 2 * pad, y2 - y1 + 2 * pad)
        self._outline_rect = QRectF(pad, pad, x2 - x1, y2 - y1)
        self.message_requested.emit(" ".join(str(label).split()) if label else "")
        self._started = time.monotonic()
        self.show()
        self.raise_()
        self._exclude_from_capture()
        self._timer.start()
        self.update()

    def _exclude_from_capture(self):
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            func = user32.SetWindowDisplayAffinity
            func.argtypes = (wintypes.HWND, wintypes.DWORD)
            func.restype = wintypes.BOOL
            if not func(int(self.winId()), 0x11):
                logger.warning("Could not exclude target highlight from screen capture")

    def _tick(self):
        if time.monotonic() - self._started >= self._DURATION:
            self.dismiss()
        else:
            self.update()

    def dismiss(self):
        self._timer.stop()
        self.hide()

    def paintEvent(self, event):
        elapsed = time.monotonic() - self._started
        opacity = 1.0 if reduce_motion() else min(1.0, max(0.0, (self._DURATION - elapsed) / 0.5))
        pulse = 1.0 if reduce_motion() else 1.0 + 0.12 * math.sin(min(elapsed / 0.7, 1.0) * math.pi)
        rect = QRectF(self._outline_rect)
        if self._circle:
            offset = (pulse - 1) * rect.width() / 2
            rect.adjust(-offset, -offset, offset, offset)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(opacity)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        shadow = QColor(BLACK)
        shadow.setAlpha(180)
        for color, width in ((shadow, 6), (QColor(WHITE), 2.5)):
            painter.setPen(QPen(color, width))
            if self._circle:
                painter.drawEllipse(rect)
            else:
                painter.drawRoundedRect(rect.adjusted(-3, -3, 3, 3), 7, 7)
