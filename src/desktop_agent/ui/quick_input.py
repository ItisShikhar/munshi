"""Small multiline request bar docked to the top of a display."""

import sys
from math import cos, exp, sin
from time import monotonic

from PySide6.QtCore import QEasingCurve, QEvent, QEventLoop, QPoint, QRectF, Qt, QTimer, Signal, QVariantAnimation
from PySide6.QtGui import QBrush, QColor, QCursor, QGuiApplication, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QShortcut, QTransform
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QToolButton, QVBoxLayout, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, SPACING
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.motion import (
    PANE_TRANSITION_MS,
    QUICK_INPUT_FLING_LOOKAHEAD_SECONDS,
    QUICK_INPUT_FLING_SAMPLE_SECONDS,
    QUICK_INPUT_RELEASE_MS,
    QUICK_INPUT_SPRING_DECAY,
    QUICK_INPUT_SPRING_FREQUENCY,
    reduce_motion,
)
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import (
    BLACK, QUICK_INPUT_PANEL_SHADOW_ALPHA, WHITE, feature_color, theme_for,
)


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


class QuickInputPanel(QWidget):
    """Content hosted by the floating bar until it returns an outcome."""

    finished = Signal(bool)

    def __init__(self):
        super().__init__()
        self.dismiss_result = False


class _SendSpinner(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(*([SPACING.quick_input_button] * 2))
        self.setAccessibleName(translate("Sending request to Munshi."))
        self.color = QColor()
        self._angle = 0
        self._timer = QTimer(self, interval=32)
        self._timer.timeout.connect(self._advance)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not reduce_motion():
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _advance(self) -> None:
        self._angle = (self._angle + 14) % 360
        self.update()

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(self.color, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            inset = (self.width() - SPACING.quick_input_spinner) / 2
            painter.drawArc(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), -self._angle * 16, 250 * 16)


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
        self._host_backdrop = None
        self._backdrop_retry = QTimer(self)
        self._backdrop_retry.setSingleShot(True)
        self._backdrop_retry.setInterval(100)
        self._backdrop_retry.timeout.connect(self._restore_host_backdrop)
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
        self._text_pending = False
        self._spinner = _SendSpinner(self)
        self._spinner.hide()
        self._mic = self._button(self._start_voice)
        self._close = self._button(self.hide)
        self._owner._tooltip_controller.register(self._close, translate("Minimize"))
        self._panel = None
        self._panel_progress = 0.0
        self._panel_animation = QVariantAnimation(self)
        self._panel_animation.setDuration(PANE_TRANSITION_MS)
        self._panel_animation.valueChanged.connect(self._set_panel_progress)
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(0)
        self._composer = QWidget(self)
        self._root_layout.addWidget(self._composer)
        self._panel_viewport = QWidget(self)
        self._panel_viewport.setFixedHeight(0)
        self._panel_viewport.hide()
        self._root_layout.addWidget(self._panel_viewport)
        layout = QHBoxLayout(self._composer)
        layout.setContentsMargins(
            SPACING.quick_input_left_padding,
            SPACING.quick_input_padding,
            SPACING.quick_input_padding,
            SPACING.quick_input_padding,
        )
        layout.setSpacing(SPACING.related)
        layout.addWidget(self.editor, 1, Qt.AlignmentFlag.AlignVCenter)
        for button in (self._send, self._spinner, self._mic, self._close):
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        self._escape = QShortcut(QKeySequence("Escape"), self)
        self._escape.activated.connect(self._dismiss_panel_or_hide)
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
        self._spinner.color = QColor(theme.text)
        self.setProperty("lightAppearance", not self._owner._dark)
        self._owner._tooltip_controller.update_tooltip(self._close, translate("Minimize"))
        self.setFont(self._owner.font())
        self.setStyleSheet(
            "QWidget#munshiQuickInput { background: transparent; }"
            f"QPlainTextEdit {{ color: {theme.text}; background: transparent; border: none; "
            f"selection-background-color: {theme.dropdown_selected}; }}"
            f"QToolButton {{ border: none; border-radius: {SPACING.quick_input_button // 2}px; }}"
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
            if self._panel is None:
                self.editor.setFocus()

    def exec_panel(self, content: QuickInputPanel, *, initial_focus=None) -> bool:
        """Show generic input below the composer and return its submitted outcome."""
        if self._panel is not None:
            content.deleteLater()
            return False
        result = None
        loop = QEventLoop(self)

        def transition_finished() -> None:
            if result is not None:
                loop.quit()
            elif initial_focus is not None:
                initial_focus.setFocus(Qt.FocusReason.OtherFocusReason)

        def finish(accepted: bool) -> None:
            nonlocal result
            if result is not None and self.isVisible():
                return
            if result is None:
                result = accepted
                content.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            if not self.isVisible() or not self._animate_panel(0.0):
                self._panel_animation.stop()
                loop.quit()

        self._panel = content
        content.setParent(self._panel_viewport)
        content.finished.connect(finish)
        content.installEventFilter(self)
        self._panel_animation.finished.connect(transition_finished)
        self._panel_viewport.show()
        content.show()
        self.show_input()
        if result is None and not self._animate_panel(1.0):
            transition_finished()
        if result is None or self._panel_animation.state() == QVariantAnimation.State.Running:
            loop.exec()
        self._panel_animation.finished.disconnect(transition_finished)
        self._panel = None
        self._panel_progress = 0.0
        content.removeEventFilter(self)
        self._panel_viewport.hide()
        content.deleteLater()
        self._update_editor()
        if result:
            self.hide()
        elif self.isVisible():
            self.editor.setFocus()
        return bool(result)

    def _animate_panel(self, destination: float) -> bool:
        self._panel_animation.stop()
        progress = self._panel_progress
        if reduce_motion() or progress == destination:
            self._set_panel_progress(destination)
            return False
        self._panel_animation.setDuration(max(1, round(PANE_TRANSITION_MS * abs(destination - progress))))
        self._panel_animation.setEasingCurve(
            QEasingCurve.Type.OutCubic if destination else QEasingCurve.Type.InCubic,
        )
        self._panel_animation.setStartValue(progress)
        self._panel_animation.setEndValue(destination)
        self._panel_animation.start()
        return True

    def _set_panel_progress(self, progress: float) -> None:
        self._panel_progress = progress
        self._place_panel()

    def _place_panel(self) -> None:
        height = self._panel.height() if self._panel is not None else 0
        revealed = round(height * self._panel_progress)
        self._panel_viewport.setFixedHeight(revealed)
        if self._panel is not None:
            self._panel.move((self.width() - self._panel.width()) // 2, revealed - height)
        self.setFixedHeight(self._composer.height() + revealed)
        self.update()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._panel and event.type() == QEvent.Type.LayoutRequest:
            self._update_editor()
        return super().eventFilter(watched, event)

    def _dismiss_panel_or_hide(self) -> None:
        if self._panel is None:
            self.hide()
        else:
            self._panel.finished.emit(self._panel.dismiss_result)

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
            self._update_editor()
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
        self._restore_host_backdrop()
        if self._host_backdrop is None:
            self._backdrop_retry.start()

    def _restore_host_backdrop(self) -> None:
        if self._host_backdrop is not None or not self.isVisible():
            return
        if sys.platform == "win32" and sys.getwindowsversion().build >= 22621:
            from desktop_agent.platform.windows.host_backdrop import HostBackdrop

            try:
                backdrop = HostBackdrop()
            except OSError:
                return
            if backdrop.present(self, self._backdrop_outline()[0]):
                self._host_backdrop = backdrop
                self.update()
            else:
                backdrop.close()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if self._host_backdrop is not None:
            if not self._host_backdrop.present(self, self._backdrop_outline()[0]):
                self._host_backdrop.close()
                self._host_backdrop = None
                self.update()
        if self._host_backdrop is None and self.isVisible():
            self._backdrop_retry.start()

    def hideEvent(self, event) -> None:
        self._backdrop_retry.stop()
        if self._host_backdrop is not None:
            self._host_backdrop.close()
            self._host_backdrop = None
        if self._panel is not None:
            self._panel.finished.emit(self._panel.dismiss_result)
        self._spring.stop()
        self._last_drag = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        super().hideEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < self._composer.height():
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

    def set_text_pending(self, pending: bool) -> None:
        if pending != self._text_pending:
            self._text_pending = pending
            self._update_editor()

    def _update_editor(self) -> None:
        composer_available = self._panel is None
        show_spinner = composer_available and self._text_pending
        self._spinner.setVisible(show_spinner)
        self._send.setVisible(not show_spinner)
        self._send.setEnabled(composer_available and not self._text_pending and bool(self.editor.toPlainText().strip()))
        self._mic.setEnabled(composer_available and not self._owner._task_active and not self._owner._stopping)
        rows = max(1, int(self.editor.document().size().height()))
        lines = min(SPACING.quick_input_max_lines, rows)
        editor_height = lines * self.editor.fontMetrics().lineSpacing() + 2 * SPACING.micro
        self.editor.setFixedHeight(editor_height)
        content_height = max(SPACING.quick_input_button, editor_height)
        bar_height = content_height + 2 * SPACING.quick_input_padding
        self._composer.setFixedHeight(bar_height)
        panel_height = 0
        if self._panel is not None:
            width = max(1, self.width() - 2 * SPACING.quick_input_panel_inset)
            if self._panel.width() != width:
                self._panel.setFixedWidth(width)
            layout = self._panel.layout()
            panel_height = max(self._panel.sizeHint().height(), layout.totalHeightForWidth(width) if layout else 0)
            if self._panel.height() != panel_height:
                self._panel.setFixedHeight(panel_height)
        self._place_panel()

    def _submit(self) -> None:
        text = self.editor.toPlainText()
        if text.strip() and self._panel is None and not self._text_pending:
            self.editor.clear()
            self.hide()
            self.text_submitted.emit(text)
            if self._text_pending and not self.isVisible():
                self.show_input(activate=False)

    def _start_voice(self) -> None:
        if self._panel is None:
            self.hide()
            self.microphone_requested.emit()

    def _backdrop_outline(self):
        clip = lip = None
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        bar = QRectF(bounds)
        bar.setBottom(self._composer.height() - .5)
        bar_outline = _continuous_rect(bar, CORNERS.squircle)
        outline = bar_outline
        lip_outline = None
        if self._panel is not None and self._panel_viewport.height():
            inset = SPACING.quick_input_panel_inset
            lip = QRectF(bounds).adjusted(inset, 0, -inset, 0)
            lip.setTop(bar.bottom() + self._panel.y() - CORNERS.squircle)
            lip_outline = _continuous_rect(lip, CORNERS.squircle)
            clip = QRectF(self.rect())
            clip.setTop(bar.bottom())
            painter_path = QPainterPath()
            painter_path.addRect(clip)
            outline = outline.united(lip_outline.intersected(painter_path))
        return outline, bar_outline, lip_outline, bar, lip, clip

    def paintEvent(self, event) -> None:
        outline, bar_outline, lip_outline, bar, lip, clip = self._backdrop_outline()
        if self._host_backdrop is not None:
            if not self._host_backdrop.present(self, outline):
                self._host_backdrop.close()
                self._host_backdrop = None
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.save()
            painter.setClipPath(outline)
            fill = QColor(self._theme.composer)
            if self._host_backdrop is not None:
                fill.setAlpha(92)
            painter.fillPath(outline, fill)
            painter.restore()
            border = QPen(QColor(self._theme.composer_border), 1)
            if lip_outline is not None:
                painter.save()
                painter.setClipRect(clip)
                painter.setClipPath(lip_outline, Qt.ClipOperation.IntersectClip)
                glow = QRadialGradient(0.0, 0.0, 1.0)
                glow_color = QColor(feature_color("quick_input_lip_glow", self._owner._dark))
                glow.setColorAt(0, glow_color)
                glow_color.setAlpha(0)
                glow.setColorAt(1, glow_color)
                glow_brush = QBrush(glow)
                glow_brush.setTransform(
                    QTransform().translate(lip.center().x(), bar.bottom()).scale(
                        lip.width() / 2, SPACING.quick_input_panel_glow_height,
                    )
                )
                painter.fillRect(clip, glow_brush)
                shadow = QLinearGradient(0, bar.bottom(), 0, bar.bottom() + SPACING.quick_input_panel_shadow)
                shadow.setColorAt(0, QColor(0, 0, 0, QUICK_INPUT_PANEL_SHADOW_ALPHA))
                shadow.setColorAt(1, QColor(0, 0, 0, 0))
                painter.fillRect(clip, shadow)
                painter.restore()
                painter.save()
                painter.setClipRect(clip)
                painter.strokePath(lip_outline, border)
                painter.restore()
            painter.strokePath(bar_outline, border)
