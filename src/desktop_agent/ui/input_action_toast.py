"""Display Munshi's keyboard and mouse input without taking focus."""

import ctypes
import logging
import os
import re
from collections.abc import Callable
from ctypes import wintypes
from time import perf_counter
from uuid import uuid4

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
    QScreen,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from desktop_agent.application.usage_context import request_id_context
from desktop_agent.domain.settings import ToastMonitorMode
from desktop_agent.ui.design_tokens import CORNERS, SPACING, TOAST, TYPE
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.keycap import keycap_style
from desktop_agent.ui.theme import WHITE, feature_color

_LOGGER = logging.getLogger(__name__)


def format_activation_hint(hint: str) -> list[str | dict[str, str]]:
    """Keep the activation key separate from explanatory text."""
    match = re.search(r"\bleft\s+ctrl\b|\bctrl\b", hint, flags=re.IGNORECASE)
    if match is None:
        return [hint]
    return [
        hint[: match.start()].strip(),
        {"kind": "keycap", "text": match.group()},
        hint[match.end() :].strip(),
    ]


class _ToastWindow(QWidget):
    """Show a short-lived row of keycaps or a mouse action near the screen bottom."""

    def __init__(self, record_event: Callable) -> None:
        super().__init__()
        self._record = record_event
        self._current_event = None
        self._screen_name = ""
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(TOAST.horizontal_padding, TOAST.vertical_padding, TOAST.horizontal_padding, TOAST.vertical_padding)
        self._row.setSpacing(SPACING.related)
        self.setStyleSheet(
            keycap_style("QLabel#toastKeycap", dark=True, force_light=True)
            + f"QLabel#toastPlain {{ background: transparent; color: {WHITE}; border: none; "
            f"padding: {TOAST.text_vertical_padding}px 0px; font-size: {TYPE.body}px; }}"
            "QLabel#toastPointer { background: transparent; border: none; padding: 0px; }"
        )
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._hide_action)
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(250)
        self._topmost_timer.timeout.connect(self._maintain_topmost)

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            background = QColor(feature_color("toast_background", True))
            background.setAlpha(TOAST.background_opacity)
            painter.setBrush(background)
            painter.drawPath(_continuous_rect(QRectF(self.rect()), CORNERS.toast))

    def _promote_to_topmost(self) -> bool:
        if os.name != "nt":
            return True
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            set_position = user32.SetWindowPos
            set_position.argtypes = (
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            )
            set_position.restype = wintypes.BOOL
            hwnd = wintypes.HWND(int(self.winId()))
            hwnd_topmost = wintypes.HWND(-1)
            swp_nosize = 0x0001
            swp_nomove = 0x0002
            swp_noactivate = 0x0010
            swp_showwindow = 0x0040
            flags = swp_nosize | swp_nomove | swp_noactivate | swp_showwindow
            result = bool(set_position(hwnd, hwnd_topmost, 0, 0, 0, 0, flags))
            if not result:
                _LOGGER.warning(
                    "SetWindowPos could not show the input toast as topmost (winerror=%s)",
                    ctypes.get_last_error(),
                )
            return result
        except (OSError, AttributeError, TypeError, ValueError):
            _LOGGER.warning("Could not place input toast above windows", exc_info=True)
            return False

    def _maintain_topmost(self) -> None:
        if not self.isVisible():
            self._topmost_timer.stop()
        elif not self._promote_to_topmost():
            self._record(
                self._current_event, "input_toast_topmost_failed", screen=self._screen_name
            )
            self._topmost_timer.stop()

    def _hide_action(self) -> None:
        self._timer.stop()
        self._topmost_timer.stop()
        self.hide()
        self._record(self._current_event, "input_toast_hidden", screen=self._screen_name)
        self._current_event = None

    def closeEvent(self, event) -> None:
        self._hide_action()
        super().closeEvent(event)

    def show_feedback(
        self,
        parts: list[str | dict[str, str]],
        screen: QScreen,
        duration_ms: int,
        event,
    ) -> None:
        if self._current_event is not None:
            self._record(self._current_event, "input_toast_replaced", screen=self._screen_name)
        self._current_event = event
        self._screen_name = screen.name()
        while self._row.count():
            label = self._row.takeAt(0).widget()
            label.hide()
            label.deleteLater()
        for part in parts:
            if not part:
                continue
            label = QLabel()
            if part == "__mouse_pointer__":
                label.setObjectName("toastPointer")
                icon = QPixmap(16, 19)
                icon.fill(Qt.GlobalColor.transparent)
                painter = QPainter(icon)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QColor(feature_color("toast_background", True)))
                painter.setBrush(QColor("white"))
                painter.scale(0.78, 0.78)
                path = QPainterPath(QPointF(3, 1))
                for point in ((3, 19), (7, 15), (10, 22), (13, 21), (10, 14), (16, 14)):
                    path.lineTo(*point)
                path.closeSubpath()
                painter.drawPath(path)
                painter.end()
                label.setPixmap(icon)
            elif isinstance(part, dict):
                label.setObjectName("toastKeycap" if part.get("kind") == "keycap" else "toastPlain")
                label.setText(str(part.get("text", "")))
            else:
                label.setObjectName("toastKeycap" if event is not None else "toastPlain")
                label.setText(str(part))
            self._row.addWidget(label)
            # A label added to a visible window normally shows on the next
            # event loop turn. Include it in this layout pass before moving.
            label.show()
        self.winId()
        native_window = self.windowHandle()
        if native_window.screen() != screen:
            native_window.setScreen(screen)
        self.adjustSize()
        bounds = screen.availableGeometry()
        self.move(bounds.center().x() - self.width() // 2, bounds.bottom() - self.height() - 32)
        self.show()
        self.raise_()
        topmost = self._promote_to_topmost()
        self._record(
            event,
            "input_toast_shown",
            visible=self.isVisible(),
            topmost_set=topmost,
            screen=self._screen_name,
            geometry=[self.x(), self.y(), self.width(), self.height()],
            queue_delay_ms=round((perf_counter() - event["queued_at"]) * 1000) if event else None,
        )
        if topmost:
            self._topmost_timer.start()
        # Keep feedback visible long enough to notice while attention stays on
        # the controlled window. Short popups are easy to miss during actions.
        self._timer.start(duration_ms)


class InputActionToast(QObject):
    """Route feedback to one native toast window per selected monitor."""

    def __init__(self, diagnostics=None, *, display_mode: ToastMonitorMode = "all") -> None:
        super().__init__()
        self._diagnostics = diagnostics
        self._display_mode = display_mode
        self._windows: dict[QScreen, _ToastWindow] = {}
        QGuiApplication.instance().screenRemoved.connect(self._remove_screen)

    def _record(self, event, name: str, **details) -> None:
        if not event or not event.get("request_id") or self._diagnostics is None:
            return
        try:
            self._diagnostics.record_event(
                event["request_id"],
                name,
                toast_id=event["toast_id"],
                action_type=event["action_type"],
                **details,
            )
        except Exception:
            _LOGGER.warning("Could not record input toast diagnostics", exc_info=True)

    @staticmethod
    def _target_screen() -> QScreen | None:
        if os.name == "nt":
            try:
                from win32api import GetMonitorInfo, MonitorFromWindow
                from win32api import error as Win32Error
                from win32con import MONITOR_DEFAULTTONULL
                from win32gui import GetForegroundWindow
            except ImportError:
                _LOGGER.debug("Windows monitor APIs are unavailable")
            else:
                try:
                    handle = GetForegroundWindow()
                    monitor = MonitorFromWindow(handle, MONITOR_DEFAULTTONULL) if handle else None
                    if monitor:
                        info = GetMonitorInfo(monitor)
                        # Qt preserves the native monitor origin at mixed display scaling.
                        origin = QPoint(*info["Monitor"][:2])
                        for screen in QGuiApplication.screens():
                            if (
                                screen.name().casefold() == info["Device"].casefold()
                                or screen.geometry().topLeft() == origin
                            ):
                                return screen
                except Win32Error:
                    _LOGGER.warning("Could not find the foreground window screen", exc_info=True)
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()

    @Slot(str)
    def set_display_mode(self, mode: ToastMonitorMode) -> None:
        if mode != self._display_mode:
            self._display_mode = mode
            self.close()

    def _remove_screen(self, screen: QScreen) -> None:
        if window := self._windows.pop(screen, None):
            window.close()

    def close(self) -> None:
        for screen in list(self._windows):
            self._remove_screen(screen)

    @Slot(object)
    def show_action(self, event: dict) -> None:
        self._show(event["parts"], 4000, event=event)

    def show_hint(self, parts: list[str | dict[str, str]]) -> None:
        self._show(parts, 5000)

    def _show(self, parts: list[str | dict[str, str]], duration_ms: int, *, event=None) -> None:
        if self._display_mode == "off":
            self._record(event, "input_toast_suppressed", reason="disabled")
            return
        if self._display_mode == "all":
            screens = QGuiApplication.screens()
        else:
            screen = self._target_screen()
            screens = [screen] if screen is not None else []
            # An action on a new foreground screen replaces the previous toast.
            for previous_screen in self._windows.keys() - set(screens):
                self._remove_screen(previous_screen)
        if not screens:
            self._record(event, "input_toast_show_failed", reason="no_screen")
        for screen in screens:
            screen_name = None
            try:
                screen_name = screen.name()
                if screen not in self._windows:
                    self._windows[screen] = _ToastWindow(self._record)
                self._windows[screen].show_feedback(parts, screen, duration_ms, event)
            except Exception as exc:
                self._record(
                    event,
                    "input_toast_show_failed",
                    screen=screen_name,
                    reason=type(exc).__name__,
                )
                _LOGGER.exception("Could not display input toast on %s", screen_name)


class InputActionNotifier(QObject):
    """Queue action feedback from input workers onto the Qt thread."""

    action = Signal(object)

    def __init__(self, toast: InputActionToast) -> None:
        super().__init__()
        self._toast = toast
        self.action.connect(toast.show_action, Qt.ConnectionType.QueuedConnection)

    def _queue(self, parts: list[str], action_type: str) -> None:
        event = {
            "parts": parts,
            "action_type": action_type,
            "request_id": request_id_context.get(),
            "toast_id": uuid4().hex[:12],
            "queued_at": perf_counter(),
        }
        self._toast._record(event, "input_toast_queued", item_count=len(parts))
        self.action.emit(event)

    def keyboard(self, keys: list[str]) -> None:
        names = {
            "CTRL": "Ctrl",
            "ALT": "Alt",
            "SHIFT": "Shift",
            "WIN": "Win",
            "ENTER": "Enter",
            "SPACE": "Space",
            " ": "Space",
        }
        self._queue([names.get(key, key) for key in keys], "keyboard")

    def mouse(self, button: str, click_count: int) -> None:
        label = {"right": "Right click", "middle": "Middle click"}.get(
            button,
            "Double click" if click_count == 2 else "Click",
        )
        self._queue(["__mouse_pointer__", label], "mouse")
