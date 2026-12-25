"""A click-through, word-by-word target label that follows the companion."""

import html
import logging
import math
import os
import re
from time import monotonic

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QTimer, QVariantAnimation, Signal, Slot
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
from PySide6.QtWidgets import QLabel, QWidget

from desktop_agent.domain.screen_answer import ScreenAnswerStyle
from desktop_agent.ui.design_tokens import TOOLTIP, TYPE
from desktop_agent.ui.display_timing import interval_for_refresh
from desktop_agent.ui.motion import TOOLTIP_FADE_MS, reduce_motion
from desktop_agent.ui.theme import BLACK, BRAND_BLUE, WHITE
from desktop_agent.ui.settings_controls import _continuous_rect

logger = logging.getLogger(__name__)


class CompanionMessage(QWidget):
    """Show a target label beneath the mascot without intercepting input."""

    _WORD_INTERVAL = 0.15
    _READ_TIME = 3.5
    _MAX_TEXT_WIDTH = TOOLTIP.max_text_width
    _PADDING_X = TOOLTIP.horizontal_padding
    _PADDING_Y = TOOLTIP.vertical_padding
    _SHADOW_OFFSET = TOOLTIP.shadow_offset
    requested = Signal(str)
    message_shown = Signal(str)
    visibility_changed = Signal(bool)

    def __init__(self, mascot=None):
        super().__init__()
        self._mascot = mascot
        self._screen_answer = False
        self._style = ScreenAnswerStyle()
        self._frames = range(0)
        self._answer_background = BLACK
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
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self._label = QLabel(self)
        self._label.setTextFormat(Qt.TextFormat.RichText)
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._label.setStyleSheet(
            f"QLabel {{ color: {BRAND_BLUE}; background: transparent; border: none; padding: 0; }}"
        )
        self.set_app_font(QGuiApplication.font())
        self._words = []
        self._emphasis = []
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

    def set_app_font(self, app_font: QFont) -> None:
        font = QFont(app_font)
        font.setPixelSize(TYPE.body)
        font.clearVariableAxes()
        font.setBold(True)
        self._label.setFont(font)

    @Slot(str)
    def show_message(self, text: str) -> None:
        self._show_text(text, screen_answer=False)

    @Slot(str, object)
    def show_screen_answer(self, text: str, style: ScreenAnswerStyle | None = None) -> None:
        self._show_text(text, screen_answer=True, style=style)

    def _show_text(
        self, text: str, *, screen_answer: bool, style: ScreenAnswerStyle | None = None
    ) -> None:
        style = style or ScreenAnswerStyle()
        message = " ".join(str(text).split())
        if not message:
            self.dismiss()
            return
        if (
            self.isVisible()
            and message == getattr(self, "_source_message", None)
            and screen_answer == self._screen_answer
            and style == self._style
        ):
            return
        if self.isVisible():
            self.dismiss()
        self._screen_answer = screen_answer
        self._style = style
        self._source_message = message
        self._words, self._emphasis = self._parse_message(message)
        if not self._words:
            self.dismiss()
            return
        self._fade.stop()
        self._prepare_reveal()
        self._shown = len(self._frames) if reduce_motion() else 1
        self._update_reveal()
        self.setAccessibleName(" ".join(self._words))
        self._size_for_message(message)
        now = monotonic()
        self._next_word_at = now + self._reveal_interval()
        self._hide_at = now + self._read_time() if self._shown == len(self._frames) else None
        self._position()
        if screen_answer:
            self._answer_background = style.background or self._contrasting_background()
            foreground = style.foreground or self._contrasting_text(self._answer_background)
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
        self.message_shown.emit(" ".join(self._words))

    def _start_fade(self, start, end):
        self._fade.stop()
        self._fade.setStartValue(start)
        self._fade.setEndValue(end)
        self._fade.start()

    def _fade_finished(self):
        if self._fade.endValue() == 0.0:
            self._timer.stop()
            self.hide()

    @staticmethod
    def _parse_message(message):
        words, emphasis = [], []
        for part in re.split(r"(\*\*[^*]+\*\*)", message):
            bold = part.startswith("**") and part.endswith("**") and len(part) > 4
            text = part[2:-2] if bold else part
            for word in text.split():
                words.append(word)
                emphasis.append(bold)
        return words, emphasis

    def _rich_text(self, count):
        return " ".join(
            f'<span style="font-weight:900">{html.escape(word)}</span>'
            if bold
            else html.escape(word)
            for word, bold in zip(self._words[:count], self._emphasis[:count], strict=False)
        )

    def _prepare_reveal(self) -> None:
        # Store only reveal boundaries, not a copy of every partial answer.
        plain = " ".join(self._words)
        if self._style.animation == "typewriter":
            self._frames = range(1, len(plain) + 1)
        elif self._style.animation in {"fade", "instant"}:
            self._frames = range(1)
        else:
            self._frames = range(len(self._words))

    def _read_time(self) -> float:
        return self._style.duration_seconds if self._screen_answer else self._READ_TIME

    def _reveal_interval(self) -> float:
        if self._style.animation == "typewriter":
            return min(self._WORD_INTERVAL / 5, 8 / max(1, len(self._frames)))
        return min(self._WORD_INTERVAL, 12 / max(1, len(self._frames)))

    def _update_reveal(self) -> None:
        if self._shown >= len(self._frames) or self._style.animation in {"fade", "instant"}:
            text = self._rich_text(len(self._words))
        elif self._style.animation == "typewriter":
            text = html.escape(" ".join(self._words)[:self._shown])
        else:
            text = self._rich_text(self._shown)
        self._label.setText(text)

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

    def _size_for_message(self, message: str) -> None:
        del message
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(self._label.font())
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        document.setDefaultTextOption(options)
        document.setHtml(self._rich_text(len(self._words)))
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
        self._label.setGeometry(left, top, width, height)
        self.setFixedSize(
            width + left + right + self._SHADOW_OFFSET,
            max(44, height + 2 * top) + self._SHADOW_OFFSET,
        )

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
        if reduce_motion() and self._shown < len(self._frames):
            self._fade.stop()
            self.setWindowOpacity(1.0)
            self._shown = len(self._frames)
            self._update_reveal()
            self._hide_at = now + self._read_time()
        if self._shown < len(self._frames) and now >= self._next_word_at:
            self._shown += 1
            self._update_reveal()
            self._next_word_at = now + self._reveal_interval()
            if self._shown == len(self._frames):
                self._hide_at = now + self._read_time()
        if self._hide_at is not None and now >= self._hide_at:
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

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(
            0.5, 0.5, -0.5 - self._SHADOW_OFFSET, -0.5 - self._SHADOW_OFFSET
        )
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
