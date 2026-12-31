"""Companion labels and temporary on-screen responses."""

import logging
import math
import os
from dataclasses import replace
from time import monotonic

from PySide6.QtCore import QEasingCurve, QMimeData, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QTextDocument,
    QTextOption,
)
from PySide6.QtWidgets import QLabel, QMenu, QToolButton, QWidget

from desktop_agent.domain.screen_answer import ScreenAnswerStyle
from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import SPACING, TOOLTIP, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.display_timing import interval_for_refresh
from desktop_agent.ui.motion import TOOLTIP_FADE_MS, reduce_motion
from desktop_agent.ui.reply_text import document_prefix, markdown_document, reveal_positions
from desktop_agent.ui.theme import BLACK, BRAND_BLUE, WHITE
from desktop_agent.ui.settings_controls import _continuous_rect

logger = logging.getLogger(__name__)


class CompanionMessage(QWidget):
    """Show click-through guidance or an interactive on-screen answer."""

    _WORD_INTERVAL = 0.15
    _READ_TIME = 3.5
    _MAX_TEXT_WIDTH = TOOLTIP.max_text_width
    _PADDING_X = TOOLTIP.horizontal_padding
    _PADDING_Y = TOOLTIP.vertical_padding
    _SHADOW_OFFSET = TOOLTIP.shadow_offset
    _ACTION_SIZE = 24
    requested = Signal(str)
    pin_requested = Signal()
    chat_requested = Signal(object)
    read_requested = Signal(str)
    stop_reading_requested = Signal()
    open_reader_requested = Signal(str, object)
    message_shown = Signal(str)
    visibility_changed = Signal(bool)

    def __init__(self, mascot=None):
        super().__init__()
        self._mascot = mascot
        self._screen_answer = False
        self._style = ScreenAnswerStyle()
        self._frames = range(0)
        self._answer_background = BLACK
        self._set_interactive(False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self._hovering_answer = False
        self._pinned = False
        self._chat_location = None
        self._copy_button = self._answer_button(self._copy_answer)
        self._pin_button = self._answer_button(self._toggle_pin)
        self._chat_button = self._answer_button(self._open_chat)
        self._answer_buttons = (self._copy_button, self._pin_button, self._chat_button)
        self._more_button = self._answer_button(self._open_answer_menu)
        self._answer_menu = QMenu(self)
        self._answer_menu.aboutToHide.connect(self._answer_menu_closed)
        self._reading = False
        self._label = QLabel(self)
        self._label.setTextFormat(Qt.TextFormat.RichText)
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._label.setStyleSheet(
            f"QLabel {{ color: {BRAND_BLUE}; background: transparent; border: none; padding: 0; }}"
        )
        self.set_app_font(QGuiApplication.font())
        self._markdown = QTextDocument()
        self._visible_document = self._markdown
        self._preview_cutoff = False
        self._shown = 0
        self._next_word_at = 0.0
        self._hide_at = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(interval_for_refresh(60.0))
        self._timer.timeout.connect(self._tick)
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(TOOLTIP_FADE_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.valueChanged.connect(self.setWindowOpacity)
        self._fade.finished.connect(self._fade_finished)

    def _set_interactive(self, enabled: bool) -> None:
        kind = Qt.WindowType.Tool if enabled else (
            Qt.WindowType.ToolTip | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not enabled)
        self.setWindowFlags(
            kind | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )

    def _answer_button(self, action) -> QToolButton:
        button = QToolButton(self)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setFixedSize(self._ACTION_SIZE, self._ACTION_SIZE)
        button.setIconSize(QSize(14, 14))
        button.setProperty("munshiTooltipBelow", True)
        button.clicked.connect(action)
        button.hide()
        return button

    def _answer_footer_height(self) -> int:
        return self._ACTION_SIZE + SPACING.related if self._screen_answer else 0

    def _answer_footer_width(self, *, show_menu: bool = True) -> int:
        if not self._screen_answer:
            return 0
        actions = 2 + int(self._chat_location is not None) + int(show_menu)
        return self._PADDING_X * 2 + actions * self._ACTION_SIZE + (actions - 1) * SPACING.related

    def _label_action(self, button: QToolButton, icon: str, message: str) -> None:
        button.setIcon(lucide_icon(icon, self._action_foreground))
        label = translate(message)
        button.setAccessibleName(label)
        button.setToolTip(label)

    def _style_answer_actions(self, foreground: str, background: str) -> None:
        self._action_foreground = foreground
        self._label_action(self._copy_button, "copy", "Copy")
        self._label_action(self._pin_button, "pin", "Pin")
        self._label_action(self._chat_button, "chat-circle-dots", "Open in chat")
        color = QColor(background)
        hover = color.lighter(135) if color.lightness() < 128 else color.darker(112)
        self._label_action(self._more_button, "dots-three", "More options")
        for button in (*self._answer_buttons, self._more_button):
            button.setStyleSheet(
                "QToolButton { border: none; border-radius: 12px; "
                f"background: {background}; }} QToolButton:hover {{ background: {hover.name()}; }}"
            )

    def _toggle_pin(self) -> None:
        if self._pinned:
            self._pinned = False
            self._label_action(self._pin_button, "pin", "Pin")
            if not self._hovering_answer:
                self._hide_at = monotonic() + self._read_time()
        else:
            self.pin_requested.emit()

    def keep_pinned(self) -> None:
        self._pinned = True
        self._hide_at = None
        self._label_action(self._pin_button, "pin-off", "Unpin")

    def show_pinned_answer(self, source) -> None:
        self._show_text(
            source._source_message, screen_answer=True, chat_location=source._chat_location,
            max_characters=source._max_characters,
            style=replace(
                source._style, position="bottom right", anchor=None, animation="instant",
                background=source._answer_background, foreground=source._action_foreground,
            ),
        )
        self.keep_pinned()

    def _open_chat(self) -> None:
        if self._chat_location is not None:
            self.chat_requested.emit(self._chat_location)

    def set_reading(self, reading: bool) -> None:
        self._reading = reading
        if not reading and not self._pinned and self._shown == len(self._frames):
            self._hide_at = monotonic() + self._read_time()

    def _open_answer_menu(self) -> None:
        self._answer_menu.clear()
        if self._reading:
            self._answer_menu.addAction(translate("Stop reading"), self.stop_reading_requested.emit)
        else:
            self._answer_menu.addAction(translate("Read aloud"), lambda: self.read_requested.emit(self._source_message))
        self._answer_menu.addAction(
            translate("Read at your own pace"),
            lambda: self.open_reader_requested.emit(self._source_message, self.geometry()),
        )
        self._answer_menu.addAction(translate("Hide"), self.dismiss)
        self._hide_at = None
        self._answer_menu.popup(self._more_button.mapToGlobal(self._more_button.rect().bottomLeft()))

    def _answer_menu_closed(self) -> None:
        if not self._pinned and not self._reading and self._shown == len(self._frames):
            self._hide_at = monotonic() + self._read_time()

    def _copy_answer(self) -> None:
        data = QMimeData()
        data.setText(self._source_message)
        data.setHtml(self._markdown.toHtml())
        QGuiApplication.clipboard().setMimeData(data)
        self._copy_button.setIcon(lucide_icon("check", self._action_foreground))

    def _update_answer_hover(self, now: float) -> None:
        if not self._screen_answer:
            return
        hovered = self.geometry().contains(QCursor.pos()) or self._answer_menu.isVisible()
        self._more_button.setVisible(hovered and self._shown == len(self._frames))
        if hovered == self._hovering_answer:
            return
        self._hovering_answer = hovered
        self._copy_button.setVisible(hovered)
        self._pin_button.setVisible(hovered)
        self._chat_button.setVisible(hovered and self._chat_location is not None)
        if hovered:
            self._hide_at = None
            if self._fade.state() == QVariantAnimation.State.Running and self._fade.endValue() == 0.0:
                self._start_fade(self.windowOpacity(), 1.0)
        else:
            self._label_action(self._copy_button, "copy", "Copy")
            if self._shown == len(self._frames) and not self._pinned and not self._reading:
                self._hide_at = now + self._read_time()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._screen_answer:
            buttons = (*self._answer_buttons, self._more_button) if self._chat_location is not None else (
                self._copy_button, self._pin_button, self._more_button,
            )
            for index, button in enumerate(buttons):
                x = self._PADDING_X + index * (self._ACTION_SIZE + SPACING.related)
                button.move(x, self.height() - self._ACTION_SIZE)

    def set_app_font(self, app_font: QFont) -> None:
        font = QFont(app_font)
        font.setPixelSize(TYPE.body)
        font.clearVariableAxes()
        font.setBold(True)
        self._label.setFont(font)

    @Slot(str)
    def show_message(self, text: str) -> None:
        self._show_text(text, screen_answer=False)

    @Slot(str, object, object)
    def show_screen_answer(self, text: str, style: ScreenAnswerStyle | None = None, chat_location=None) -> None:
        self._show_text(text, screen_answer=True, style=style, chat_location=chat_location)

    def _show_text(
        self, text: str, *, screen_answer: bool, style: ScreenAnswerStyle | None = None,
        max_characters: int | None = None, chat_location=None,
    ) -> None:
        style = style or ScreenAnswerStyle()
        message = str(text).strip()
        if not message:
            self.dismiss()
            return
        if (
            self.isVisible()
            and message == getattr(self, "_source_message", None)
            and screen_answer == self._screen_answer
            and style == self._style
            and chat_location == self._chat_location
        ):
            return
        if self.isVisible():
            self.dismiss()
        if self._screen_answer != screen_answer:
            self._set_interactive(screen_answer)
        self._screen_answer = screen_answer
        self._hovering_answer = False
        self._pinned = False
        self._reading = False
        self._max_characters = max_characters
        self._chat_location = chat_location
        for button in (*self._answer_buttons, self._more_button):
            button.hide()
        self._style = style
        self._source_message = message
        self._markdown = markdown_document(message, self._label.font())
        if not self._markdown.toPlainText().strip():
            self.dismiss()
            return
        self._fade.stop()
        self._prepare_reveal(max_characters)
        self._shown = len(self._frames) if reduce_motion() else 1
        self._update_reveal()
        self.setAccessibleName(self._markdown.toPlainText().strip())
        self._size_for_message()
        now = monotonic()
        self._next_word_at = now + self._reveal_interval()
        self._hide_at = now + self._read_time() if self._shown == len(self._frames) else None
        self._position()
        if screen_answer:
            self._answer_background = style.background or self._contrasting_background()
            foreground = style.foreground or self._contrasting_text(self._answer_background)
            self._style_answer_actions(foreground, self._answer_background)
        else:
            foreground = BRAND_BLUE
        self._label.setStyleSheet(
            f"QLabel {{ color: {foreground}; background: transparent; border: none; padding: 0; }}"
        )
        instant = reduce_motion() or style.animation == "instant"
        self.setWindowOpacity(1.0 if instant else 0.0)
        self.show()
        self.raise_()
        if self._mascot is not None and self._mascot.isVisible():
            self._mascot.raise_()
        self._exclude_from_capture()
        self._timer.start()
        if not instant:
            self._start_fade(0.0, 1.0)
        self._update_answer_hover(monotonic())
        self.message_shown.emit(self._markdown.toPlainText().strip())

    def _start_fade(self, start, end):
        self._fade.stop()
        self._fade.setStartValue(start)
        self._fade.setEndValue(end)
        self._fade.start()

    def _fade_finished(self):
        if self._fade.endValue() == 0.0:
            self._timer.stop()
            self.hide()

    def _prepare_reveal(self, max_characters: int | None) -> None:
        full_length = self._markdown.characterCount() - 1
        end = full_length
        if max_characters is not None and len(self._markdown.toPlainText()) > max_characters:
            prefix = self._markdown.toPlainText()[:max_characters]
            end = len(prefix.encode("utf-16-le")) // 2
            words = reveal_positions(self._markdown)
            end = max((position for position in words if position <= end), default=end)
        self._preview_cutoff = end < full_length
        animation = self._style.animation
        if animation in {"fade", "instant"}:
            self._frames = (end,)
        else:
            positions = reveal_positions(self._markdown, characters=animation == "typewriter")
            self._frames = tuple(position for position in positions if position <= end)
            if not self._frames or (self._preview_cutoff and self._frames[-1] < end):
                self._frames += (end,)

    def _visible_text_end(self) -> int:
        return self._frames[self._shown - 1] if self._shown else 0

    def _read_time(self) -> float:
        return self._style.duration_seconds if self._screen_answer else self._READ_TIME

    def _reveal_interval(self) -> float:
        if self._style.animation == "typewriter":
            return min(self._WORD_INTERVAL / 5, 8 / max(1, len(self._frames)))
        return min(self._WORD_INTERVAL, 12 / max(1, len(self._frames)))

    def _update_reveal(self) -> None:
        complete = self._shown == len(self._frames)
        if complete and not self._preview_cutoff:
            self._visible_document = self._markdown.clone()
        else:
            self._visible_document = document_prefix(
                self._markdown, self._visible_text_end(), ellipsis=complete and self._preview_cutoff,
            )
        if not self._label.isHidden():
            self._label.setText(self._visible_document.toHtml())

    @staticmethod
    def _contrasting_text(background: str) -> str:
        color = QColor(background)
        def linear(channel):
            return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        luminance = (
            0.2126 * linear(color.redF()) + 0.7152 * linear(color.greenF())
            + 0.0722 * linear(color.blueF())
        )
        return WHITE if luminance < 0.179 else BLACK

    def _size_for_message(self) -> None:
        label_rect, size, _ = self._measure_message(self._markdown.clone())
        self._label.setGeometry(label_rect)
        size.setWidth(max(size.width(), self._answer_footer_width()))
        self.setFixedSize(size)

    def _measure_message(self, document: QTextDocument) -> tuple[QRect, QSize, QTextDocument]:
        document.setDocumentMargin(0)
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        document.setDefaultTextOption(options)
        document.setTextWidth(self._MAX_TEXT_WIDTH)
        # Fit the longest wrapped line instead of leaving the unused portion
        # of the maximum width empty. Keep a small allowance for font rounding.
        width = min(self._MAX_TEXT_WIDTH, max(1, math.ceil(document.idealWidth()) + 2))
        document.setTextWidth(width)
        height = max(self._label.fontMetrics().height(), math.ceil(document.size().height()))
        left = self._PADDING_X if self._screen_answer else 44
        right = self._PADDING_X if self._screen_answer else 10
        top = self._PADDING_Y
        if self._style.shape == "ellipse":
            left += math.ceil(width * 0.21)
            right = left
            top += math.ceil(height * 0.21)
        elif self._style.shape == "pill":
            left += height // 2
            right = left
        label_rect = QRect(left, top, width, height)
        card_width = width + left + right + self._SHADOW_OFFSET
        card_height = max(44, height + 2 * top) + self._SHADOW_OFFSET + self._answer_footer_height()
        card_size = QSize(card_width, card_height)
        return label_rect, card_size, document

    def _contrasting_background(self) -> str:
        target = self.geometry()
        screen = QGuiApplication.screenAt(target.center())
        if screen is None:
            return BLACK
        local = target.translated(-screen.geometry().topLeft())
        sample = screen.grabWindow(0, local.x(), local.y(), local.width(), local.height())
        if sample.isNull():
            return BLACK
        pixels = sample.toImage().scaled(
            5, 5, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        brightness = 0.0
        for y in range(pixels.height()):
            for x in range(pixels.width()):
                color = pixels.pixelColor(x, y)
                brightness += 0.2126 * color.redF() + 0.7152 * color.greenF() + 0.0722 * color.blueF()
        return BLACK if brightness >= 0.5 * pixels.width() * pixels.height() else WHITE

    def _position(self) -> None:
        cursor = QCursor.pos()
        x = cursor.x() + 8
        y = cursor.y() + 6
        screen = QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
        interval = interval_for_refresh(screen.refreshRate() if screen is not None else 60.0)
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        if screen is not None:
            bounds = screen.availableGeometry()
            placement = self._style.position
            if self._style.anchor is not None:
                horizontal, vertical = self._style.anchor
                x = bounds.left() + round(horizontal * bounds.width()) - self.width() // 2
                y = bounds.top() + round(vertical * bounds.height()) - self.height() // 2
            elif placement != "pointer":
                inset = self._PADDING_X
                if placement.endswith("left"):
                    x = bounds.left() + inset
                elif placement.endswith("right"):
                    x = bounds.right() + 1 - self.width() - inset
                else:
                    x = bounds.center().x() - self.width() // 2
                if placement.startswith("top"):
                    y = bounds.top() + inset
                elif placement.startswith("bottom"):
                    y = bounds.bottom() + 1 - self.height() - inset
                else:
                    y = bounds.center().y() - self.height() // 2
            if y + self.height() > bounds.bottom() + 1:
                y = bounds.bottom() - self.height() + 1
            x = max(bounds.left(), min(x, bounds.right() - self.width() + 1))
            y = max(bounds.top(), min(y, bounds.bottom() - self.height() + 1))
        self.move(x, y)

    def _tick(self) -> None:
        now = monotonic()
        self._update_answer_hover(now)
        if reduce_motion() and self._shown < len(self._frames):
            self._fade.stop()
            self.setWindowOpacity(1.0)
            self._shown = len(self._frames)
            self._update_reveal()
            if not self._hovering_answer and not self._pinned:
                self._hide_at = now + self._read_time()
        if self._shown < len(self._frames) and now >= self._next_word_at:
            self._shown += 1
            self._update_reveal()
            self._next_word_at = now + self._reveal_interval()
            if self._shown == len(self._frames) and not self._hovering_answer and not self._pinned:
                self._hide_at = now + self._read_time()
        if self._hide_at is not None and not self._reading and now >= self._hide_at:
            self._hide_at = None
            if reduce_motion():
                self.dismiss()
            else:
                self._start_fade(self.windowOpacity(), 0.0)
            return
        if not self._screen_answer:
            self._position()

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
                logger.warning("Could not exclude companion message from screen capture")
        except (OSError, AttributeError):
            logger.warning("Could not exclude companion message from screen capture", exc_info=True)

    def dismiss(self) -> None:
        self._timer.stop()
        self._fade.stop()
        self._hide_at = None
        self._answer_menu.hide()
        self.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def closeEvent(self, event) -> None:
        self.dismiss()
        super().closeEvent(event)

    def _card_bounds(self) -> QRectF:
        return QRectF(self.rect()).adjusted(
            0.5, 0.5, -0.5 - self._SHADOW_OFFSET, -0.5 - self._SHADOW_OFFSET - self._answer_footer_height()
        )

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = self._card_bounds()
        shape = self._style.shape
        if shape == "squircle":
            path = _continuous_rect(bounds, 16)
        else:
            path = QPainterPath()
            if shape == "ellipse":
                path.addEllipse(bounds)
            elif shape == "rectangle":
                path.addRect(bounds)
            else:
                radius = bounds.height() / 2 if shape == "pill" else 16
                path.addRoundedRect(bounds, radius, radius)
        if self._screen_answer:
            painter.fillPath(path, QColor(self._answer_background))
            painter.end()
            return
        painter.fillPath(
            path.translated(self._SHADOW_OFFSET, self._SHADOW_OFFSET), QColor(BRAND_BLUE)
        )
        painter.setBrush(QColor(WHITE))
        painter.setPen(QPen(QColor(BRAND_BLUE), 1))
        painter.drawPath(path)
        painter.end()
