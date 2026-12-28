"""First launch tour using Munshi's shared compact dialog styles."""

from html import escape
from math import pi, sin
from pathlib import Path

from PySide6.QtCore import QAbstractAnimation, QMargins, QPointF, QRectF, QSizeF, Qt, QUrl, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QPainter, QPen, QTextCharFormat, QTextCursor
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView,
    QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton,
    QScrollArea, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import CompactDialogContent, CompactTrayDialog, present_dialog
from desktop_agent.ui.design_tokens import CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon, lucide_renderer
from desktop_agent.ui.keycap import keycap_style
from desktop_agent.ui.motion import reduce_motion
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

    # The Lucide caret occupies 8 of the 24 units in its viewbox.
    _chevron_width = DIALOG.compact_icon * 8 / 24

    def __init__(self, text, dark):
        super().__init__(text)
        self.setProperty("tourAction", True)
        self._dark = dark
        self._chevron = None
        self._chevron_trailing = True
        self._chevron_visible = False

    def set_chevron(self, color, *, trailing):
        self._chevron = lucide_renderer("caret-right", color, parent=self)
        self._chevron_trailing = trailing
        self.set_chevron_visible(True)

    def set_chevron_visible(self, visible):
        if visible != self._chevron_visible:
            self._chevron_visible = visible
            self.updateGeometry()
            self.update()

    def sizeHint(self):
        size = super().sizeHint()
        return size.grownBy(QMargins(0, 0, round(self._chevron_span()), 0))

    def _chevron_span(self):
        return self._chevron_width + SPACING.icon_gap if self._chevron_visible else 0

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
            icon_span = self._chevron_span()
            left = (self.width() - ink.width() - icon_span) / 2
            text_left = left if self._chevron_trailing else left + icon_span
            baseline = (self.height() + metrics.ascent() - metrics.descent()) / 2
            painter.drawText(QPointF(text_left - ink.left(), baseline), self.text())
            if self._chevron_visible:
                icon_left = left + ink.width() + SPACING.icon_gap if self._chevron_trailing else left
                center = icon_left + self._chevron_width / 2
                extent = DIALOG.compact_icon
                if not self._chevron_trailing:
                    painter.translate(2 * center, 0)
                    painter.scale(-1, 1)
                self._chevron.render(painter, QRectF(
                    center - extent / 2, (self.height() - extent) / 2, extent, extent,
                ))


class _TermsReaderSurface(QWidget):
    """Paint the reader's frame independently of its transparent viewport."""

    def __init__(self, dark):
        super().__init__()
        self._theme = theme_for(dark)
        self._link_color = QColor(feature_color("dialog_document_link", dark))
        self.reader = QTextBrowser()
        self.reader.setFrameShape(QFrame.Shape.NoFrame)
        text_color = feature_color("dialog_text", dark)
        self.reader.setStyleSheet(f"QTextBrowser {{ background: transparent; border: 0; color: {text_color}; }}")
        self.reader.viewport().setAutoFillBackground(False)
        self.reader.document().setDocumentMargin(0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*([SPACING.medium] * 4))
        layout.addWidget(self.reader)

    def set_markdown(self, markdown):
        self.reader.setMarkdown(markdown)
        document = self.reader.document()
        anchors = []
        block = document.begin()
        while block.isValid():
            fragments = block.begin()
            while not fragments.atEnd():
                fragment = fragments.fragment()
                if fragment.charFormat().isAnchor():
                    anchors.append((fragment.position(), fragment.length()))
                fragments += 1
            block = block.next()

        link_style = QTextCharFormat()
        link_style.setForeground(self._link_color)
        link_style.setFontUnderline(True)
        cursor = QTextCursor(document)
        for start, length in anchors:
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(link_style)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(self._theme.field))
            painter.setPen(QPen(QColor(self._theme.panel_border), DIALOG.compact_border))
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.drawPath(_continuous_rect(bounds, CORNERS.settings_button))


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
        self.cancel.set_chevron(theme.text, trailing=False)
        self.confirm.set_chevron(feature_color("dialog_action_text", dark), trailing=True)
        body_height_limit = max(100, available_size.height() - 96)
        self._body_height = min(round(self.width() * 2 / 3) + 104, body_height_limit)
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
        self._pages.setCurrentIndex(index)
        self.cancel.setVisible(index > 0)
        last_page = index == self._pages.count() - 1
        self._terms_notice.setVisible(last_page)
        self.confirm.setText(translate("Get started" if last_page else "Next"))
        self.confirm.set_chevron_visible(not last_page)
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
        content.setFixedWidth(min(DIALOG.minimum_width, max(1, self.width() - 2 * SPACING.standard)))
        content.findChild(QLabel, "compactDetail").hide()
        surface = _TermsReaderSurface(self.dark)
        reader = surface.reader
        reader.setAccessibleName(translate("Terms of Service"))
        reader.setOpenExternalLinks(True)
        surface.set_markdown((_ONBOARDING_ASSETS / "TERMS.md").read_text(encoding="utf-8"))
        surface.setFixedHeight(self.height() * 3 // 5)
        content.layout().insertWidget(content.layout().count() - 2, surface)
        if self._shortcut_art is not None:
            self._shortcut_art.player.pause()
        try:
            present_dialog(self, content, initial_focus=reader, corner_radius=DIALOG.compact_radius)
        finally:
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
