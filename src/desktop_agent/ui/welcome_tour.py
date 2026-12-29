"""First launch tour using Munshi's shared compact dialog styles."""

from math import ceil, pi, sin
from pathlib import Path

from PySide6.QtCore import QAbstractAnimation, QEvent, QMargins, QPointF, QRectF, QSizeF, Qt, QUrl, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QFontMetricsF, QPainter, QPen, QTransform
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView,
    QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton,
    QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import CompactDialogContent, CompactTrayDialog
from desktop_agent.ui.design_tokens import CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import HoverIconAnimation, lucide_icon, lucide_renderer
from desktop_agent.ui.keycap import keycap_style
from desktop_agent.ui.motion import reduce_motion
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import ACRYLIC_SURFACE_ALPHA, feature_color, theme_for
from desktop_agent.ui.wordmark import application_icon, render_wordmark


_ONBOARDING_ASSETS = Path(__file__).resolve().parent.parent / "assets" / "onboarding"


class _OnboardingVideo(QGraphicsView):
    """Composite Qt video into the rounded dialog with its other widgets."""

    def __init__(self, filename, height):
        from PySide6.QtMultimedia import QMediaPlayer
        from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

        super().__init__()
        self.setFixedHeight(height)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("background: transparent; border: 0;")
        self.viewport().setAutoFillBackground(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)

        scene = QGraphicsScene(self)
        self.setScene(scene)
        self._clip = QGraphicsPathItem()
        self._clip.setPen(QPen(Qt.PenStyle.NoPen))
        self._clip.setFlag(QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape)
        scene.addItem(self._clip)
        self._video = QGraphicsVideoItem(self._clip)
        self._video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatioByExpanding)

        self.player = QMediaPlayer(self)
        self.player.setVideoOutput(self._video)
        self.player.setLoops(QMediaPlayer.Loops.Infinite)
        self.player.setSource(QUrl.fromLocalFile(str(_ONBOARDING_ASSETS / filename)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = QSizeF(self.viewport().size())
        self.setSceneRect(QRectF(self.viewport().rect()))
        self._video.setSize(size)
        # Only the top corners are visible in the artwork viewport.
        bounds = QRectF(0, 0, size.width(), size.height() + DIALOG.compact_radius)
        self._clip.setPath(_continuous_rect(bounds.adjusted(.5, .5, -.5, 0), DIALOG.compact_radius))

    def set_active(self, active):
        self.setVisible(active)
        if active:
            self.player.play()
        else:
            self.player.pause()


class _PermissionIcon(QWidget):
    """Paint a Lucide SVG with a short accent on each page entry."""

    _durations = {"scan-eye": 650, "mouse-pointer-click": 460, "mic": 650}

    def __init__(self, name, color):
        super().__init__()
        self.setFixedSize(DIALOG.compact_icon, DIALOG.compact_icon)
        self._name = name
        self._color = QColor(color)
        self._renderer = lucide_renderer(name, color, parent=self)
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(self._durations[name])
        self._animation.valueChanged.connect(self.update)

    def showEvent(self, event):
        super().showEvent(event)
        if not reduce_motion():
            self._animation.start()

    def hideEvent(self, event):
        self._animation.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        moving = self._animation.state() == QAbstractAnimation.State.Running
        progress = self._animation.currentValue() if moving else 1.0
        pulse = sin(pi * progress) if moving else 0.0

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(self.width() / 24, self.height() / 24)
            painter.save()
            if moving and self._name == "mouse-pointer-click":
                scale = 1 - .10 * pulse
                painter.translate(5, 5)
                painter.scale(scale, scale)
                painter.translate(-5, -5)
            self._renderer.render(painter, QRectF(0, 0, 24, 24))
            painter.restore()
            if moving:
                self._paint_accent(painter, progress, pulse)

    def _paint_accent(self, painter, progress, pulse):
        color = QColor(self._color)
        color.setAlphaF(.85 * pulse)
        painter.setPen(QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))

        if self._name == "scan-eye":
            y = 5 + 14 * progress
            painter.drawLine(QPointF(5, y), QPointF(19, y))
        elif self._name == "mouse-pointer-click":
            radius = 2 + 2.5 * progress
            painter.drawEllipse(QPointF(5.5, 5.5), radius, radius)
        else:
            radius = 8 + 3 * progress
            wave = QRectF(12 - radius, 12 - radius, 2 * radius, 2 * radius)
            painter.drawArc(wave, -35 * 16, 70 * 16)
            painter.drawArc(wave, 145 * 16, 70 * 16)


class _TourButton(QPushButton):
    """Use the shared dialog colors with a continuous corner outline."""

    _icon_extent = DIALOG.compact_icon

    def __init__(self, text, dark):
        super().__init__(text)
        self.setProperty("tourAction", True)
        self._dark = dark
        self._icon_name = None
        self._action_icon = None
        self._disabled_action_icon = None
        self._icon_trailing = False
        self._icon_gap = SPACING.icon_gap
        self._icon_rotation = 0
        self._icon_ink = QRectF()
        self._icon_motion = HoverIconAnimation(self)

    def set_action_icon(self, name, *, trailing=False, gap=SPACING.icon_gap):
        self._icon_name = name
        self._icon_trailing = trailing
        self._icon_gap = gap
        self._icon_rotation = {"arrow-left": 90, "arrow-right": -90}.get(name, 0)
        for renderer in (self._action_icon, self._disabled_action_icon):
            if renderer is not None:
                renderer.deleteLater()
        color = "dialog_action_text" if self.objectName() == "compactConfirm" else "dialog_text"
        # Rotate the same Lucide arrow glyph for consistent shafts and arrowheads.
        asset = "arrow-down" if self._icon_rotation else name
        self._action_icon = lucide_renderer(asset, feature_color(color, self._dark), parent=self) if asset else None
        self._disabled_action_icon = (
            lucide_renderer(asset, feature_color("brand_button_disabled_text", self._dark), parent=self)
            if asset and self.objectName() == "compactConfirm" else None
        )
        self._icon_ink = self._measure_icon_ink()
        self._icon_motion.reset()
        self.updateGeometry()
        self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.isEnabled() and self._action_icon is not None:
            self._icon_motion.play()

    def sizeHint(self):
        return super().sizeHint().grownBy(QMargins(0, 0, ceil(self._icon_span()), 0))

    def _measure_icon_ink(self):
        if self._action_icon is None:
            return QRectF()
        view = self._action_icon.viewBoxF()
        scale = self._icon_extent / max(view.width(), view.height())
        transform = QTransform().rotate(self._icon_rotation).scale(scale, scale)
        # Center using the painted strokes. SVG viewboxes include invisible margins.
        ink = self._action_icon.boundsOnElement("").translated(-view.center())
        return transform.mapRect(ink)

    def _icon_span(self):
        return self._icon_ink.width() + self._icon_gap if self._action_icon is not None else 0

    def _paint_action_icon(self, painter, center):
        if self._action_icon is None:
            return
        amount = float(self._icon_motion.currentValue() or 0) if self.isEnabled() else 0
        extent = self._icon_extent
        rect = QRectF(-extent / 2, -extent / 2, extent, extent)
        if self._icon_rotation:
            direction = -1 if self._icon_rotation > 0 else 1
            painter.translate(center + direction * 2 * amount, self.height() / 2)
            painter.rotate(self._icon_rotation)
        else:
            lift = -amount if self._icon_name in {"folder-open", "package-plus"} else 0
            painter.translate(center, self.height() / 2 + lift)
            angle = {
                "folder-open": -12,
                "package-plus": -9,
                "settings-2": 18,
                "arrow-clockwise": 45,
            }.get(self._icon_name, 0)
            painter.rotate(angle * amount)
        renderer = self._action_icon
        if not self.isEnabled() and self._disabled_action_icon is not None:
            renderer = self._disabled_action_icon
        renderer.render(painter, rect)

    def paintEvent(self, event):
        enabled = self.isEnabled()
        highlighted = enabled and (self.underMouse() or self.hasFocus())
        primary = self.objectName() == "compactConfirm"
        color = "dialog_action_text" if primary else "dialog_text"
        if primary and not enabled:
            fill = "brand_button_disabled_background"
            color = "brand_button_disabled_text"
        elif primary:
            fill = "dialog_action_hover" if highlighted and not self.isDown() else "dialog_action_background"
        elif self.objectName() == "tourMicrophoneSettings":
            fill = "onboarding_settings_button_hover" if highlighted or self.isDown() else "onboarding_settings_button"
        else:
            fill = "dialog_button_hover" if highlighted or self.isDown() else "dialog_button"

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.fillPath(_continuous_rect(bounds, CORNERS.settings_button), QColor(feature_color(fill, self._dark)))
            painter.setPen(QColor(feature_color(color, self._dark)))
            metrics = QFontMetricsF(self.font())
            ink = metrics.tightBoundingRect(self.text())
            icon_span = self._icon_span()
            left = (self.width() - ink.width() - icon_span) / 2
            text_left = left if self._icon_trailing else left + icon_span
            baseline = (self.height() + metrics.ascent() - metrics.descent()) / 2
            painter.drawText(QPointF(text_left - ink.left(), baseline), self.text())
            icon_left = left + ink.width() + self._icon_gap if self._icon_trailing else left
            self._paint_action_icon(painter, icon_left - self._icon_ink.left())


def _tour_surface_path(rect):
    return _continuous_rect(QRectF(rect).adjusted(.5, .5, -.5, -.5), DIALOG.compact_radius)


class _TourOutline(QWidget):
    """Paint the frame above the full-bleed artwork without taking mouse input."""

    def __init__(self, tour):
        super().__init__(tour)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._pen = QPen(QColor(feature_color("dialog_border", tour.dark)), DIALOG.compact_border)
        self.setGeometry(tour.rect())
        tour.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
        return super().eventFilter(watched, event)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(self._pen)
            painter.drawPath(_tour_surface_path(self.rect()))


class WelcomeTour(CompactDialogContent):
    preferred_width = DIALOG.minimum_width + 96
    preferred_body_height = None

    """Introduce the controls without requesting capture or changing permissions."""

    def __init__(self, available_size, activation_hotkey, approval_mode, *, dark):
        super().__init__(
            translate("Welcome to Munshi"), "", dark=dark, icon=None,
            confirm_text=translate("Next"), cancel_text=translate("Back"),
            auto_accept=False,
        )
        theme = theme_for(dark)
        self.setFixedWidth(min(self.preferred_width, max(1, available_size.width() - 32)))
        self.findChild(QLabel, "compactTitle").hide()
        self.findChild(QLabel, "compactDetail").hide()
        card_layout = self.layout()
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)
        card_layout.takeAt(0)  # Header
        card_layout.takeAt(0)  # Detail
        card_layout.takeAt(0)  # Action spacer
        card_layout.takeAt(0)  # Shared actions layout
        footer = QGridLayout()
        footer.setContentsMargins(*([DIALOG.compact_padding] * 4))
        footer.setColumnStretch(0, 1)
        footer.setColumnStretch(2, 1)
        footer.addWidget(self.cancel, 1, 0, Qt.AlignmentFlag.AlignLeft)
        footer.addWidget(self.confirm, 1, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute)
        self._paginator = QWidget()
        dots = QHBoxLayout(self._paginator)
        dots.setContentsMargins(0, 0, 0, 0)
        dots.setSpacing(SPACING.compact)
        footer.addWidget(self._paginator, 1, 1, Qt.AlignmentFlag.AlignCenter)
        card_layout.addLayout(footer)
        self.cancel.set_action_icon("arrow-left", gap=SPACING.icon_gap + SPACING.micro)
        body_height_limit = max(100, available_size.height() - 96)
        preferred_body_height = self.preferred_body_height or round(self.width() * 2 / 3) + 104
        self._body_height = min(preferred_body_height, body_height_limit)
        art_height = max(1, self._body_height - 104)
        self._welcome_art = self._make_welcome_art(art_height)
        card_layout.insertWidget(0, self._welcome_art)
        self._shortcut_art = self._make_shortcut_art(activation_hotkey)
        if self._shortcut_art is not None:
            card_layout.insertWidget(0, self._shortcut_art)
        self.setStyleSheet(self.styleSheet() + f"""
            QFrame#tourIllustration {{
                background: {theme.field}; border: 1px solid {theme.panel_border};
                border-radius: {CORNERS.settings_button}px;
            }}
            QFrame#tourPermission {{ background: transparent; border: 0; }}
            QScrollArea#tourScroll, QWidget#tourViewport, QWidget#tourPage {{ background: transparent; border: 0; }}
            QLabel {{ font-weight: {TYPE.semibold}; }}
            QPushButton {{ font-weight: {TYPE.bold}; }}
            QPushButton[tourAction=true] {{ padding-left: {SPACING.standard}px; padding-right: {SPACING.standard}px; }}
            QLabel#tourTitle {{ font-size: {TYPE.dialog_heading}px; font-weight: {TYPE.semibold}; }}
            QLabel#tourSupporting {{ color: {feature_color("dialog_muted", dark)}; }}
            {keycap_style("QLabel[tourKey=true]", dark=dark)}
            QLabel[tourActivationKey=true] {{ border-color: {feature_color("dialog_action_background", dark)}; }}
        """)

        self._pages = QStackedWidget()
        for page in self._tour_pages(theme.text, approval_mode, activation_hotkey):
            scroll = QScrollArea()
            scroll.setObjectName("tourScroll")
            scroll.viewport().setObjectName("tourViewport")
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            scroll.viewport().setAutoFillBackground(False)
            page.setAutoFillBackground(False)
            self._pages.addWidget(scroll)
        self._page_dots = []
        for _ in range(self._pages.count()):
            dot = QFrame()
            dot.setFixedSize(SPACING.related, SPACING.related)
            dots.addWidget(dot)
            self._page_dots.append(dot)
        card_layout.insertWidget(card_layout.count() - 1, self._pages)
        access_page = self._pages.widget(1).widget()
        access_page.ensurePolished()
        access_height = access_page.layout().totalHeightForWidth(self.width()) + SPACING.standard
        self._body_height = min(max(self._body_height, access_height), body_height_limit)
        welcome_page = self._pages.widget(0).widget()
        welcome_page.ensurePolished()
        copy_height = welcome_page.layout().totalHeightForWidth(self.width())
        self._welcome_art.setFixedHeight(min(art_height, max(1, self._body_height - copy_height)))
        self.close_button.raise_()

        self.cancel.clicked.disconnect()
        self.cancel.clicked.connect(lambda: self._show_page(self._pages.currentIndex() - 1))
        self.confirm.clicked.connect(self._advance)
        self._outline = _TourOutline(self)
        self._show_page(0)

    def _make_welcome_art(self, height):
        return _OnboardingVideo("munshi_launch.mp4", height)

    def _tour_pages(self, foreground, approval_mode, gesture):
        return (
            self._welcome_page(foreground),
            self._access_page(foreground, approval_mode),
            self._shortcut_page(gesture),
        )

    def _make_action_button(self, text):
        return _TourButton(text, self.dark)

    def _surface_color(self):
        surface = QColor(theme_for(self.dark).panel)
        if self.acrylic:
            surface.setAlpha(ACRYLIC_SURFACE_ALPHA)
        return surface

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(_tour_surface_path(self.rect()), self._surface_color())

    @staticmethod
    def _label(text, *, heading=False, centered=False, supporting=False):
        label = QLabel(translate(text))
        label.setWordWrap(True)
        if heading:
            label.setObjectName("tourTitle")
        elif supporting:
            label.setObjectName("tourSupporting")
        if centered:
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return label

    @staticmethod
    def _page():
        page = QWidget()
        page.setObjectName("tourPage")
        layout = QVBoxLayout(page)
        padding = SPACING.standard
        layout.setContentsMargins(padding, padding, padding, padding)
        layout.setSpacing(SPACING.standard)
        return page, layout

    @staticmethod
    def _illustration(layout):
        # Temporary artwork area. A single exported visual can replace its contents.
        frame = QFrame()
        frame.setObjectName("tourIllustration")
        art = QVBoxLayout(frame)
        art.setContentsMargins(SPACING.standard, SPACING.standard, SPACING.standard, SPACING.standard)
        art.setSpacing(SPACING.compact)
        art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        frame.setMinimumHeight(132)
        layout.addWidget(frame)
        return art

    def _welcome_page(self, foreground):
        page, layout = self._page()
        layout.addStretch()
        layout.addWidget(self._label("Munshi, your desktop assistant", heading=True, centered=True))
        layout.addWidget(self._label(
            "Ask a question, find something on your screen, learn a new software, or get a task done."
            "\nJust speak or type.",
            centered=True, supporting=True,
        ))
        layout.addStretch()
        return page

    def _access_page(self, foreground, approval_mode):
        page, layout = self._page()
        layout.setContentsMargins(SPACING.standard, DIALOG.compact_close_height, SPACING.standard, SPACING.standard)
        layout.addWidget(self._label("What Munshi can see and do", heading=True))

        cards = QVBoxLayout()
        cards.setSpacing(SPACING.compact)
        layout.addLayout(cards)

        def add_permission(icon, title, explanation):
            card = QFrame()
            card.setObjectName("tourPermission")
            row = QHBoxLayout(card)
            row.setContentsMargins(SPACING.standard, SPACING.medium, SPACING.standard, SPACING.medium)
            row.setSpacing(SPACING.compact)
            symbol = _PermissionIcon(icon, foreground)
            row.addWidget(symbol, 0, Qt.AlignmentFlag.AlignTop)
            copy = QVBoxLayout()
            copy.setSpacing(SPACING.related)
            copy.addWidget(self._label(title))
            copy.addWidget(self._label(explanation, supporting=True))
            row.addLayout(copy, 1)
            cards.addWidget(card)
            return copy

        add_permission(
            "scan-eye", "See what's on your screen",
            "When you ask for help with something on your screen, Munshi may send a screenshot or text "
            "from the screen to the AI service you chose. Use Select screen area to limit what it can see.",
        )
        add_permission(
            "mouse-pointer-click", "Click and type for you",
            "Munshi can click buttons and type in your apps. "
            "With your current settings, it asks before taking action."
            if approval_mode == "ask" else
            "Munshi can click buttons and type in your apps. Full access is on, so it can act "
            "without asking first. You can change this in Settings.",
        )
        microphone = add_permission(
            "mic", "Talk to Munshi",
            "You can speak instead of typing. If you use the mic, your audio is sent to the service "
            "that turns your speech into text. You can manage mic access in Windows.",
        )
        microphone_settings = self._make_action_button(translate("Open microphone settings"))
        microphone_settings.set_action_icon("settings-2")
        microphone_settings.setObjectName("tourMicrophoneSettings")
        microphone_settings.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("ms-settings:privacy-microphone"))
        )
        microphone.addSpacing(SPACING.medium - SPACING.related)
        microphone.addWidget(microphone_settings, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return page

    def _make_shortcut_art(self, gesture):
        if gesture != "double-left-ctrl" or not (_ONBOARDING_ASSETS / "controls.mp4").is_file():
            return None
        video = _OnboardingVideo("controls.mp4", max(1, self._body_height - 104))
        video.setAccessibleName(translate("Left Ctrl activation illustration"))
        return video

    def _shortcut_page(self, gesture):
        page, layout = self._page()
        layout.addStretch()
        if gesture != "disabled":
            if self._shortcut_art is None:
                self._shortcut_keycaps(layout)
            heading = (
                "Hold Left Ctrl to talk to Munshi"
                if gesture == "hold-left-ctrl" else "Double-tap Left Ctrl to talk to Munshi"
            )
            detail = "You can change the shortcut in Settings."
        else:
            heading = "Start from the chat box"
            detail = "Type a message to get started. You can enable the voice shortcut in Settings."
        layout.addWidget(self._label(heading, heading=True, centered=True))
        layout.addWidget(self._label(detail, centered=True, supporting=True))
        layout.addStretch()
        return page

    def _shortcut_keycaps(self, layout):
        art = self._illustration(layout)
        for keys in (("A", "S", "D", "F", "G"), ("Left Ctrl", "Win", "Alt", "Space")):
            row = QHBoxLayout()
            row.setSpacing(SPACING.compact)
            row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for caption in keys:
                key = QLabel(translate(caption))
                key.setProperty("tourKey", True)
                key.setProperty("tourActivationKey", caption == "Left Ctrl")
                key.setAlignment(Qt.AlignmentFlag.AlignCenter)
                key.setMinimumWidth(35)
                row.addWidget(key)
            art.addLayout(row)

    def _show_page(self, index):
        welcome_visible = index == 0
        self._welcome_art.set_active(welcome_visible)
        shortcut_visible = index == self._pages.count() - 1 and self._shortcut_art is not None
        if self._shortcut_art is not None:
            self._shortcut_art.set_active(shortcut_visible)
        artwork_height = self._welcome_art.height() if welcome_visible else (self._shortcut_art.height() if shortcut_visible else 0)
        self._pages.setFixedHeight(self._body_height - artwork_height)
        self.close_button.set_idle_color(feature_color("dialog_muted", self.dark))
        self.close_button.raise_()
        self._outline.raise_()
        self._pages.setCurrentIndex(index)
        self.cancel.setVisible(index > 0)
        last_page = index == self._pages.count() - 1
        self.confirm.setText(translate("Get started" if last_page else "Next"))
        self.confirm.set_action_icon("arrow-right", trailing=True, gap=SPACING.icon_gap + SPACING.micro)
        self._paginator.setAccessibleName(f"{index + 1} / {len(self._page_dots)}")
        for page, dot in enumerate(self._page_dots):
            color = theme_for(self.dark).text if page == index else feature_color("dialog_muted", self.dark)
            if page != index:
                muted = QColor(color)
                muted.setAlphaF(.45)
                color = muted.name(QColor.NameFormat.HexArgb)
            dot.setStyleSheet(f"background: {color}; border-radius: {dot.width() / 2}px;")
        self.layout().activate()
        self.setFixedHeight(self.layout().sizeHint().height())
        self.confirm.setFocus(Qt.FocusReason.OtherFocusReason)

    def _advance(self):
        index = self._pages.currentIndex() + 1
        if index == self._pages.count():
            self.finished.emit(True)
        else:
            self._show_page(index)


def show_welcome_tour(activation_hotkey, approval_mode, appearance):
    application = QApplication.instance()
    screen = application.screenAt(QCursor.pos()) or application.primaryScreen()
    bounds = screen.availableGeometry()
    scheme = application.styleHints().colorScheme()
    palette = application.palette()
    system_dark = scheme == Qt.ColorScheme.Dark or (
        scheme == Qt.ColorScheme.Unknown and palette.window().color().lightness() < 128
    )
    dark = appearance == "dark" or (appearance == "system" and system_dark)

    tour = WelcomeTour(bounds.size(), activation_hotkey, approval_mode, dark=dark)
    # Resampling the desktop blur on the GUI thread interrupts video presentation.
    dialog = CompactTrayDialog(tour, initial_focus=tour.confirm, centered=True, live_backdrop=False, movable=True)
    dialog.layout().setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
    quit_on_close = application.quitOnLastWindowClosed()
    application.setQuitOnLastWindowClosed(False)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        application.setQuitOnLastWindowClosed(quit_on_close)
        dialog.deleteLater()
