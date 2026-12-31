"""Small multiline request bar docked to the top of a display."""

import sys
from html import escape
from math import ceil, cos, exp, floor, sin
from time import monotonic

from PySide6.QtCore import QEasingCurve, QEvent, QEventLoop, QPoint, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal, QVariantAnimation
from PySide6.QtGui import QBrush, QColor, QCursor, QGuiApplication, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QShortcut, QTransform
from PySide6.QtWidgets import QBoxLayout, QGraphicsOpacityEffect, QHBoxLayout, QToolButton, QToolTip, QVBoxLayout, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, SPACING
from desktop_agent.ui.dictation_input import DictationInput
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
from desktop_agent.ui.send_button import SendButton
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import (
    BLACK, QUICK_INPUT_PANEL_SHADOW_ALPHA, WHITE, feature_color, theme_for,
)


class _QuickEditor(DictationInput):
    send_requested = Signal()
    focus_changed = Signal()
    viewport_resized = Signal()

    def viewportEvent(self, event) -> bool:
        handled = super().viewportEvent(event)
        if event.type() == QEvent.Type.Resize:
            self.viewport_resized.emit()
        return handled

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.focus_changed.emit()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.focus_changed.emit()

    def draft_height(self, limit: int | None) -> int:
        document = self.document()
        layout = document.documentLayout()
        block = document.begin()
        height = 0.0
        while block.isValid():
            # A block can contain multiple wrapped lines with different glyph heights.
            height += layout.blockBoundingRect(block).height()
            if limit is not None and height > limit:
                break
            block = block.next()
        return ceil(height)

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
    dictation_send_requested = Signal()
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
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(translate("Ask with text"))
        self._theme = theme_for(owner._dark)
        self._dock_screen = None
        self._dock_center_x: float | None = None
        self._width_target = 0
        self._hold_single_line = False
        self._draft_can_scroll = False
        self._width_animation = QVariantAnimation(self)
        self._width_animation.setDuration(PANE_TRANSITION_MS)
        self._width_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_animation.valueChanged.connect(self._apply_width)
        self._width_animation.finished.connect(self._place_panel)
        self._drag_offset = 0
        self._last_drag = None
        self._velocity = 0.0
        self._spring = QVariantAnimation(self)
        self._spring.setDuration(QUICK_INPUT_RELEASE_MS)
        self._spring.setStartValue(0.0)
        self._spring.setEndValue(QUICK_INPUT_RELEASE_MS / 1000)
        self._fling_origin = self._fling_destination = self._fling_velocity = 0
        self._spring.valueChanged.connect(self._animate_release)
        self._spring.finished.connect(self._update_editor)
        QGuiApplication.instance().screenRemoved.connect(self._screen_removed)

        self.editor = _QuickEditor(self, placeholder="Control your computer")
        self.editor.setObjectName("quickInputEditor")
        self.editor.setAccessibleName(translate("Ask with text"))
        self.editor.setCursor(Qt.CursorShape.IBeamCursor)
        self.editor.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        self.editor.setTabChangesFocus(True)
        self.editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.document().setDocumentMargin(0)
        self.editor.setViewportMargins(*([SPACING.micro] * 4))
        self._reveal_editor_end = QTimer(self, interval=0, singleShot=True)
        self._reveal_editor_end.timeout.connect(self._ensure_editor_end_visible)
        self.editor.textChanged.connect(self._reveal_editor_end.start)
        self.editor.send_requested.connect(self._submit)
        self.editor.verticalScrollBar().valueChanged.connect(self._keep_draft_at_top)
        self._editor_fade = QGraphicsOpacityEffect(self.editor.viewport())
        self._editor_fade.setOpacity(1.0)
        self._editor_fade.setEnabled(False)
        self.editor.viewport().setGraphicsEffect(self._editor_fade)
        self._fade_edges = (False, False, 0)
        self.editor.verticalScrollBar().valueChanged.connect(self._update_editor_fade)
        self.editor.verticalScrollBar().rangeChanged.connect(self._update_editor_fade)
        self._send = SendButton(transparent_idle=True)
        self._send.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send.setFixedSize(*([SPACING.quick_input_button] * 2))
        self._send.setIconSize(QSize(16, 16))
        self._send.clicked.connect(self._submit)
        self._text_pending = False
        self._dictating = False
        self._recording = False
        self._transcribing = False
        self._spinner = _SendSpinner(self)
        self._spinner.hide()
        self._mic = self._button(self._start_voice)
        self._close = self._button(self.hide)
        for button, label in (
            (self._send, "Send message"),
            (self._mic, "Ask with voice"),
            (self._close, "Minimize"),
        ):
            self._owner._tooltip_controller.register(button, translate(label))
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
        layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self._composer)
        layout.setContentsMargins(
            SPACING.quick_input_left_padding,
            SPACING.quick_input_padding,
            SPACING.quick_input_padding,
            SPACING.quick_input_padding,
        )
        layout.setSpacing(SPACING.related)
        layout.addWidget(self.editor, 1)
        self._controls = QWidget(self._composer)
        self._controls.setFixedHeight(SPACING.quick_input_button)
        controls = QHBoxLayout(self._controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(SPACING.related)
        for button in (self._send, self._mic, self._close):
            # Keep keyboard navigation without moving editor focus during a click.
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        for button in (self._send, self._spinner, self._mic, self._close):
            controls.addWidget(button)
        layout.addWidget(self._controls, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        self._escape = QShortcut(QKeySequence("Escape"), self)
        self._escape.activated.connect(self._dismiss_panel_or_hide)
        self.editor.textChanged.connect(self._update_editor)
        self._settle_wrap_layout = QTimer(self, interval=0, singleShot=True)
        self.editor.document().documentLayout().documentSizeChanged.connect(
            lambda _size: self._settle_wrap_layout.start()
        )
        self._settle_wrap_layout.timeout.connect(self._update_editor)
        # A viewport resize can rewrap text while the widget layout is still settling.
        self.editor.viewport_resized.connect(self._settle_wrap_layout.start)
        self.editor.textChanged.connect(self._settle_wrap_layout.start)
        self.editor.focus_changed.connect(self._settle_wrap_layout.start)

    def _button(self, handler):
        button = _QuickButton(self)
        button.setFixedSize(SPACING.quick_input_button, SPACING.quick_input_button)
        button.clicked.connect(handler)
        return button

    def show_input(self, _checked: bool = False, *, activate: bool = True) -> None:
        self._theme = theme_for(self._owner._dark)
        theme = self._theme
        self._spinner.color = QColor(theme.text)
        selection = feature_color("quick_input_selection", self._owner._dark)
        scrollbar_thumb = feature_color("metadata", self._owner._dark)
        self.setProperty("lightAppearance", not self._owner._dark)
        self.setFont(self._owner.font())
        self.setStyleSheet(
            "QWidget#munshiQuickInput { background: transparent; }"
            f"QPlainTextEdit {{ color: {theme.text}; background: transparent; border: none; "
            f"selection-background-color: {selection}; selection-color: {theme.text}; }}"
            "QPlainTextEdit#quickInputEditor QScrollBar:vertical { width: 6px; background: transparent; border: none; }"
            f"QPlainTextEdit#quickInputEditor QScrollBar::handle:vertical {{ background: {scrollbar_thumb};"
            f" border-radius: 3px; min-height: 24px; }}"
            f"QPlainTextEdit#quickInputEditor QScrollBar::handle:vertical:hover {{ background: {theme.text}; }}"
            "QPlainTextEdit#quickInputEditor QScrollBar::add-line:vertical,"
            "QPlainTextEdit#quickInputEditor QScrollBar::sub-line:vertical { height: 0px; }"
            "QPlainTextEdit#quickInputEditor QScrollBar::add-page:vertical,"
            "QPlainTextEdit#quickInputEditor QScrollBar::sub-page:vertical { background: transparent; }"
            f"QToolButton {{ border: none; border-radius: {SPACING.quick_input_button // 2}px; }}"
            f"QToolButton:hover, QToolButton:focus {{ background: {theme.hover}; }}"
        )
        self._close.set_icon_colors("x", theme.text, WHITE if self._owner._dark else BLACK)
        for button, label in ((self._send, "Send message"), (self._close, "Minimize")):
            localized_label = translate(label)
            button.setAccessibleName(localized_label)
            self._owner._tooltip_controller.update_tooltip(button, localized_label)
        self._mic.setVisible(self._owner._microphone_available)
        self.refresh_activation_gesture()
        screens = QGuiApplication.screens()
        if self._dock_screen not in screens:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            if screen is not None:
                self._dock(screen)
        elif self._dock_screen is not None:
            self._redock()
        self._update_editor()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        if not activate and not self.isVisible() and self._panel is None:
            # A click can activate the window before the button receives its release.
            # Restore focus to the bar itself so activation does not resize the editor.
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.show()
        self.raise_()
        if activate:
            self.activateWindow()
            if self._panel is None:
                self.editor.setFocus()

    def exec_panel(self, content: QuickInputPanel, *, initial_focus=None, hide_on_accept: bool = True) -> bool:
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
        if result and hide_on_accept:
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
        hold_single_line = self._hold_single_line and self._width_animation.state() == QVariantAnimation.State.Running
        buttons_below = not hold_single_line and self._needs_button_row(self.width())
        layout = self._composer.layout()
        direction = QBoxLayout.Direction.TopToBottom if buttons_below else QBoxLayout.Direction.LeftToRight
        if layout.direction() != direction:
            layout.setDirection(direction)
            layout.setContentsMargins(
                SPACING.quick_input_left_padding,
                SPACING.quick_input_padding,
                SPACING.quick_input_left_padding if buttons_below else SPACING.quick_input_padding,
                SPACING.quick_input_padding,
            )
            layout.setSpacing(SPACING.micro if buttons_below else SPACING.related)
            layout.activate()
        padding = 2 * SPACING.quick_input_padding
        footer_height = self._controls.height() + layout.spacing() if buttons_below else 0
        line_height = self.editor.fontMetrics().height()
        text_padding = SPACING.micro
        available_height = None
        if self._dock_screen is not None:
            available_height = max(1, self._dock_area(self._dock_screen).height() - revealed - padding - footer_height)
        text_limit = None if available_height is None else available_height - 2 * text_padding
        text_height = line_height if hold_single_line else self.editor.draft_height(text_limit)
        draft_height = max(line_height, text_height) + 2 * text_padding
        editor_height = draft_height if available_height is None else min(draft_height, available_height)
        was_scrollable = self._draft_can_scroll
        self._draft_can_scroll = draft_height > editor_height
        text_height = editor_height - 2 * text_padding
        bottom_padding = text_padding
        if self._draft_can_scroll and text_height >= line_height:
            # A scrolled Qt document can start its first visible line at y=1.
            bottom_padding += text_height % line_height - 1
        if self.editor.viewportMargins().bottom() != bottom_padding:
            self.editor.setViewportMargins(text_padding, text_padding, text_padding, bottom_padding)
        self.editor.setFixedHeight(editor_height)
        content_height = editor_height + footer_height if buttons_below else max(SPACING.quick_input_button, editor_height)
        self._composer.setFixedHeight(content_height + padding)
        self.setFixedHeight(self._composer.height() + revealed)
        if self._draft_can_scroll != was_scrollable:
            policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOn if self._draft_can_scroll else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            self.editor.setVerticalScrollBarPolicy(policy)
        # Qt tries to reveal the caret before the viewport has finished growing.
        if self._draft_can_scroll and not was_scrollable:
            self._reveal_editor_end.start()
        else:
            self._keep_draft_at_top()
        self._update_editor_fade()
        self.update()

    def _update_editor_fade(self, *_args) -> None:
        scroll = self.editor.verticalScrollBar()
        height = self.editor.viewport().height()
        fade_top = self._draft_can_scroll and scroll.value() > scroll.minimum()
        fade_bottom = self._draft_can_scroll and scroll.value() < scroll.maximum()
        if fade_bottom and scroll.maximum() - scroll.value() == 1 and self.editor.textCursor().atEnd():
            fade_bottom = self.editor.cursorRect().bottom() >= height
        edges = fade_top, fade_bottom, height
        if edges == self._fade_edges:
            return
        self._fade_edges = edges
        self._editor_fade.setEnabled(height > 0 and (fade_top or fade_bottom))
        if not self._editor_fade.isEnabled():
            return

        depth = min(SPACING.quick_input_scroll_fade, height / 2)
        transparent = QColor(Qt.GlobalColor.transparent)
        opaque = QColor(Qt.GlobalColor.black)
        mask = QLinearGradient(0, 0, 0, height)
        mask.setColorAt(0, transparent if fade_top else opaque)
        mask.setColorAt(depth / height, opaque)
        mask.setColorAt(1 - depth / height, opaque)
        mask.setColorAt(1, transparent if fade_bottom else opaque)
        self._editor_fade.setOpacityMask(QBrush(mask))

    def _ensure_editor_end_visible(self) -> None:
        if self._draft_can_scroll and self.editor.textCursor().atEnd():
            self.editor.ensureCursorVisible()
            if self.editor.cursorRect().bottom() >= self.editor.viewport().height():
                scroll = self.editor.verticalScrollBar()
                scroll.setValue(scroll.maximum())

    def _keep_draft_at_top(self) -> None:
        if not self._draft_can_scroll:
            scrollbar = self.editor.verticalScrollBar()
            if scrollbar.value() != scrollbar.minimum():
                scrollbar.setValue(scrollbar.minimum())

    def eventFilter(self, watched, event) -> bool:
        if watched is self._panel and event.type() == QEvent.Type.LayoutRequest:
            self._update_editor()
        return super().eventFilter(watched, event)

    def _dismiss_panel_or_hide(self) -> None:
        if self._panel is not None:
            self._panel.finished.emit(self._panel.dismiss_result)
        elif self._recording:
            self.microphone_requested.emit()
        elif not self._dictating:
            self.hide()

    @staticmethod
    def _dock_area(screen):
        bounds = screen.availableGeometry()
        gutter = min(SPACING.quick_input_side_gutter, max(0, (bounds.width() - SPACING.quick_input_width) // 2))
        return bounds.adjusted(gutter, SPACING.quick_input_top_gutter, -gutter, 0)

    def _needs_button_row(self, width: int) -> bool:
        text = self.editor.toPlainText()
        if not text.strip():
            return False
        first_line, newline, _ = text.partition("\n")
        chrome = (
            SPACING.quick_input_left_padding + SPACING.quick_input_padding + SPACING.related
            + self._controls.layout().sizeHint().width() + 2 * SPACING.micro
        )
        return bool(newline) or self.editor.fontMetrics().horizontalAdvance(first_line) >= width - chrome

    def _desired_width(self, available_width: int) -> int:
        width = SPACING.quick_input_width
        if self._needs_button_row(min(width, available_width) - SPACING.quick_input_wrap_headroom):
            width = SPACING.quick_input_expanded_width
        elif not (self.editor.hasFocus() or self._dictating or self._panel is not None or self.editor.toPlainText().strip()):
            width = SPACING.quick_input_idle_width
        return min(width, available_width)

    def _update_width(self, available_width: int, *, animate: bool = True) -> None:
        if self._last_drag is not None or self._spring.state() == QVariantAnimation.State.Running:
            if self.width() > available_width:
                self._apply_width(available_width)
            return
        target = self._desired_width(available_width)
        if self.width() == target or not animate or not self.isVisible() or reduce_motion():
            self._width_target = target
            self._width_animation.stop()
            self._apply_width(target)
        elif target != self._width_target or self._width_animation.state() != QVariantAnimation.State.Running:
            self._width_target = target
            self._hold_single_line = (
                target > self.width()
                and self._composer.layout().direction() == QBoxLayout.Direction.LeftToRight
            )
            self._width_animation.stop()
            with QSignalBlocker(self._width_animation):
                self._width_animation.setStartValue(self.width())
                self._width_animation.setEndValue(target)
                self._width_animation.setCurrentTime(0)
            self._width_animation.start()

    def _apply_width(self, width: int) -> None:
        if self._dock_screen is None or self.width() == width:
            return
        center = self._dock_center_x
        if center is None:
            center = self.x() + self.width() / 2
        self.setFixedWidth(width)
        self._move_within(self._dock_area(self._dock_screen), floor(center - width / 2))

    def _move_within(self, bounds, x: int) -> None:
        self.move(max(bounds.left(), min(x, bounds.right() + 1 - self.width())), bounds.top())

    def _dock(self, screen, x: int | None = None) -> None:
        if self._dock_screen != screen:
            if self._dock_screen is not None:
                self._dock_screen.availableGeometryChanged.disconnect(self._redock)
            self._dock_screen = screen
            screen.availableGeometryChanged.connect(self._redock)
            self._redock()
        bounds = self._dock_area(screen)
        if x is None:
            x = bounds.left() + (bounds.width() - self.width()) // 2
        self._move_within(bounds, x)
        self._dock_center_x = self.x() + self.width() / 2

    def _redock(self) -> None:
        bounds = self._dock_area(self._dock_screen)
        self._update_width(bounds.width(), animate=False)
        center = self._dock_center_x
        self._move_within(bounds, self.x() if center is None else floor(center - self.width() / 2))
        self._place_panel()

    def _screen_removed(self, screen) -> None:
        if self._dock_screen == screen:
            self._spring.stop()
            self._width_animation.stop()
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
        self._width_animation.stop()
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
        self._width_animation.stop()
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
            self._update_editor()
            return
        bounds = self._dock_area(screen)
        maximum = bounds.right() + 1 - self.width()
        limit = SPACING.quick_input_max_fling
        travel = max(-limit, min(limit, round(self._velocity * QUICK_INPUT_FLING_LOOKAHEAD_SECONDS)))
        if abs(travel) < SPACING.icon_gap:
            self._update_editor()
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

    def begin_voice_dictation(self) -> None:
        self.editor.begin_dictation()

    def set_voice_state(self, *, active: bool, recording: bool, transcribing: bool) -> None:
        previous = self._dictating, self._recording, self._transcribing
        self._dictating, self._recording, self._transcribing = active, recording, transcribing
        if previous[0] and not active:
            self.editor.end_dictation(keep=False)
        if previous != (active, recording, transcribing):
            self.refresh_activation_gesture()
        self._update_editor()

    def set_voice_transcript(self, text: str) -> None:
        self.editor.update_dictation(text)

    def finish_voice_transcript(self, text: str) -> None:
        self.set_voice_transcript(text)
        self.editor.end_dictation(keep=True)

    def show_voice_notice(self, message: str) -> None:
        if self.isVisible():
            QToolTip.showText(
                self.mapToGlobal(QPoint(0, self.height())), f"<qt>{escape(translate(message))}</qt>", self,
            )

    def refresh_activation_gesture(self) -> None:
        label = "Ask with voice"
        shortcut = ""
        if self._recording:
            label = "Stop dictation"
            shortcut = translate("Esc")
        elif self._transcribing:
            label = "Transcribing…"
        elif not self._dictating:
            shortcut = self._owner._activation_gesture_label()
        icon = "stop-fill" if self._recording or self._transcribing else "microphone"
        self._mic.set_icon_colors(icon, self._theme.text, WHITE if self._owner._dark else BLACK)
        localized_label = translate(label)
        self._mic.setAccessibleName(localized_label)
        self._owner._tooltip_controller.update_tooltip(self._mic, localized_label, shortcut)
        self.editor.set_transcribing(self._transcribing)

    def _update_editor(self) -> None:
        composer_available = self._panel is None
        show_spinner = composer_available and self._text_pending
        has_draft = bool(self.editor.toPlainText().strip())
        self._spinner.setVisible(show_spinner)
        self._send.setVisible(has_draft and not show_spinner)
        self._send.setEnabled(has_draft and self._can_submit())
        self._mic.setEnabled(composer_available and (
            self._recording if self._dictating else not self._owner._task_active and not self._owner._stopping
        ))
        if self._dock_screen is not None:
            self._update_width(self._dock_area(self._dock_screen).width())
        if self._panel is not None:
            width = max(1, self.width() - 2 * SPACING.quick_input_panel_inset)
            if self._panel.width() != width:
                self._panel.setFixedWidth(width)
            layout = self._panel.layout()
            panel_height = max(self._panel.sizeHint().height(), layout.totalHeightForWidth(width) if layout else 0)
            if self._panel.height() != panel_height:
                self._panel.setFixedHeight(panel_height)
        self._place_panel()

    def _can_submit(self) -> bool:
        return self._panel is None and not self._text_pending and (
            not self._dictating or (self._recording and self.editor.has_dictated_text())
        )

    def _submit(self) -> None:
        text = self.editor.toPlainText()
        if not text.strip() or not self._can_submit():
            return
        if self._dictating:
            self.dictation_send_requested.emit()
            return
        self.editor.clear()
        self.hide()
        self.text_submitted.emit(text)
        if self._text_pending and not self.isVisible():
            self.show_input(activate=False)

    def _start_voice(self) -> None:
        if self._panel is None:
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
        focused = self.editor.hasFocus()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.save()
            painter.setClipPath(outline)
            fill = QColor(self._theme.composer)
            if self._host_backdrop is not None:
                fill.setAlpha(92)
            painter.fillPath(outline, fill)
            if focused:
                painter.fillPath(bar_outline, QColor(feature_color("quick_input_focus_tint", self._owner._dark)))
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
            if focused:
                border.setColor(QColor(feature_color("quick_input_focus_border", self._owner._dark)))
            painter.strokePath(bar_outline, border)
