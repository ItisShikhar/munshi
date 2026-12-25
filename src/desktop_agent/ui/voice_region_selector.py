"""Optional, temporary screen-region selection during voice recording."""

from PySide6.QtCore import QRect, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.display_timing import interval_for_refresh
from desktop_agent.ui.theme import BRAND_BLUE


class _SelectionPreview(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(BRAND_BLUE), 2))
        fill = QColor(BRAND_BLUE)
        fill.setAlpha(36)
        painter.setBrush(fill)
        painter.drawRect(self.rect().adjusted(1, 1, -1, -1))


class VoiceRegionSelector(QWidget):
    """Intercept a Ctrl-drag without giving the underlying app a click."""

    selected = Signal(object)
    drag_started = Signal()
    completed = Signal()

    def __init__(self, native_pointer):
        super().__init__()
        self._native_pointer = native_pointer
        self._start = None
        self._current = None
        self._native_start = None
        self._native_end = None
        self._drawing = False
        self._screen = None
        self._finish_on_release = False
        self._preview = _SelectionPreview()
        self._drag_timer = QTimer(self)
        self._drag_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._drag_timer.timeout.connect(self._refresh_drag)
        self.setWindowFlags(
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)

    def begin(self, *, finish_on_release: bool = False) -> None:
        screen = QGuiApplication.screenAt(QCursor.pos())
        if screen is None:
            if finish_on_release:
                self.completed.emit()
            return
        self._stop_drag()
        self._preview.hide()
        self._screen = screen
        self.setScreen(screen)
        self._preview.setScreen(screen)
        self._drag_timer.setInterval(interval_for_refresh(screen.refreshRate()))
        self._finish_on_release = finish_on_release
        self._start = self._current = self._native_start = self._native_end = None
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.show()
        self.raise_()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton and self._finish_on_release:
            self.cancel()
            self.completed.emit()
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            event.accept()
            return
        self._preview.hide()
        self._start = self._current = event.position().toPoint()
        try:
            self._native_start = self._native_pointer.position()
        except OSError:
            self.cancel()
            if self._finish_on_release:
                self.completed.emit()
            event.accept()
            return
        self._native_end = self._native_start
        self._drawing = True
        self.drag_started.emit()
        self.grabMouse()
        self._drag_timer.start()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        # The drag timer samples the latest cursor position at the monitor's refresh rate.
        event.accept()

    def _refresh_drag(self) -> None:
        current = self.mapFromGlobal(QCursor.pos())
        if current != self._current:
            self._current = current
            self._show_preview(QRect(self._start, current).normalized().intersected(self.rect()))

    def _show_preview(self, logical: QRect) -> None:
        if logical.width() < 3 or logical.height() < 3:
            self._preview.hide()
            return
        logical.moveTopLeft(self.mapToGlobal(logical.topLeft()))
        self._preview.setGeometry(logical)
        if not self._preview.isVisible():
            self._preview.show()
            self._preview.raise_()

    def _stop_drag(self) -> None:
        self._drag_timer.stop()
        if self._drawing:
            self._drawing = False
            self.releaseMouse()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drawing:
            self._current = event.position().toPoint()
            try:
                self._native_end = self._native_pointer.position()
            except OSError:
                self.cancel()
                if self._finish_on_release:
                    self.completed.emit()
                event.accept()
                return
            self._stop_drag()
            if self._finish_on_release:
                self.finish()
            else:
                self._show_preview(QRect(self._start, self._current).normalized().intersected(self.rect()))
        event.accept()

    def finish(self) -> None:
        if not self.isVisible():
            return
        if self._drawing:
            try:
                self._native_end = self._native_pointer.position()
            except OSError:
                self.cancel()
                return
            self._current = self.mapFromGlobal(QCursor.pos())
        self._stop_drag()
        self._preview.hide()
        self.hide()
        if self._native_start is None or self._native_end is None or QGuiApplication.screenAt(QCursor.pos()) != self._screen:
            self.completed.emit()
            return
        x1, y1 = self._native_start
        x2, y2 = self._native_end
        rectangle = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        if rectangle[2] - rectangle[0] >= 6 and rectangle[3] - rectangle[1] >= 6:
            logical = QRect(self._start, self._current).normalized()
            self.selected.emit(rectangle)
            self._show_preview(logical)
        self.completed.emit()

    def cancel_gesture(self) -> None:
        if self._finish_on_release:
            return
        self._stop_drag()
        self.hide()
        self._preview.hide()

    def cancel_draft(self) -> None:
        if self._finish_on_release and self.isVisible():
            self.cancel()
            self.completed.emit()

    def cancel(self) -> None:
        self._stop_drag()
        self.hide()
        self._preview.hide()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
        if self._finish_on_release:
            painter.setPen(QColor("white"))
            painter.setBrush(QColor(30, 30, 30, 230))
            message = translate("Drag to select an area. Press Esc to cancel.")
            metrics = painter.fontMetrics()
            width = min(self.width() - 20, metrics.horizontalAdvance(message) + 28)
            label = QRect((self.width() - width) // 2, 18, width, metrics.height() + 18)
            painter.drawRoundedRect(label, 8, 8)
            painter.drawText(label, Qt.AlignmentFlag.AlignCenter, message)
