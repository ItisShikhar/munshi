"""The shared button and dropdown controls for Settings."""


from PySide6.QtCore import (
    QEasingCurve,
    QMimeData,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen, QTransform
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QLabel,
    QListWidget,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStyleOptionViewItem,
    QStylePainter,
    QWidget,
)
from pyside6_shadcn_widgets.components import Button, Select

from desktop_agent.ui.design_tokens import CONTROL_SIZE, CORNERS, SETTINGS, SPACING
from desktop_agent.ui.icons import paint_lucide as _paint_lucide, lucide_renderer
from desktop_agent.ui.motion import CHEVRON_DURATION_MS, reduce_motion
from desktop_agent.ui.sidebar_metrics import sidebar_item_height
from desktop_agent.ui.theme import BLACK, NAV_OVERLAY_ALPHA, WHITE, feature_color, settings_color, theme_for


def _continuous_corner(span: float) -> QPainterPath:
    corner = QPainterPath()
    corner.moveTo(0, 0)
    # Two cubic curves share a tangent at the midpoint. The outer control
    # points stay on the straight edges so curvature starts and ends at zero.
    corner.cubicTo(0.33 * span, 0, 0.588 * span, 0, 0.794 * span, 0.206 * span)
    corner.cubicTo(span, 0.412 * span, span, 0.67 * span, span, span)
    return corner


def _continuous_rect(rect: QRectF, radius: float = CORNERS.squircle) -> QPainterPath:
    span = min(radius, rect.height() / 2, rect.width() / 2)
    corner = _continuous_corner(span)
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    outline = QPainterPath()
    outline.moveTo(left + span, top)
    for x, y, angle in (
        (right - span, top, 0),
        (right, bottom - span, 90),
        (left + span, bottom, 180),
        (left, top + span, 270),
    ):
        placement = QTransform.fromTranslate(x, y)
        placement.rotate(angle)
        outline.connectPath(placement.map(corner))
    outline.closeSubpath()
    return outline


class _ReorderItemDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, CONTROL_SIZE.reorder_item_height)

    def paint(self, painter, option, index):
        light = bool(option.widget.window().property("lightAppearance"))
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        dark = not light
        fill = (
            feature_color("reorder_selected", dark) if selected
            else feature_color("reorder_hover", dark) if hovered
            else settings_color("field", dark)
        )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(settings_color("border", not light))))
        painter.setBrush(QColor(fill))
        painter.drawPath(_continuous_rect(QRectF(option.rect).adjusted(0.5, 0.5, -0.5, -0.5)))
        center_y = option.rect.center().y()
        _paint_lucide(
            painter,
            "dots-six-vertical",
            QColor(feature_color("reorder_icon", not light)),
            QRectF(option.rect.left() + 7, center_y - 10, 20, 20),
        )
        painter.setPen(QColor(feature_color("reorder_text", not light)))
        text_rect = option.rect.adjusted(34, 0, -12, 0)
        text = option.fontMetrics.elidedText(
            index.data(), Qt.TextElideMode.ElideRight, text_rect.width()
        )
        painter.drawText(
            text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text
        )
        if selected and option.state & QStyle.StateFlag.State_HasFocus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(feature_color("reorder_icon", not light))))
            painter.drawPath(_continuous_rect(QRectF(option.rect).adjusted(1.5, 1.5, -1.5, -1.5)))
        painter.restore()


class SettingsReorderList(QListWidget):
    """A compact, keyboard-accessible list with explicit reorder handles."""

    orderChanged = Signal()
    _mime_type = "application/x-munshi-settings-reorder"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setItemDelegate(_ReorderItemDelegate(self))
        self.setSpacing(SPACING.icon_gap)
        self.setMouseTracking(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setAcceptDrops(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QListWidget { background: transparent; border: none; outline: none; }")
        self.setAccessibleDescription(
            "Drag a handle to reorder, or select an item and press Alt plus Up or Down."
        )
        self._drag_origin = None
        self._dragged_row = None
        self._drop_position = None

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if (
            event.button() == Qt.MouseButton.LeftButton
            and index.isValid()
            and event.position().x() < self.visualRect(index).left() + 32
        ):
            self.setCurrentIndex(index)
            self._drag_origin = event.position().toPoint()
            self._dragged_row = index.row()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        if self._drag_origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (point - self._drag_origin).manhattanLength() >= QApplication.startDragDistance():
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData(self._mime_type, b"reorder")
                drag.setMimeData(mime)
                try:
                    drag.exec(Qt.DropAction.MoveAction)
                finally:
                    self._drag_origin = None
                    self._dragged_row = None
                    self._drop_position = None
                    self.viewport().unsetCursor()
                    self.viewport().update()
            return
        index = self.indexAt(point)
        if index.isValid() and point.x() < self.visualRect(index).left() + 32:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        self._dragged_row = None
        self.viewport().unsetCursor()
        super().mouseReleaseEvent(event)

    def _accepts_drag(self, event):
        return (
            event.source() is self
            and event.mimeData().hasFormat(self._mime_type)
            and self._dragged_row is not None
        )

    def dragEnterEvent(self, event):
        if self._accepts_drag(event):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not self._accepts_drag(event):
            event.ignore()
            return
        y = event.position().y()
        self._drop_position = next(
            (i for i in range(self.count()) if y < self.visualItemRect(self.item(i)).center().y()),
            self.count(),
        )
        self.viewport().update()
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

    def dragLeaveEvent(self, event):
        self._drop_position = None
        self.viewport().update()
        event.accept()

    def dropEvent(self, event):
        if not self._accepts_drag(event) or self._drop_position is None:
            event.ignore()
            return
        self._move_to_insertion(self._dragged_row, self._drop_position)
        self._drop_position = None
        self.viewport().update()
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

    def _move_to_insertion(self, source, insertion):
        if not 0 <= source < self.count() or not 0 <= insertion <= self.count():
            return
        target = insertion - (insertion > source)
        if target == source:
            return
        item = self.takeItem(source)
        self.insertItem(target, item)
        self.setCurrentItem(item)
        self.orderChanged.emit()

    def keyPressEvent(self, event):
        row = self.currentRow()
        if event.modifiers() == Qt.KeyboardModifier.AltModifier and row >= 0:
            if event.key() == Qt.Key.Key_Up and row > 0:
                self._move_to_insertion(row, row - 1)
                event.accept()
                return
            if event.key() == Qt.Key.Key_Down and row < self.count() - 1:
                self._move_to_insertion(row, row + 2)
                event.accept()
                return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drop_position is not None and self.count():
            if self._drop_position == self.count():
                y = self.visualItemRect(self.item(self.count() - 1)).bottom() + 3
            else:
                y = self.visualItemRect(self.item(self._drop_position)).top() - 3
            painter = QPainter(self.viewport())
            light = bool(self.window().property("lightAppearance"))
            painter.setPen(QPen(QColor(feature_color("reorder_indicator", not light)), 2))
            painter.drawLine(10, y, self.viewport().width() - 10, y)


def _paint_control_surface(painter: QStylePainter, widget: QWidget, *, pressed: bool) -> None:
    dark = not bool(widget.window().property("lightAppearance"))
    fill, border = settings_color("field", dark), settings_color("border", dark)
    if not widget.isEnabled():
        border = settings_color("disabled_border", dark)
    else:
        if pressed:
            fill = settings_color("pressed", dark)
        elif widget.underMouse():
            fill = settings_color("hover", dark)
            border = settings_color("hover_border", dark)
        if widget.hasFocus():
            border = settings_color("muted", dark)

    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(fill))
    painter.setPen(QPen(QColor(border)))
    painter.drawPath(_continuous_rect(QRectF(widget.rect()).adjusted(0.5, 0.5, -0.5, -0.5)))


class SettingsButton(Button):
    """Use the Settings palette and draw action buttons with smooth corners."""

    def __init__(self, text: str, *, smooth_corners: bool = True) -> None:
        super().__init__(text, variant=Button.VARIANT_OUTLINE, size=Button.SIZE_SM)
        self.setProperty("smoothCorners", smooth_corners)
        self.setStyleSheet("")
        self.setGraphicsEffect(None)
        self.setMinimumHeight(0)
        self.setIconSize(QSize(CONTROL_SIZE.settings_dropdown_icon, CONTROL_SIZE.settings_dropdown_icon))
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def sizeHint(self):
        size = super().sizeHint()
        if self.objectName() == "settingsNavItem":
            zoom = getattr(self.window(), "_ui_zoom", 1.0)
            size.setHeight(sidebar_item_height(self.fontMetrics(), zoom))
        return size

    def enable_disclosure_animation(self) -> None:
        self._chevron_angle = 90.0 if self.isChecked() else 0.0
        self._chevron_animation = QVariantAnimation(self)
        self._chevron_animation.setDuration(CHEVRON_DURATION_MS)
        self._chevron_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._chevron_animation.valueChanged.connect(self._set_chevron_angle)
        self.toggled.connect(self._animate_chevron)

    def _set_chevron_angle(self, value: float) -> None:
        self._chevron_angle = float(value)
        self.update()

    def _animate_chevron(self, expanded: bool) -> None:
        self._chevron_animation.stop()
        if reduce_motion():
            self._set_chevron_angle(90.0 if expanded else 0.0)
            return
        self._chevron_animation.setStartValue(self._chevron_angle)
        self._chevron_animation.setEndValue(90.0 if expanded else 0.0)
        self._chevron_animation.start()

    def paintEvent(self, event) -> None:
        if self.objectName() in {"settingsNavItem", "settingsNavGroup"}:
            option = QStyleOptionButton()
            self.initStyleOption(option)
            painter = QStylePainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            light = bool(self.window().property("lightAppearance"))
            selected = self.objectName() == "settingsNavItem" and self.isChecked()
            hover_alpha, selected_alpha = NAV_OVERLAY_ALPHA["light" if light else "dark"]
            if selected or self.underMouse():
                fill = QColor(BLACK if light else WHITE)
                fill.setAlpha(selected_alpha if selected else hover_alpha)
                painter.setBrush(fill)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawPath(
                    _continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNERS.sidebar_item)
                )
            if self.hasFocus():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(settings_color("focus", not light))))
                painter.drawPath(
                    _continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNERS.sidebar_item)
                )
            option.rect.adjust(12, 0, -12, 0)
            if selected:
                option.palette.setColor(
                    QPalette.ColorRole.ButtonText, QColor(theme_for(not light).text)
                )
            painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, option)
            if self.objectName() == "settingsNavGroup" and hasattr(self, "_chevron_angle"):
                painter.save()
                x = min(
                    self.width() - 18, 12 + self.fontMetrics().horizontalAdvance(self.text()) + 14
                )
                painter.translate(x, self.height() / 2)
                painter.rotate(self._chevron_angle)
                _paint_lucide(painter, "caret-right-bold", QColor(theme_for(not light).diagnostics), QRectF(-8, -8, 16, 16))
                painter.restore()
            return
        if not self.property("smoothCorners"):
            super().paintEvent(event)
            return

        option = QStyleOptionButton()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        _paint_control_surface(painter, self, pressed=self.isDown())
        painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, option)


class SettingsTertiaryIconButton(SettingsButton):
    """A quiet icon-only action that brightens on hover and has no button surface."""

    def __init__(self, icon_name: str, tooltip: str) -> None:
        super().__init__("")
        self._icon_name = icon_name
        self.setFixedSize(CONTROL_SIZE.composer_button, CONTROL_SIZE.composer_button)
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def setToolTip(self, text: str) -> None:
        super().setToolTip(text)
        self.setAccessibleName(text)

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = not bool(self.window().property("lightAppearance"))
        theme = theme_for(dark)
        color = QColor(theme.text if self.underMouse() or self.isDown() else theme.diagnostics)
        if not self.isEnabled():
            color.setAlpha(100)
        size = self.width() * 18 / CONTROL_SIZE.composer_button
        rect = QRectF((self.width() - size) / 2, (self.height() - size) / 2, size, size)
        _paint_lucide(painter, self._icon_name, color, rect)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(settings_color("focus", dark))))
            painter.drawPath(_continuous_rect(QRectF(self.rect()).adjusted(1, 1, -1, -1), CORNERS.menu))
        painter.end()


class _DropdownItemDelegate(QStyledItemDelegate):
    @staticmethod
    def _paint_selection(painter, option) -> QStyleOptionViewItem:
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            owner = option.widget
            while owner is not None and owner.property("lightAppearance") is None:
                owner = owner.parentWidget()
            light = bool(owner.property("lightAppearance")) if owner is not None else False
            theme = theme_for(not light)
            fill = theme.dropdown_selected if selected else theme.dropdown_hover
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(
                _continuous_rect(QRectF(option.rect).adjusted(1, 1, -1, -1), 8), QColor(fill)
            )
            painter.restore()
        clean = QStyleOptionViewItem(option)
        clean.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        return clean

    def paint(self, painter, option, index):
        option = self._paint_selection(painter, option)
        if index.flags() & Qt.ItemFlag.ItemIsEnabled:
            return super().paint(painter, option, index)
        painter.save()
        try:
            painter.setOpacity(painter.opacity() * 0.5)
            super().paint(painter, option, index)
        finally:
            painter.restore()

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(max(34, size.height()))
        return size


MODEL_DETAILS_ROLE = int(Qt.ItemDataRole.UserRole) + 2
MODEL_CAPABILITY_ROLE = int(Qt.ItemDataRole.UserRole) + 3
MODEL_METRICS_ROLE = int(Qt.ItemDataRole.UserRole) + 4


class _ModelItemDelegate(_DropdownItemDelegate):
    """Show a model name with muted price and speed details below it."""

    def __init__(self, combo):
        super().__init__(combo.view())
        self._combo = combo
        self._icon_cache = {}

    def _icon(self, name, color):
        key = (name, color.name())
        if key not in self._icon_cache:
            self._icon_cache[key] = lucide_renderer(name, color, parent=self)
        return self._icon_cache[key]

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        if index.data(MODEL_DETAILS_ROLE):
            size.setHeight(max(60, size.height()))
        return size

    def paint(self, painter, option, index):
        detail = index.data(MODEL_DETAILS_ROLE)
        opt = self._paint_selection(painter, option)
        self.initStyleOption(opt, index)
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        painter.save()
        if not index.flags() & Qt.ItemFlag.ItemIsEnabled:
            painter.setOpacity(0.5)
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        light = bool(self._combo.window().property("lightAppearance"))
        title = QColor(theme_for(not light).text)
        muted = QColor(feature_color("dropdown_muted", not light))
        selected = index.row() == self._combo.currentIndex()
        capability = index.data(MODEL_CAPABILITY_ROLE)
        right_margin = 30 if selected else 14
        title_margin = right_margin + (capability * 13 + 8 if capability else 0)
        text_rect = option.rect.adjusted(12, 6, -right_margin, -6)
        if capability:
            x = option.rect.right() - right_margin - capability * 14
            y = option.rect.top() + 13
            icon = self._icon("lightning-fill", muted)
            for i in range(capability):
                icon.render(painter, QRectF(x + i * 14, y, 14, 14))
        if selected:
            x = option.rect.right() - 18
            y = option.rect.top() + 19 if detail else option.rect.center().y()
            self._icon("check", title).render(painter, QRectF(x - 8, y - 8, 16, 16))
        painter.setPen(title)
        title_rect = (
            option.rect.adjusted(12, 6, -title_margin, -31)
            if detail
            else option.rect.adjusted(12, 0, -title_margin, 0)
        )
        text = painter.fontMetrics().elidedText(
            index.data() or "", Qt.TextElideMode.ElideRight, title_rect.width()
        )
        painter.drawText(
            title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text
        )
        if not detail:
            painter.restore()
            return
        painter.setPen(muted)
        font = painter.font()
        font.setPointSizeF(max(8.0, font.pointSizeF() - 1))
        painter.setFont(font)
        detail_rect = text_rect.adjusted(0, 25, 0, 0)
        metrics = index.data(MODEL_METRICS_ROLE) or []
        if not metrics:
            text = painter.fontMetrics().elidedText(
                detail, Qt.TextElideMode.ElideRight, detail_rect.width()
            )
            painter.drawText(
                detail_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text
            )
        else:
            x = float(detail_rect.left())
            for name, text in metrics:
                width = painter.fontMetrics().horizontalAdvance(text)
                if x + 18 + width > detail_rect.right():
                    break
                self._icon(name, muted).render(
                    painter, QRectF(x, detail_rect.center().y() - 7, 14, 14)
                )
                x += 18
                painter.drawText(
                    QRectF(x, detail_rect.top(), width + 2, detail_rect.height()),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    text,
                )
                x += width + 16
        painter.restore()


class SettingsUsageTable(QFrame):
    """A compact, two-column summary for provider usage."""

    def __init__(self):
        super().__init__()
        self.setObjectName("settingsUsageTable")
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(SPACING.standard, SPACING.medium, SPACING.standard, SPACING.medium)
        self._grid.setHorizontalSpacing(SPACING.standard)
        self._grid.setVerticalSpacing(SPACING.compact)
        self._grid.setColumnStretch(0, 1)

    def set_rows(self, rows: list[tuple[str, str]]) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for row, (name, value) in enumerate(rows):
            label = QLabel(name)
            label.setObjectName("settingsUsageName")
            label.setWordWrap(True)
            number = QLabel(value)
            number.setObjectName("settingsUsageValue")
            number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._grid.addWidget(label, row, 0)
            self._grid.addWidget(number, row, 1)


class SettingsComboBox(Select):
    """A smooth-corner selector with an inset, spacious option list."""

    popupOpening = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setStyleSheet("")
        view = self.view()
        view.setStyleSheet("")
        view.setSpacing(SPACING.micro)
        view.setMouseTracking(True)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setItemDelegate(_DropdownItemDelegate(view))
        self.setMinimumHeight(0)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def enable_model_details(self) -> None:
        self.setItemDelegate(_ModelItemDelegate(self))
        self.setProperty("modelDetails", True)

    def showPopup(self) -> None:
        self.popupOpening.emit()
        # Qt wraps the view in a popup frame. Style that frame as the single
        # outline and leave the view borderless, avoiding a second bottom edge.
        popup = self.view().window()
        dark = not bool(self.window().property("lightAppearance"))
        popup.setObjectName("munshiDropdownPopup")
        if isinstance(popup, QFrame):
            popup.setFrameShape(QFrame.Shape.NoFrame)
        popup.setStyleSheet(
            f"QFrame#munshiDropdownPopup {{ background: {settings_color('popup', dark)}; "
            f"border: 1px solid {settings_color('border', dark)}; "
            f"border-radius: {CORNERS.menu}px; }} "
            f"QListView {{ background: transparent; border: none; "
            f"padding: {SETTINGS.dropdown_popup_padding}px; }}"
        )
        # Give long choices more room, while Qt keeps the popup on screen.
        metrics = self.view().fontMetrics()
        text_width = max(
            (metrics.horizontalAdvance(self.itemText(index)) for index in range(self.count())),
            default=0,
        )
        content_width = text_width + 54
        if self.property("modelDetails"):
            detail_font = QFont(self.view().font())
            detail_font.setPointSizeF(max(8.0, detail_font.pointSizeF() - 1))
            detail_metrics = QFontMetrics(detail_font)
            content_width = 0
            for index in range(self.count()):
                capability = self.itemData(index, MODEL_CAPABILITY_ROLE) or 0
                title_width = metrics.horizontalAdvance(self.itemText(index)) + 12 + 30
                if capability:
                    title_width += capability * 14 + 8
                metric_items = self.itemData(index, MODEL_METRICS_ROLE) or []
                detail = self.itemData(index, MODEL_DETAILS_ROLE) or ""
                if metric_items:
                    detail_width = 12 + 14 + sum(
                        18 + detail_metrics.horizontalAdvance(str(text)) + 16
                        for _icon, text in metric_items
                    )
                elif detail:
                    detail_width = 12 + 30 + detail_metrics.horizontalAdvance(str(detail))
                else:
                    detail_width = 0
                content_width = max(content_width, title_width, detail_width)
            # Account for the popup frame and the view's item insets as well as
            # the calculated title/metrics rectangles.
            content_width += 2 * SETTINGS.dropdown_popup_padding + SETTINGS.model_popup_frame_allowance
        max_width = max(1, self.screen().availableGeometry().width() - 24)
        popup_width = min(content_width if self.property("modelDetails") else max(self.width(), content_width), max_width)
        self.view().setMinimumWidth(popup_width)
        # Bypass the library's animation, which moves the popup off its Qt position.
        QComboBox.showPopup(self)
        if self.property("modelDetails"):
            popup.resize(popup_width, popup.height())
            available = self.screen().availableGeometry()
            popup.move(max(available.left(), min(popup.x(), available.right() - popup.width() + 1)), popup.y())
        self._remove_popup_bottom_spacer(popup)

    def _remove_popup_bottom_spacer(self, popup: QWidget) -> None:
        """Remove Qt's trailing popup spacer without reducing the list viewport."""
        layout = popup.layout()
        if layout is None:
            return
        anchored_above = popup.geometry().bottom() < self.mapToGlobal(self.rect().topLeft()).y()
        item = layout.itemAt(layout.count() - 1) if layout.count() else None
        spacer = item.spacerItem() if item is not None else None
        height = spacer.sizeHint().height() if spacer is not None else 0
        if height > 0:
            position = popup.pos()
            spacer.changeSize(
                spacer.sizeHint().width(), 0,
                spacer.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Fixed,
            )
            layout.invalidate()
            popup.resize(popup.width(), max(1, popup.height() - height))
            if anchored_above:
                popup.move(position.x(), position.y() + height)
            layout.activate()

        # Qt can also give a fully visible list extra viewport height. Trim only
        # the excess below the last row, preserving matching top/bottom insets.
        view = self.view()
        if self.count() and view.verticalScrollBar().maximum() == 0:
            first = self.model().index(0, self.modelColumn(), self.rootModelIndex())
            last = self.model().index(self.count() - 1, self.modelColumn(), self.rootModelIndex())
            first_rect = view.visualRect(first)
            last_rect = view.visualRect(last)
            if first_rect.isValid() and last_rect.isValid() and first_rect.top() >= 0:
                bottom = view.viewport().height() - last_rect.bottom() - 1
                excess = max(0, bottom - first_rect.top())
                if excess:
                    position = popup.pos()
                    popup.resize(popup.width(), max(1, popup.height() - excess))
                    if anchored_above:
                        popup.move(position.x(), position.y() + excess)
                    layout.activate()

    def paintEvent(self, event) -> None:
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        _paint_control_surface(painter, self, pressed=self.view().isVisible())
        if not option.editable:
            text_rect = self.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox,
                option,
                QStyle.SubControl.SC_ComboBoxEditField,
                self,
            )
            option.currentText = self.fontMetrics().elidedText(
                option.currentText, Qt.TextElideMode.ElideRight, text_rect.width()
            )
            painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)

        light = bool(self.window().property("lightAppearance"))
        color = QColor(feature_color("dropdown_chevron" if self.isEnabled() else "dropdown_chevron_disabled", not light))
        x = 13 if self.isRightToLeft() else self.width() - 13
        y = self.rect().center().y()
        _paint_lucide(painter, "caret-down", color, QRectF(x - 8, y - 8, 16, 16))
