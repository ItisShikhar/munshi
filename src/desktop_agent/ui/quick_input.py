"""Small multiline request bar docked to the top of a display."""

import sys
from math import cos, exp, sin
from time import monotonic

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QToolButton, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, SPACING
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.motion import (
    QUICK_INPUT_BACKDROP_REFRESH_MS,
    QUICK_INPUT_FLING_LOOKAHEAD_SECONDS,
    QUICK_INPUT_FLING_SAMPLE_SECONDS,
    QUICK_INPUT_RELEASE_MS,
    QUICK_INPUT_SPRING_DECAY,
    QUICK_INPUT_SPRING_FREQUENCY,
    reduce_motion,
)
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import BLACK, QUICK_INPUT_SURFACE_ALPHA, WHITE, theme_for


class _QuickEditor(QPlainTextEdit):
    send_requested = Signal()

    def keyPressEvent(self, event) -> None:
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _QuickButton(QToolButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._normal_icon = self.icon()
        self._hover_icon = self.icon()

    def set_icon_colors(self, name: str, normal: str, hover: str) -> None:
        self._normal_icon = lucide_icon(name, normal)
        self._hover_icon = lucide_icon(name, hover)
        self.setIcon(self._hover_icon if self.underMouse() else self._normal_icon)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.setIcon(self._hover_icon)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.setIcon(self._normal_icon)


class QuickInput(QWidget):
    text_submitted = Signal(str)
    microphone_requested = Signal()

    def __init__(self, owner):
        super().__init__(
            None,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self._owner = owner
        self.setObjectName("munshiQuickInput")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._backdrop = QImage()
        self._backdrop_timer = QTimer(self)
        self._backdrop_timer.setInterval(QUICK_INPUT_BACKDROP_REFRESH_MS)
        self._backdrop_timer.timeout.connect(self._refresh_backdrop)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAccessibleName(translate("Ask with text"))
        self._theme = theme_for(owner._dark)
        self._dock_screen = None
        self._drag_offset = 0
        self._last_drag = None
        self._velocity = 0.0
        self._spring = QVariantAnimation(self)
        self._spring.setDuration(QUICK_INPUT_RELEASE_MS)
        self._spring.setStartValue(0.0)
        self._spring.setEndValue(QUICK_INPUT_RELEASE_MS / 1000)
        self._fling_origin = self._fling_destination = self._fling_velocity = 0
        self._spring.valueChanged.connect(self._animate_release)
        QGuiApplication.instance().screenRemoved.connect(self._screen_removed)

        self.editor = _QuickEditor(self)
        self.editor.setAccessibleName(translate("Ask with text"))
        self.editor.setCursor(Qt.CursorShape.IBeamCursor)
        self.editor.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        self.editor.setTabChangesFocus(True)
        self.editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.document().setDocumentMargin(SPACING.micro)
        self.editor.send_requested.connect(self._submit)
        self._send = self._button(self._submit)
        self._mic = self._button(self._start_voice)
        self._close = self._button(self.hide)
        self._owner._tooltip_controller.register(self._close, translate("Minimize"))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            SPACING.quick_input_left_padding,
            SPACING.quick_input_padding,
            SPACING.quick_input_padding,
            SPACING.quick_input_padding,
        )
        layout.setSpacing(SPACING.related)
        layout.addWidget(self.editor, 1, Qt.AlignmentFlag.AlignVCenter)
        for button in (self._send, self._mic, self._close):
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        self._escape = QShortcut(QKeySequence("Escape"), self)
        self._escape.activated.connect(self.hide)
        self.editor.textChanged.connect(self._update_editor)
        self.editor.document().documentLayout().documentSizeChanged.connect(self._update_editor)

    def _button(self, handler):
        button = _QuickButton(self)
        button.setFixedSize(SPACING.quick_input_button, SPACING.quick_input_button)
        button.clicked.connect(handler)
        return button

    def show_input(self, _checked: bool = False, *, activate: bool = True) -> None:
        self._theme = theme_for(self._owner._dark)
        theme = self._theme
        self.setProperty("lightAppearance", not self._owner._dark)
        self._owner._tooltip_controller.update_tooltip(self._close, translate("Minimize"))
        self.setFont(self._owner.font())
        self.setStyleSheet(
            "QWidget#munshiQuickInput { background: transparent; }"
            f"QPlainTextEdit {{ color: {theme.text}; background: transparent; border: none; "
            f"selection-background-color: {theme.dropdown_selected}; }}"
            f"QToolButton {{ border: none; border-radius: {CORNERS.window}px; }}"
            f"QToolButton:hover, QToolButton:focus {{ background: {theme.hover}; }}"
        )
        self.editor.setPlaceholderText(translate("Double press Ctrl to activate"))
        for button, icon, label in (
            (self._send, "arrow-up", "Send message"),
            (self._mic, "microphone", "Ask with voice"),
            (self._close, "x", "Minimize"),
        ):
            button.set_icon_colors(icon, theme.sidebar_text, WHITE if self._owner._dark else BLACK)
            button.setAccessibleName(translate(label))
        self._mic.setVisible(self._owner._microphone_available)
        self._mic.setEnabled(not self._owner._task_active and not self._owner._stopping)
        screens = QGuiApplication.screens()
        if self._dock_screen not in screens:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            if screen is not None:
                self._dock(screen)
        elif self._dock_screen is not None:
            self._dock(self._dock_screen, self.x())
        self._update_editor()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        self.show()
        self.raise_()
        if activate:
            self.activateWindow()
            self.editor.setFocus()

    @staticmethod
    def _dock_area(screen):
        bounds = screen.availableGeometry()
        gutter = min(SPACING.quick_input_side_gutter, max(0, (bounds.width() - SPACING.quick_input_width) // 2))
        return bounds.adjusted(gutter, SPACING.quick_input_top_gutter, -gutter, 0)

    def _dock(self, screen, x: int | None = None) -> None:
        self._dock_screen = screen
        bounds = self._dock_area(screen)
        width = min(SPACING.quick_input_width, bounds.width())
        if self.width() != width:
            self.setFixedWidth(width)
        if x is None:
            x = bounds.left() + (bounds.width() - width) // 2
        self.move(
            max(bounds.left(), min(x, bounds.right() + 1 - width)),
            bounds.top(),
        )

    def _screen_removed(self, screen) -> None:
        if self._dock_screen == screen:
            self._spring.stop()
            self._dock_screen = None
            available = QGuiApplication.primaryScreen()
            if available is not None and available != screen:
                self._dock(available)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if sys.platform == "win32" and sys.getwindowsversion().build >= 19041:
            from desktop_agent.platform.windows.window_backdrop import exclude_from_desktop_capture

            if exclude_from_desktop_capture(int(self.winId())):
                self._refresh_backdrop()
                self._backdrop_timer.start()

    def hideEvent(self, event) -> None:
        self._spring.stop()
        self._last_drag = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._backdrop_timer.stop()
        self._backdrop = QImage()
        super().hideEvent(event)

    def _refresh_backdrop(self) -> None:
        import pywintypes
        import win32ui

        from desktop_agent.platform.windows.window_backdrop import sample_layered_window_backdrop

        radius = max(1, round(SPACING.quick_input_blur_radius * self.devicePixelRatioF()))
        try:
            sample = sample_layered_window_backdrop(int(self.winId()), radius)
        except (ImportError, OSError, pywintypes.error, win32ui.error):
            sample = None
        if sample is None:
            if not self._backdrop.isNull():
                self._backdrop = QImage()
                self.update()
            return
        self._backdrop = QImage(
            sample.tobytes(), sample.width, sample.height, sample.width * 3, QImage.Format.Format_RGB888,
        ).copy()
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._begin_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._last_drag is not None:
            self._drag_to(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._last_drag is not None:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._end_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _begin_drag(self, point: QPoint) -> None:
        self._spring.stop()
        self._drag_offset = point.x() - self.x()
        self._last_drag = (point.x(), monotonic())
        self._velocity = 0.0

    def _drag_to(self, point: QPoint) -> None:
        screen = QGuiApplication.screenAt(point) or self._dock_screen
        if screen is None:
            return
        now = monotonic()
        if self._last_drag is not None:
            previous_x, previous_time = self._last_drag
            elapsed = now - previous_time
            if point.x() != previous_x:
                velocity = (point.x() - previous_x) / max(0.008, elapsed)
                if elapsed >= QUICK_INPUT_FLING_SAMPLE_SECONDS:
                    self._velocity = 0.0
                else:
                    self._velocity = self._velocity * 0.25 + velocity * 0.75
                self._last_drag = (point.x(), now)
        self._dock(screen, point.x() - self._drag_offset)

    def _end_drag(self, point: QPoint) -> None:
        self._drag_to(point)
        recent = (
            self._last_drag is not None
            and monotonic() - self._last_drag[1] < QUICK_INPUT_FLING_SAMPLE_SECONDS
        )
        self._last_drag = None
        screen = self._dock_screen
        if screen is None or not recent or reduce_motion():
            return
        bounds = self._dock_area(screen)
        maximum = bounds.right() + 1 - self.width()
        limit = SPACING.quick_input_max_fling
        travel = max(-limit, min(limit, round(self._velocity * QUICK_INPUT_FLING_LOOKAHEAD_SECONDS)))
        if abs(travel) < SPACING.icon_gap:
            return
        self._fling_origin = self.x()
        self._fling_destination = max(bounds.left(), min(self.x() + travel, maximum))
        self._fling_velocity = travel / QUICK_INPUT_FLING_LOOKAHEAD_SECONDS
        self._spring.start()

    def _animate_release(self, elapsed: float) -> None:
        screen = self._dock_screen
        if screen is None:
            return
        destination = self._fling_destination
        if elapsed >= QUICK_INPUT_RELEASE_MS / 1000:
            self._dock(screen, destination)
            return
        offset = self._fling_origin - destination
        decay = QUICK_INPUT_SPRING_DECAY
        frequency = QUICK_INPUT_SPRING_FREQUENCY
        momentum = (self._fling_velocity + decay * offset) / frequency
        x = destination + exp(-decay * elapsed) * (
            offset * cos(frequency * elapsed) + momentum * sin(frequency * elapsed)
        )
        bounds = self._dock_area(screen)
        maximum = bounds.right() + 1 - self.width()
        # Reflect overshoot back inside the gutter with some energy lost on impact.
        if x > maximum:
            x = maximum - min(SPACING.quick_input_edge_rebound, (x - maximum) * 0.32)
        elif x < bounds.left():
            x = bounds.left() + min(SPACING.quick_input_edge_rebound, (bounds.left() - x) * 0.32)
        self._dock(screen, round(x))

    def _update_editor(self) -> None:
        self._send.setEnabled(bool(self.editor.toPlainText().strip()))
        rows = max(1, int(self.editor.document().size().height()))
        lines = min(SPACING.quick_input_max_lines, rows)
        editor_height = lines * self.editor.fontMetrics().lineSpacing() + 2 * SPACING.micro
        self.editor.setFixedHeight(editor_height)
        content_height = max(SPACING.quick_input_button, editor_height)
        self.setFixedHeight(content_height + 2 * SPACING.quick_input_padding)

    def _submit(self) -> None:
        text = self.editor.toPlainText()
        if text.strip():
            self.editor.clear()
            self.hide()
            self.text_submitted.emit(text)

    def _start_voice(self) -> None:
        self.hide()
        self.microphone_requested.emit()

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            outline = _continuous_rect(bounds, CORNERS.squircle)
            if not self._backdrop.isNull():
                painter.save()
                painter.setClipPath(outline)
                painter.drawImage(bounds, self._backdrop)
                painter.restore()
            fill = QColor(self._theme.composer)
            fill.setAlpha(QUICK_INPUT_SURFACE_ALPHA)
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(self._theme.composer_border), 1))
            painter.drawPath(outline)
