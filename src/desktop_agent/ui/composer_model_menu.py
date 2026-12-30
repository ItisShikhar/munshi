"""Composer model menu with independently selectable request-scoped models."""


from typing import get_args

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QSlider, QStackedWidget,
    QStyle, QStyleOptionSlider, QVBoxLayout, QWidget, QWidgetAction,
)

from desktop_agent.domain.providers import (
    DECISION_MODELS, PROVIDERS, Provider, ThinkingEffort, model_metadata,
)
from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CONTROL_SIZE, CORNERS, POPOVER, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.motion import PANE_TRANSITION_MS, reduce_motion
from desktop_agent.ui.pane_transition import paint_pane_frames
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.tertiary_button import TertiaryButton
from desktop_agent.ui.sidebar_metrics import sidebar_item_height
from desktop_agent.ui.theme import WHITE, feature_color, theme_for


class _ThinkingSlider(QSlider):
    """Draw the available stops using Qt's native slider positions."""

    def __init__(self, dark):
        super().__init__(Qt.Orientation.Horizontal)
        self._dark = dark
        self.setObjectName("modelThinkingSlider")

    def paintEvent(self, event):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        style = self.style()

        def handle_center():
            handle = style.subControlRect(
                QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, self,
            )
            return QRectF(handle).center()

        position = handle_center()
        track = QRectF(0, position.y() - POPOVER.thinking_track_height / 2,
                       self.width(), POPOVER.thinking_track_height)
        radius = track.height() / 2
        shape = QPainterPath()
        shape.addRoundedRect(track, radius, radius)
        theme = theme_for(self._dark)
        accent = QColor(feature_color("thinking_fill", self._dark))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(shape, QColor(feature_color("thinking_track", self._dark)))
        painter.save()
        painter.setClipPath(shape)
        filled = QRectF(track)
        if option.upsideDown:
            filled.setLeft(position.x())
        else:
            filled.setRight(position.x())
        painter.fillRect(filled, accent)
        painter.setPen(Qt.PenStyle.NoPen)
        mark_radius = POPOVER.thinking_mark_size / 2
        for value in range(self.minimum(), self.maximum() + 1):
            option.sliderPosition = value
            center = handle_center()
            in_fill = filled.left() <= center.x() <= filled.right()
            role = "thinking_mark_filled" if in_fill else "thinking_mark_unfilled"
            painter.setBrush(QColor(feature_color(role, self._dark)))
            painter.drawEllipse(center, mark_radius, mark_radius)
        painter.restore()
        if self.hasFocus():
            painter.setPen(QPen(accent, 2))
        elif not self._dark:
            painter.setPen(QPen(QColor(theme.window_border)))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(WHITE))
        thumb_radius = POPOVER.thinking_thumb_size / 2
        painter.drawEllipse(position, thumb_radius, thumb_radius)
        painter.end()


class _ModelMenuRow(QPushButton):
    """Model option with the same smooth hover surface as sidebar rows."""

    def __init__(self, dark, parent=None):
        super().__init__(parent)
        self._dark = dark
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def showEvent(self, event):
        super().showEvent(event)
        labels = [self.findChild(QLabel, "modelMenuTitle"), self.findChild(QLabel, "modelMenuDetail")]
        labels = [label for label in labels if label is not None]
        height = sum(label.fontMetrics().height() for label in labels)
        height += max(0, len(labels) - 1) * SPACING.micro + 2 * POPOVER.model_row_vertical
        self.setMinimumHeight(height)
        self.updateGeometry()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event):
        if self.underMouse() or self.isDown():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme_for(self._dark).hover))
            painter.drawPath(_continuous_rect(
                QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), POPOVER.item_radius
            ))
            painter.end()
        super().paintEvent(event)


class ComposerModelMenu(QMenu):
    """Show model categories and slide to a category's choices."""

    selection_changed = Signal()

    def __init__(self, settings_provider, parent=None):
        super().__init__(parent)
        self._settings_provider = settings_provider
        self._overrides = {}
        self._dark = True
        self._animation = None
        self._transition_frames = None
        self._anchor = None
        self._tooltip_controller = getattr(parent, "_tooltip_controller", None)
        self.setObjectName("composerModelMenu")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._stack = QStackedWidget()
        action = QWidgetAction(self)
        action.setDefaultWidget(self._stack)
        self.addAction(action)

    def overrides(self):
        return dict(self._overrides)

    def restore_overrides(self, saved):
        """Restore composer controls without emitting an edit or changing defaults."""
        if not isinstance(saved, dict):
            return
        provider = self._settings_provider().selected_provider
        self._overrides = {}
        for category in ("conversation", "planner"):
            model = saved.get(category)
            if isinstance(model, str) and PROVIDERS[provider].accepts_model_id(model):
                self._overrides[category] = model
            effort = saved.get(f"{category}_effort")
            if effort in get_args(ThinkingEffort):
                self._overrides[f"{category}_effort"] = effort
            speed = saved.get(f"{category}_speed")
            if provider == Provider.OPENROUTER and speed in ("on", "off"):
                self._overrides[f"{category}_speed"] = speed
        decision = saved.get("decision")
        if decision in DECISION_MODELS:
            self._overrides["decision"] = decision

    def _name(self, model, *, include_publisher=False):
        if not model:
            return translate("Auto")
        metadata = model_metadata(model)
        if metadata:
            return metadata.name
        publisher, _, name = model.removesuffix(":nitro").rpartition("/")
        if include_publisher and publisher:
            return f"{publisher[:1].upper()}{publisher[1:]} {name}"
        return name

    def _configured(self, category, settings):
        if category == "conversation":
            return settings.conversation_model_for() or settings.model_for()
        if category == "planner":
            return settings.model_for()
        return settings.decision_model

    def _options(self, category, settings):
        provider = settings.selected_provider
        if category == "decision":
            return [(model, model) for model in DECISION_MODELS]
        config = PROVIDERS[provider]
        entries = list(config.visual_models) + list(config.text_models)
        options = [(label, model) for label, model, _effort in entries if model]
        configured = self._configured(category, settings)
        if configured:
            options.insert(0, (self._name(configured), configured))
        seen = set()
        result = []
        for label, model in options:
            base_model = model.removesuffix(":nitro")
            if base_model not in seen:
                seen.add(base_model)
                metadata = model_metadata(model)
                result.append((metadata.name if metadata else label, model))
        return result

    def configure(self, dark):
        self._finish_transition()
        self._dark = dark
        self.setProperty("lightAppearance", not dark)
        theme = theme_for(dark)
        self.setStyleSheet(f"""
            QMenu#composerModelMenu {{ background: transparent; border: none; padding: {POPOVER.outer_padding}px; }}
            QWidget#modelMenuPage, QScrollArea#modelListScroll, QScrollArea#modelListScroll > QWidget > QWidget {{ background: transparent; border: none; }}
            QScrollArea#modelListScroll QScrollBar:vertical {{
                background: transparent; border: none; width: {SPACING.icon_gap}px;
                margin: {SPACING.micro}px 0;
            }}
            QScrollArea#modelListScroll QScrollBar::handle:vertical {{
                background: {theme.diagnostics}; border-radius: {SPACING.icon_gap // 2}px;
                min-height: {CONTROL_SIZE.action_button}px;
            }}
            QScrollArea#modelListScroll QScrollBar::handle:vertical:hover {{ background: {theme.text}; }}
            QScrollArea#modelListScroll QScrollBar::add-line:vertical,
            QScrollArea#modelListScroll QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
            QScrollArea#modelListScroll QScrollBar::add-page:vertical,
            QScrollArea#modelListScroll QScrollBar::sub-page:vertical {{ background: transparent; }}
            QPushButton#modelMenuOption {{ background: transparent; border: none; color: {theme.text};
                padding: 0; text-align: left; }}
            QPushButton#modelSpeedButton {{ background: transparent; border: none; border-radius: {CORNERS.menu}px; }}
            QPushButton#modelSpeedButton:hover {{ background: {theme.hover}; }}
            QPushButton#modelSpeedButton:checked {{ background: {theme.hover}; }}
            QSlider#modelThinkingSlider::groove:horizontal {{
                height: {POPOVER.thinking_track_height}px; background: transparent;
            }}
            QSlider#modelThinkingSlider::handle:horizontal {{
                width: {POPOVER.thinking_thumb_size}px; background: transparent;
                margin: -{(POPOVER.thinking_thumb_size - POPOVER.thinking_track_height) // 2}px 0;
            }}
            QLabel#modelMenuTitle {{ color: {theme.sidebar_text}; font-weight: {TYPE.medium}; }}
            QLabel#modelMenuDetail {{ color: {theme.muted}; font-size: {TYPE.supporting}px; }}
        """)
        while self._stack.count():
            page = self._stack.widget(0)
            self._stack.removeWidget(page)
            page.deleteLater()
        settings = self._settings_provider()
        root = self._page()
        root.setProperty("modelCategories", True)
        for category, title in (("conversation", "Conversation"), ("planner", "Planner"), ("decision", "Decision")):
            selected = self._overrides.get(category)
            detail = self._name(selected or self._configured(category, settings))
            if not selected:
                detail = f"{translate('Auto')} · {detail}"
            root.layout().addWidget(self._row(translate(title), detail, "caret-right",
                                             lambda _checked=False, c=category: self._show_category(c)))
        self._stack.addWidget(root)
        self._stack.setCurrentWidget(root)
        root.layout().activate()
        self._resize_for(root)

    def _page(self):
        page = QWidget()
        page.setObjectName("modelMenuPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(POPOVER.content_padding, POPOVER.content_padding,
                                  POPOVER.content_padding, POPOVER.content_padding)
        layout.setSpacing(POPOVER.item_gap)
        return page

    def _row(self, title, detail, icon, callback):
        button = _ModelMenuRow(self._dark)
        button.setObjectName("modelMenuOption")
        button.setAccessibleName(title)
        row = QHBoxLayout(button)
        row.setContentsMargins(POPOVER.item_horizontal, POPOVER.model_row_vertical,
                               POPOVER.item_horizontal, POPOVER.model_row_vertical)
        row.setSpacing(SPACING.icon_gap)
        labels = QVBoxLayout()
        labels.setContentsMargins(0, 0, 0, 0)
        labels.setSpacing(SPACING.micro)
        name = QLabel(title)
        name.setObjectName("modelMenuTitle")
        name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        labels.addWidget(name)
        if detail:
            sub = QLabel(detail)
            sub.setObjectName("modelMenuDetail")
            sub.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            labels.addWidget(sub)
        row.addLayout(labels, 1)
        if icon:
            glyph = QLabel()
            glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            glyph.setPixmap(lucide_icon(icon, theme_for(self._dark).muted).pixmap(16, 16))
            row.addWidget(glyph)
        zoom = getattr(self.parentWidget(), "_ui_zoom", 1.0)
        row_height = sidebar_item_height(name.fontMetrics(), zoom)
        if detail:
            row_height += sub.fontMetrics().height() + SPACING.micro
        name.ensurePolished()
        if detail:
            sub.ensurePolished()
            row_height = (name.fontMetrics().height() + sub.fontMetrics().height()
                          + SPACING.micro + 2 * POPOVER.model_row_vertical)
        else:
            row_height = max(row_height, name.fontMetrics().height() + 2 * POPOVER.model_row_vertical)
        button.setMinimumHeight(row_height)
        button.clicked.connect(callback)
        return button

    def _show_category(self, category, *, forward=True):
        """Show speed, selected model and supported thinking controls."""
        settings = self._settings_provider()
        page = self._page()
        page.setProperty("modelControls", True)
        page.layout().setContentsMargins(SPACING.compact, SPACING.compact, SPACING.compact, SPACING.compact)
        effective = self._overrides.get(category) or self._configured(category, settings)
        metadata = model_metadata(effective) if category != "decision" else None
        efforts = metadata.thinking_levels if metadata else ()
        header = QHBoxLayout()
        header.setSpacing(SPACING.standard)
        speed = QPushButton()
        speed.setObjectName("modelSpeedButton")
        speed.setCheckable(True)
        speed.setFixedSize(CONTROL_SIZE.composer_button, CONTROL_SIZE.composer_button)
        speed.setIconSize(QSize(CONTROL_SIZE.settings_dropdown_icon, CONTROL_SIZE.settings_dropdown_icon))
        supported = category != "decision" and settings.selected_provider == Provider.OPENROUTER
        speed.setEnabled(supported)
        preference = self._overrides.get(f"{category}_speed")
        speed.setChecked(preference == "on" if preference else effective.endswith(":nitro"))
        def update_speed_icon(enabled):
            color = theme_for(self._dark).text if enabled else theme_for(self._dark).muted
            speed.setIcon(lucide_icon("lightning-fill" if enabled else "lightning", color))
        update_speed_icon(speed.isChecked())
        speed.toggled.connect(update_speed_icon)
        speed.setAccessibleName(translate("Nitro"))
        if self._tooltip_controller is not None:
            self._tooltip_controller.register(speed, translate("Nitro"))
        speed.toggled.connect(lambda enabled: self._set_speed(category, enabled))
        centre = QWidget()
        centre_layout = QVBoxLayout(centre)
        centre_layout.setContentsMargins(0, 0, 0, 0)
        centre_layout.setSpacing(0)
        effort_label = QLabel()
        effort_label.setObjectName("modelMenuTitle")
        effort_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        centre_layout.addWidget(effort_label)
        model_button = TertiaryButton(self._name(effective, include_publisher=True) + "  ›", dark=self._dark)
        model_button.setProperty("modelChoiceButton", True)
        model_button.setAccessibleName(translate("Select model"))
        model_button.clicked.connect(lambda: self._show_models(category))
        centre_layout.addWidget(model_button, 0, Qt.AlignmentFlag.AlignHCenter)
        back = TertiaryButton("", dark=self._dark, back_icon=True)
        back.setFixedSize(CONTROL_SIZE.composer_button, CONTROL_SIZE.composer_button)
        back.setAccessibleName(translate("Back"))
        back.setProperty("modelMenuBack", True)
        back.clicked.connect(lambda: self._slide(self._stack.widget(0), False))
        if self._tooltip_controller is not None:
            self._tooltip_controller.register(back, translate("Back"))
        header.addWidget(back)
        header.addWidget(centre, 1)
        header.addWidget(speed)
        page.layout().addLayout(header)
        if efforts:
            slider = _ThinkingSlider(self._dark)
            slider.setAccessibleName(translate("Thinking effort"))
            slider.setMinimumHeight(POPOVER.thinking_thumb_size + SPACING.related)
            slider.setRange(0, len(efforts) - 1)
            slider.setSingleStep(1)
            if settings.selected_provider == Provider.OPENAI:
                configured_effort = settings.openai_reasoning_effort
            else:
                configured_effort = settings.planner_reasoning_effort if category == "planner" else "low"
            active_effort = self._overrides.get(f"{category}_effort", configured_effort)
            if active_effort not in efforts:
                active_effort = metadata.default_effort
            slider.setValue(efforts.index(active_effort))
            def update_effort(index):
                effort = efforts[index]
                label = translate("Extra high" if effort == "xhigh" else effort.title())
                effort_label.setText(label)
                slider.setAccessibleDescription(label)
            update_effort(slider.value())
            slider.valueChanged.connect(update_effort)
            slider.valueChanged.connect(lambda index: self._set_effort(category, efforts[index]))
            page.layout().addSpacing(SPACING.related)
            page.layout().addWidget(slider)
        else:
            effort_label.setText(translate("Auto"))
        self._stack.addWidget(page)
        self._slide(page, forward)

    def _show_models(self, category):
        """A scrollable model list; choosing a row returns to the controls."""
        settings = self._settings_provider()
        page = self._page()
        page.setProperty("modelList", True)
        heading = QHBoxLayout()
        heading.setContentsMargins(POPOVER.item_horizontal, SPACING.related,
                                   POPOVER.item_horizontal, SPACING.related)
        heading.setSpacing(SPACING.icon_gap)
        title = QLabel(translate("Select model"))
        title.setObjectName("modelMenuDetail")
        heading.addWidget(title)
        heading.addStretch(1)
        back = TertiaryButton(translate("Back"), dark=self._dark, back_icon=True)
        back.setProperty("modelListBack", True)
        back.clicked.connect(lambda: self._show_category(category, forward=False))
        heading.addWidget(back)
        page.layout().addLayout(heading)
        page.layout().addSpacing(SPACING.micro)
        scroll = QScrollArea()
        scroll.setObjectName("modelListScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("modelMenuPage")
        rows = QVBoxLayout(content)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(POPOVER.item_gap)
        selected = self._overrides.get(category, "")
        choices = [(translate("Auto"), "")] + self._options(category, settings)
        for label, model in choices:
            detail = translate("Recommended set of models") if not model else ""
            check = "check" if model.removesuffix(":nitro") == selected.removesuffix(":nitro") else None
            rows.addWidget(self._row(label, detail, check,
                lambda _checked=False, value=model, key=category: self._select(key, value)))
        rows.addStretch(1)
        scroll.setWidget(content)
        content.layout().activate()
        available_height = (QGuiApplication.screenAt(self.pos()) or self.screen()).availableGeometry().height()
        scroll.setFixedHeight(min(content.sizeHint().height(), max(CONTROL_SIZE.activation_order_height, available_height // 2)))
        page.layout().addWidget(scroll)
        self._stack.addWidget(page)
        self._slide(page, True)

    def _set_speed(self, category, enabled):
        self._overrides[f"{category}_speed"] = "on" if enabled else "off"
        self.selection_changed.emit()

    def _set_effort(self, category, effort):
        self._overrides[f"{category}_effort"] = effort
        self.selection_changed.emit()

    def _slide(self, page, forward):
        self._finish_transition()
        previous = self._stack.currentWidget()
        animate = self.isVisible() and previous is not None and not reduce_motion()
        start = self.geometry()
        outgoing = previous.grab() if animate else None
        self._stack.setCurrentWidget(page)
        self._resize_for(page)
        if previous is not None and previous is not self._stack.widget(0) and previous is not page:
            self._stack.removeWidget(previous)
            previous.deleteLater()
        if not animate:
            return

        target = self.geometry()
        incoming = page.grab()
        main, child = (outgoing, incoming) if forward else (incoming, outgoing)
        effect = QGraphicsOpacityEffect(self._stack)
        effect.setOpacity(0.0)
        self._stack.setGraphicsEffect(effect)
        animation = QVariantAnimation(self)
        animation.setDuration(PANE_TRANSITION_MS)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)

        def update(progress):
            self._transition_frames = (main, child, progress, forward)
            geometry = QRect(
                round(start.x() + (target.x() - start.x()) * progress),
                round(start.y() + (target.y() - start.y()) * progress),
                round(start.width() + (target.width() - start.width()) * progress),
                round(start.height() + (target.height() - start.height()) * progress),
            )
            self.setFixedSize(geometry.size())
            self.move(geometry.topLeft())
            self.update()

        animation.valueChanged.connect(update)
        animation.finished.connect(self._finish_transition)
        self._animation = animation
        update(0.0)
        animation.start()

    def _finish_transition(self):
        if self._animation is None:
            return
        self._animation.stop()
        self._animation.deleteLater()
        self._animation = None
        self._transition_frames = None
        self._stack.setGraphicsEffect(None)
        if self._stack.currentWidget() is not None:
            self._resize_for(self._stack.currentWidget())
        self.update()

    def hideEvent(self, event):
        self._finish_transition()
        super().hideEvent(event)

    def _resize_for(self, page, minimum=0):
        page.ensurePolished()
        page.layout().activate()
        height = max(minimum, page.sizeHint().height())
        if page.property("modelCategories"):
            rows = page.findChildren(QPushButton, "modelMenuOption")
            height = max(height, sum(row.minimumHeight() for row in rows)
                         + max(0, len(rows) - 1) * POPOVER.item_gap
                         + 2 * POPOVER.content_padding)
        bounds = self._popup_bounds()
        available = bounds.width()
        labels = page.findChildren(QLabel, "modelMenuTitle") + page.findChildren(QLabel, "modelMenuDetail")
        for label in labels:
            label.ensurePolished()
        text_width = max((max(label.sizeHint().width(), label.fontMetrics().horizontalAdvance(label.text()))
                          for label in labels), default=0)
        row_width = (text_width + 2 * POPOVER.item_horizontal + SPACING.icon_gap
                     + 16 + 2 * POPOVER.content_padding + SPACING.compact)
        if page.property("modelControls") or page.property("modelList"):
            for button in page.findChildren(QPushButton):
                button.ensurePolished()
            header = page.layout().itemAt(0).layout()
            margins = page.layout().contentsMargins()
            header_width = header.sizeHint().width() + margins.left() + margins.right()
            if page.property("modelControls"):
                row_width = max(header_width, POPOVER.model_controls_min_width - 2 * POPOVER.outer_padding)
            else:
                row_width = max(row_width + SPACING.icon_gap, header_width)
        width = min(row_width, available - 2 * POPOVER.outer_padding)
        self._stack.setFixedWidth(max(1, width))
        self._stack.setFixedHeight(height)
        self.setFixedSize(
            self._stack.width() + 2 * POPOVER.outer_padding,
            height + 2 * POPOVER.outer_padding,
        )
        if self.isVisible():
            self.move(self._popup_position(self.size(), bounds))

    def _select(self, category, model):
        if model:
            previous = self._overrides.get(category) or self._configured(category, self._settings_provider())
            if previous.removesuffix(":nitro") != model.removesuffix(":nitro"):
                self._overrides.pop(f"{category}_effort", None)
            self._overrides[category] = model
        else:
            self._overrides.pop(category, None)
            self._overrides.pop(f"{category}_speed", None)
            self._overrides.pop(f"{category}_effort", None)
        self.selection_changed.emit()
        self._show_category(category, forward=False)

    def mousePressEvent(self, event):
        if self.rect().contains(event.position().toPoint()):
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.rect().contains(event.position().toPoint()):
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(theme_for(self._dark).field))
        painter.setPen(QColor(feature_color("approval_menu_border", self._dark)))
        shape = _continuous_rect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), POPOVER.radius)
        painter.drawPath(shape)
        if self._transition_frames is not None:
            main, child, progress, forward = self._transition_frames
            inset = POPOVER.outer_padding
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setClipPath(shape)
            paint_pane_frames(
                painter, main, child,
                QRectF(QPoint(inset, inset), main.deviceIndependentSize()),
                QRectF(QPoint(inset, inset), child.deviceIndependentSize()),
                progress, opening=forward,
            )

    def _popup_bounds(self):
        point = self._anchor.mapToGlobal(QPoint()) if self._anchor is not None else self.pos()
        return (QGuiApplication.screenAt(point) or self.screen()).availableGeometry()

    def _popup_position(self, size, bounds):
        point = self._anchor.mapToGlobal(QPoint()) if self._anchor is not None else self.pos()
        x = max(bounds.left(), min(point.x(), bounds.right() - size.width() + 1))
        y = max(bounds.top(), point.y() - size.height() - SPACING.icon_gap)
        return QPoint(x, y)

    def open_at(self, anchor):
        self._anchor = anchor
        self.configure(getattr(anchor.window(), "_dark", True))
        self.ensurePolished()
        self.popup(self._popup_position(self.size(), self._popup_bounds()))
