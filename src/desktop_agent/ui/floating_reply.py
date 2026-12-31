"""A word-by-word reply beneath the floating prompt, without taking focus."""

from math import ceil

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSignalBlocker, QSize, Qt, QUrl, QVariantAnimation, Slot
from PySide6.QtGui import (
    QAbstractTextDocumentLayout, QColor, QCursor, QDesktopServices, QGuiApplication, QPainter, QPainterPath, QPalette,
    QTextCursor, QTextDocument, QTransform,
)

from desktop_agent.domain.screen_answer import ScreenAnswerStyle
from desktop_agent.ui.companion_message import CompanionMessage
from desktop_agent.ui.design_tokens import CORNERS, SPACING
from desktop_agent.ui.motion import reduce_motion
from desktop_agent.ui.reply_text import allowed_reply_link
from desktop_agent.ui.settings_controls import _continuous_corner, _continuous_rect
from desktop_agent.ui.theme import BRAND_BLUE, theme_for


class FloatingReply(CompanionMessage):
    _MAX_PREVIEW = 220
    _WORD_INTERVAL = 0.11
    _CARET_GUTTER = 34
    _CARET_RADIUS = 7
    _CARET_CLEARANCE = 12
    _STEP_INNER_RADIUS = 5

    def __init__(self, bar):
        super().__init__()
        self._bar = bar
        self._label.hide()
        self.setMouseTracking(True)
        self._pressed_link = ""
        self._reply_document: QTextDocument | None = None
        self._corner = _continuous_corner(CORNERS.squircle)
        self._inside_corner = _continuous_corner(self._STEP_INNER_RADIUS)
        self._line_top: float | None = None
        self._step_y: float | None = None
        self._growth = QVariantAnimation(self)
        self._growth.setDuration(165)
        self._growth.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._growth.valueChanged.connect(self._resize_reply)
        self._tail_edge = 0.0
        self._tail_growth = QVariantAnimation(self)
        self._tail_growth.setDuration(self._growth.duration())
        self._tail_growth.setEasingCurve(self._growth.easingCurve())
        self._tail_growth.valueChanged.connect(self._set_tail_edge)
        self._caret_target = QPointF()
        self._caret_position = QPointF()
        self._caret_motion = QVariantAnimation(self)
        self._caret_motion.setDuration(90)
        self._caret_motion.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._caret_motion.valueChanged.connect(self._set_caret_position)
        self._pulse = QVariantAnimation(self)
        self._pulse.setDuration(150)
        self._pulse.setStartValue(1.24)
        self._pulse.setEndValue(1.0)
        self._pulse.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse.valueChanged.connect(lambda _value: self.update())

    @Slot(str, object)
    def show_reply(self, text: str, chat_location=None) -> None:
        theme = theme_for(self._bar._owner._dark)
        self.set_app_font(self._bar.font())
        self._show_text(
            text, screen_answer=True, max_characters=self._MAX_PREVIEW, chat_location=chat_location,
            style=ScreenAnswerStyle(
                background=theme.field, foreground=theme.text,
                duration_seconds=min(12, max(5, len(text[:self._MAX_PREVIEW].split()) / 3)),
            ),
        )

    def _size_for_message(self) -> None:
        size = self._target_size()
        self._move_caret(animate=False)
        self._grow_tail(animate=False)
        self._resize_reply(size)

    def _update_reveal(self) -> None:
        super()._update_reveal()
        if not self.isVisible():
            return
        previous_top = self._line_top
        size = self._target_size()
        self._growth.stop()
        self._pulse.stop()
        # Lay out the new row and its dot together before the next paint.
        animated = previous_top == self._line_top and not reduce_motion()
        self._move_caret(animate=animated)
        self._grow_tail(animate=animated and self._step_y is not None)
        if animated:
            self._pulse.start()
        if not animated or size == self.size():
            self._resize_reply(size)
        else:
            with QSignalBlocker(self._growth):
                self._growth.setStartValue(self.size())
                self._growth.setEndValue(size)
                self._growth.setCurrentTime(0)
            self._growth.start()

    def _target_size(self) -> QSize:
        label, size, document = self._measure_message(self._visible_document)
        minimum_body_size = 2 * CORNERS.squircle + 1
        vertical_padding = max(self._PADDING_Y, (minimum_body_size - label.height() + 1) // 2)
        label.moveTop(vertical_padding)
        self._label.setGeometry(label)
        cursor = QTextCursor(document)
        end = self._visible_text_end() + int(self._preview_cutoff and self._shown == len(self._frames))
        cursor.setPosition(min(end, document.characterCount() - 1))
        block = cursor.block()
        block_rect = document.documentLayout().blockBoundingRect(block)
        layout = block.layout()
        position = cursor.positionInBlock()
        line = layout.lineForTextPosition(position)
        x, _ = line.cursorToX(position)
        line_top = label.top() + block_rect.y() + line.y()
        self._line_top = line_top
        self._reply_document = document
        self._step_y = None
        body_height = label.height() + 2 * vertical_padding
        if cursor.currentTable() is None and (layout.lineCount() > 1 or block != document.begin()):
            self._step_y = max(line_top + 2, minimum_body_size - 0.5)
            body_height = max(body_height, ceil(self._step_y + CORNERS.squircle + self._STEP_INNER_RADIUS + 0.5))
        self._caret_target = QPointF(
            label.left() + block_rect.x() + x + self._PADDING_X + self._CARET_CLEARANCE,
            line_top + line.height() / 2,
        )
        body_width = max(size.width(), minimum_body_size + self._SHADOW_OFFSET)
        footer_width = self._answer_footer_width(show_menu=self._shown == len(self._frames))
        size.setWidth(max(body_width + self._CARET_GUTTER, footer_width))
        size.setHeight(body_height + self._SHADOW_OFFSET + self._answer_footer_height())
        return size

    def _resize_reply(self, size: QSize) -> None:
        self.resize(size)
        self._position()
        self.update()

    def _card_bounds(self) -> QRectF:
        return super()._card_bounds().adjusted(0, 0, -self._CARET_GUTTER, 0)

    def _reply_outline(self) -> QPainterPath:
        bounds = self._card_bounds()
        radius = CORNERS.squircle
        if self._step_y is None:
            return _continuous_rect(bounds, radius)

        left, right, top, bottom = bounds.left(), bounds.right(), bounds.top(), bounds.bottom()
        tail_right = min(right, max(left + 2 * radius, self._tail_edge))
        step = self._step_y
        inner_radius = self._STEP_INNER_RADIUS
        if min(right - tail_right, bottom - step) < radius + inner_radius:
            return _continuous_rect(bounds, radius)

        path = QPainterPath(QPointF(left + radius, top))
        path.connectPath(self._corner.translated(right - radius, top))
        shoulder = QTransform.fromTranslate(right, step - radius)
        shoulder.rotate(90)
        path.connectPath(shoulder.map(self._corner))
        notch = QTransform.fromTranslate(tail_right + inner_radius, step)
        notch.scale(-1, 1)
        path.connectPath(notch.map(self._inside_corner))
        for x, y, angle in (
            (tail_right, bottom - radius, 90),
            (left + radius, bottom, 180),
            (left, top + radius, 270),
        ):
            placement = QTransform.fromTranslate(x, y)
            placement.rotate(angle)
            path.connectPath(placement.map(self._corner))
        path.closeSubpath()
        return path

    def _move_caret(self, *, animate: bool) -> None:
        self._caret_motion.stop()
        if not animate or self._caret_position == self._caret_target:
            self._set_caret_position(self._caret_target)
            return
        start = QPointF(self._caret_position.x(), self._caret_target.y())
        self._set_caret_position(start)
        with QSignalBlocker(self._caret_motion):
            self._caret_motion.setStartValue(start)
            self._caret_motion.setEndValue(self._caret_target)
            self._caret_motion.setCurrentTime(0)
        self._caret_motion.start()

    def _set_caret_position(self, position: QPointF) -> None:
        self._caret_position = position
        self.update()

    def _grow_tail(self, *, animate: bool) -> None:
        self._tail_growth.stop()
        target = self._caret_target.x() - self._CARET_CLEARANCE
        if not animate or target == self._tail_edge:
            self._set_tail_edge(target)
            return
        with QSignalBlocker(self._tail_growth):
            self._tail_growth.setStartValue(self._tail_edge)
            self._tail_growth.setEndValue(target)
            self._tail_growth.setCurrentTime(0)
        self._tail_growth.start()

    def _set_tail_edge(self, x: float) -> None:
        self._tail_edge = x
        self.update()

    def _caret_center(self, radius: float) -> QPointF:
        x = self._caret_position.x()
        if self._step_y is not None:
            right = self._card_bounds().right()
            edge = self._tail_edge
            if right - edge < CORNERS.squircle + self._STEP_INNER_RADIUS:
                edge = right
            x = max(x, edge + self._CARET_CLEARANCE)
        return QPointF(min(x, self.width() - radius), self._caret_position.y())

    def paintEvent(self, event) -> None:
        if self._reply_document is None:
            return
        outline = self._reply_outline()
        scale = self._pulse.currentValue() if self._pulse.state() == QVariantAnimation.State.Running else 1.0
        radius = self._CARET_RADIUS * scale
        center = self._caret_center(radius)

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(outline, QColor(self._answer_background))
            painter.save()
            painter.setClipPath(outline)
            painter.translate(self._label.pos())
            context = QAbstractTextDocumentLayout.PaintContext()
            context.palette.setColor(QPalette.ColorRole.Text, QColor(self._style.foreground))
            self._reply_document.documentLayout().draw(painter, context)
            painter.restore()

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(BRAND_BLUE))
            painter.drawEllipse(center, radius, radius)

    def _reply_link_at(self, position: QPointF) -> str:
        if self._reply_document is None or not self._reply_outline().contains(position):
            return ""
        href = self._reply_document.documentLayout().anchorAt(position - self._label.pos())
        return href if allowed_reply_link(href) else ""

    def mouseMoveEvent(self, event) -> None:
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._reply_link_at(event.position()) else Qt.CursorShape.ArrowCursor)
        event.accept()

    def mousePressEvent(self, event) -> None:
        self._pressed_link = self._reply_link_at(event.position()) if event.button() == Qt.MouseButton.LeftButton else ""
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        href, self._pressed_link = self._pressed_link, ""
        if event.button() == Qt.MouseButton.LeftButton and href and href == self._reply_link_at(event.position()):
            QDesktopServices.openUrl(QUrl(href))
        event.accept()

    def _position(self) -> None:
        if self._bar.isVisible():
            anchor = self._bar.geometry()
            screen = QGuiApplication.screenAt(anchor.center()) or self._bar.screen()
            center_x = anchor.center().x()
            y = anchor.bottom() + 1 + SPACING.related
        else:
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            if screen is None:
                return
            bounds = screen.availableGeometry()
            center_x = bounds.center().x()
            y = bounds.top() + SPACING.quick_input_top_gutter
        if screen is None:
            return
        bounds = screen.availableGeometry()
        x = center_x - (self.width() - self._CARET_GUTTER) // 2
        self.move(
            max(bounds.left(), min(x, bounds.right() + 1 - self.width())),
            max(bounds.top(), min(y, bounds.bottom() + 1 - self.height())),
        )

    def _tick(self) -> None:
        super()._tick()
        if self.isVisible():
            self._position()

    def dismiss(self) -> None:
        self._growth.stop()
        self._tail_growth.stop()
        self._pulse.stop()
        self._caret_motion.stop()
        super().dismiss()
