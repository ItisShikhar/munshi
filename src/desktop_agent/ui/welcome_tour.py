"""First launch tour using Munshi's shared compact dialog styles."""

from html import escape
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, QSizeF, Qt, QUrl
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView,
    QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton,
    QScrollArea, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import CompactDialogContent, CompactTrayDialog
from desktop_agent.ui.design_tokens import CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon, lucide_renderer, paint_lucide
from desktop_agent.ui.keycap import keycap_style
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import ACRYLIC_SURFACE_ALPHA, feature_color, theme_for
from desktop_agent.ui.wordmark import application_icon, render_wordmark


_ONBOARDING_ASSETS = Path(__file__).resolve().parent.parent / "assets" / "onboarding"


class _OnboardingVideo(QGraphicsView):
    """Composite Qt video into the rounded dialog with its other widgets."""

    def __init__(self, filename, height):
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
    """Paint the SVG directly at the window's current display scale."""

    def __init__(self, name, color):
        super().__init__()
        self.setFixedSize(DIALOG.compact_icon, DIALOG.compact_icon)
        self._renderer = lucide_renderer(name, color, parent=self)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            self._renderer.render(painter, QRectF(self.rect()))


class _TourButton(QPushButton):
    """Use the shared dialog colors with a continuous corner outline."""

    def __init__(self, text, dark):
        super().__init__(text)
        self.setProperty("tourAction", True)
        self._dark = dark

    def paintEvent(self, event):
        highlighted = self.isEnabled() and (self.underMouse() or self.hasFocus())
        primary = self.objectName() == "compactConfirm"
        if primary:
            fill = "dialog_action_hover" if highlighted and not self.isDown() else "dialog_action_background"
        elif self.objectName() == "tourMicrophoneSettings":
            fill = "onboarding_settings_button_hover" if highlighted or self.isDown() else "onboarding_settings_button"
        else:
            fill = "dialog_button_hover" if highlighted or self.isDown() else "dialog_button"

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.fillPath(_continuous_rect(bounds, CORNERS.settings_button), QColor(feature_color(fill, self._dark)))
            color = "dialog_action_text" if primary else "dialog_text"
            painter.setPen(QColor(feature_color(color, self._dark)))
            metrics = self.fontMetrics()
            ink = metrics.tightBoundingRect(self.text())
            icon = self.icon()
            icon_size = QSize() if icon.isNull() else self.iconSize()
            icon_span = 0 if icon.isNull() else icon_size.width() + SPACING.icon_gap
            left = (self.width() - ink.width() - icon_span) / 2
            trailing = self.isRightToLeft()
            text_left = left if trailing else left + icon_span
            baseline = (self.height() + metrics.ascent() - metrics.descent()) / 2
            painter.drawText(QPointF(text_left - ink.left(), baseline), self.text())
            if not icon.isNull():
                icon_left = left + ink.width() + SPACING.icon_gap if trailing else left
                icon_top = (self.height() - icon_size.height()) / 2
                icon.paint(painter, QRect(round(icon_left), round(icon_top), icon_size.width(), icon_size.height()))


def _tour_chevron(widget, color, *, back=False):
    # The Lucide caret has 8 x 14 units of ink inside its 24 x 24 viewbox.
    extent = DIALOG.compact_icon
    size = QSize(round(extent * 8 / 24), round(extent * 14 / 24))
    ratio = widget.devicePixelRatioF()
    pixmap = QPixmap(round(size.width() * ratio), round(size.height() * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        if back:
            painter.translate(size.width(), 0)
            painter.scale(-1, 1)
        paint_lucide(painter, "caret-right", color, QRectF(
            (size.width() - extent) / 2, (size.height() - extent) / 2, extent, extent,
        ))
    return QIcon(pixmap), size


class WelcomeTour(CompactDialogContent):
    """Introduce the controls without requesting capture or changing permissions."""

    def __init__(self, available_size, activation_hotkey, approval_mode, *, dark):
        super().__init__(
            translate("Welcome to Munshi"), "", dark=dark, icon=None,
            confirm_text=translate("Next"), cancel_text=translate("Back"),
            auto_accept=False,
        )
        theme = theme_for(dark)
        self.setFixedWidth(min(DIALOG.minimum_width + 96, max(1, available_size.width() - 32)))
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
        self._terms_notice = QLabel()
        self._terms_notice.setObjectName("tourTermsNotice")
        self._terms_notice.setWordWrap(True)
        notice_policy = self._terms_notice.sizePolicy()
        notice_policy.setRetainSizeWhenHidden(True)
        self._terms_notice.setSizePolicy(notice_policy)
        self._terms_notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._terms_notice.setTextFormat(Qt.TextFormat.RichText)
        self._terms_notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._terms_notice.setOpenExternalLinks(False)
        terms_link = (
            f'<a href="terms" style="color: {feature_color("dialog_footnote", dark)};">'
            f'{escape(translate("Terms of Service"))}</a>'
        )
        self._terms_notice.setText(translate(
            "By clicking {action}, you agree to the {terms}.",
            action=escape(translate("Get started")),
            terms=terms_link,
        ))
        self._terms_notice.linkActivated.connect(self._open_terms)
        footer.addWidget(self._terms_notice, 0, 0, 1, 3)
        card_layout.addLayout(footer)
        back_icon, icon_size = _tour_chevron(self, theme.text, back=True)
        self.cancel.setIcon(back_icon)
        self.cancel.setIconSize(icon_size)
        self.confirm.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self._continue_icon, icon_size = _tour_chevron(self, feature_color("dialog_action_text", dark))
        self.confirm.setIconSize(icon_size)
        self._body_height = min(round(self.width() * 2 / 3) + 104, max(100, available_size.height() - 96))
        art_height = max(1, self._body_height - 104)
        self._welcome_art = _OnboardingVideo("Munshi_Launch_Synced_GIF.mp4", art_height)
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
            QLabel#tourTermsNotice {{ color: {feature_color("dialog_footnote", dark)}; }}
            {keycap_style("QLabel[tourKey=true]", dark=dark)}
            QLabel[tourActivationKey=true] {{ border-color: {feature_color("dialog_action_background", dark)}; }}
        """)

        self._pages = QStackedWidget()
        for page in (
            self._welcome_page(theme.text),
            self._access_page(theme.text, approval_mode),
            self._shortcut_page(activation_hotkey),
        ):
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
        self.close_button.raise_()

        self.cancel.clicked.disconnect()
        self.cancel.clicked.connect(lambda: self._show_page(self._pages.currentIndex() - 1))
        self.confirm.clicked.connect(self._advance)
        self._show_page(0)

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
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.fillPath(_continuous_rect(bounds, DIALOG.compact_radius), self._surface_color())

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
            "Ask a question, find something on your screen, or get a task done. Just type or speak.",
            centered=True, supporting=True,
        ))
        layout.addStretch()
        return page

    def _access_page(self, foreground, approval_mode):
        page, layout = self._page()
        layout.setContentsMargins(SPACING.standard, DIALOG.compact_close_height, SPACING.standard, SPACING.standard)
        layout.addWidget(self._label("How Munshi accesses your PC", heading=True))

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
            "monitor", "Screen access",
            "For screen tasks, Munshi can send a screenshot or screen text to your selected AI provider. "
            "Use Select screen area to narrow what it sees.",
        )
        add_permission(
            "shield-check", "Desktop actions",
            "Munshi can click and type for you. Your current setting asks for approval."
            if approval_mode == "ask" else
            "Munshi can click and type for you. Full access is on. You can change this in Settings.",
        )
        microphone = add_permission(
            "microphone", "Microphone",
            "Voice is optional. Windows controls microphone access. Your transcription provider processes your speech.",
        )
        microphone_settings = self._make_action_button(translate("Windows microphone settings"))
        microphone_settings.setObjectName("tourMicrophoneSettings")
        microphone_settings.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("ms-settings:privacy-microphone"))
        )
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
        self._pages.setCurrentIndex(index)
        self.cancel.setVisible(index > 0)
        last_page = index == self._pages.count() - 1
        self._terms_notice.setVisible(last_page)
        self.confirm.setText(translate("Get started" if last_page else "Next"))
        self.confirm.setIcon(QIcon() if last_page else self._continue_icon)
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

    def _open_terms(self, link):
        if link != "terms":
            return
        content = CompactDialogContent(
            translate("Terms of Service"), "", dark=self.dark, icon=None,
            confirm_text=translate("Close"),
        )
        content.findChild(QLabel, "compactDetail").hide()
        reader = QTextBrowser()
        reader.setAccessibleName(translate("Terms of Service"))
        reader.setOpenExternalLinks(True)
        reader.setMarkdown((_ONBOARDING_ASSETS / "TERMS.md").read_text(encoding="utf-8"))
        reader.setMinimumHeight(min(content.fontMetrics().height() * 20, self.height() // 2))
        content.layout().insertWidget(content.layout().count() - 2, reader)
        dialog = CompactTrayDialog(content, self.window(), centered=True, live_backdrop=False)
        if self._shortcut_art is not None:
            self._shortcut_art.player.pause()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            if self._shortcut_art is not None:
                self._shortcut_art.player.play()
            self._terms_notice.setFocus(Qt.FocusReason.OtherFocusReason)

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
    dialog = CompactTrayDialog(tour, initial_focus=tour.confirm, centered=True, live_backdrop=False)
    dialog.layout().setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
    quit_on_close = application.quitOnLastWindowClosed()
    application.setQuitOnLastWindowClosed(False)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        application.setQuitOnLastWindowClosed(quit_on_close)
        dialog.deleteLater()
