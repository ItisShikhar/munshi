"""A short, click-through glow for Munshi-generated pointer movement."""

import logging
import os
from collections import deque
from time import monotonic

from PySide6.QtCore import QObject, QPoint, QPointF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from desktop_agent.ui.design_tokens import POINTER_TRAIL
from desktop_agent.ui.display_timing import interval_for_refresh
from desktop_agent.ui.motion import reduce_motion
from desktop_agent.ui.theme import feature_color

logger = logging.getLogger(__name__)


class _TrailSurface(QWidget):
    """Draw fading segments on one display without receiving input or focus."""

    _LIFETIME = POINTER_TRAIL.lifetime_seconds

    def __init__(self, screen) -> None:
        super().__init__()
        self._screen = screen
        self._segments = deque(maxlen=POINTER_TRAIL.max_segments)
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

    def add_segment(self, start, end, now: float) -> None:
        if self.geometry() != self._screen.geometry():
            self.setGeometry(self._screen.geometry())
        origin = self.geometry().topLeft()
        self._segments.append((QPointF(start - origin), QPointF(end - origin), now))
        if not self.isVisible():
            self.show()
            self.raise_()
            self._exclude_from_capture()
        self.update()

    def expire(self, now: float) -> None:
        while self._segments and now - self._segments[0][2] >= self._LIFETIME:
            self._segments.popleft()
        if self._segments:
            self.update()
        elif self.isVisible():
            self.hide()

    def clear(self) -> None:
        self._segments.clear()
        self.hide()

    def _exclude_from_capture(self) -> None:
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            function = ctypes.WinDLL("user32", use_last_error=True).SetWindowDisplayAffinity
            function.argtypes = (wintypes.HWND, wintypes.DWORD)
            function.restype = wintypes.BOOL
            if not function(int(self.winId()), 0x11):
                logger.warning("Could not exclude mouse trail from screen capture")
        except (AttributeError, OSError, TypeError, ValueError):
            logger.warning("Could not exclude mouse trail from screen capture")

    def paintEvent(self, event) -> None:
        del event
        now = monotonic()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for start, end, timestamp in self._segments:
            strength = max(0.0, min(1.0, 1.0 - (now - timestamp) / self._LIFETIME))
            for width, alpha in POINTER_TRAIL.layers:
                color = QColor(feature_color("pointer_trail", True))
                color.setAlpha(round(alpha * strength))
                pen = QPen(color, width)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.drawLine(start, end)


class MouseTrail(QObject):
    """Render only segments explicitly reported by the pointer controller."""

    segment_requested = Signal(object, object)

    def __init__(self, enabled: bool = False, parent=None, *, coordinate_mapper=None) -> None:
        super().__init__(parent)
        self._surfaces = {}
        self._enabled = False
        self._coordinate_mapper = coordinate_mapper or (lambda point: point)
        self._timer = QTimer(self)
        self._timer.setInterval(interval_for_refresh(60.0))
        self._timer.timeout.connect(self._tick)
        self.segment_requested.connect(self._add_segment, Qt.ConnectionType.QueuedConnection)
        app = QGuiApplication.instance()
        if app is not None:
            app.screenRemoved.connect(self._remove_screen)
        self.set_enabled(enabled)

    @Slot(bool)
    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._timer.stop()
            for surface in self._surfaces.values():
                surface.clear()

    def _surface(self, screen):
        if screen not in self._surfaces:
            self._surfaces[screen] = _TrailSurface(screen)
        return self._surfaces[screen]

    @Slot(object, object)
    def _add_segment(self, start, end) -> None:
        if not self._enabled or reduce_motion():
            return
        try:
            start = QPoint(*self._coordinate_mapper(start))
            end = QPoint(*self._coordinate_mapper(end))
        except (TypeError, ValueError, OSError):
            logger.warning("Could not map pointer trail coordinates", exc_info=True)
            return
        if start == end:
            return
        end_screen = QGuiApplication.screenAt(end)
        start_screen = QGuiApplication.screenAt(start)
        now = monotonic()
        for screen in {end_screen, start_screen} - {None}:
            self._surface(screen).add_segment(start, end, now)
        if end_screen is not None:
            self._timer.setInterval(interval_for_refresh(end_screen.refreshRate()))
        if (end_screen is not None or start_screen is not None) and not self._timer.isActive():
            self._timer.start()

    def _tick(self) -> None:
        if reduce_motion():
            for surface in self._surfaces.values():
                surface.clear()
            self._timer.stop()
            return
        now = monotonic()
        for surface in self._surfaces.values():
            surface.expire(now)
        if not any(surface.isVisible() for surface in self._surfaces.values()):
            self._timer.stop()

    def _remove_screen(self, screen) -> None:
        surface = self._surfaces.pop(screen, None)
        if surface is not None:
            surface.close()
            surface.deleteLater()

    def close(self) -> None:
        self.set_enabled(False)
        for surface in self._surfaces.values():
            surface.close()
            surface.deleteLater()
        self._surfaces.clear()
