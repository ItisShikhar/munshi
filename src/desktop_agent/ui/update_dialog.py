"""Shared update presentation for the app and detached Windows installer."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QLabel, QProgressBar, QVBoxLayout, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import CompactDialogContent, CompactTrayDialog
from desktop_agent.ui.design_tokens import DIALOG, SPACING, TYPE
from desktop_agent.ui.installer_artwork import SetupArtwork
from desktop_agent.ui.theme import WELCOME_TOUR_ACRYLIC_ALPHA, feature_color, theme_for
from desktop_agent.ui.welcome_tour import _TourButton, _TourOutline, _tour_surface_path


class UpdateCard(CompactDialogContent):
    def __init__(self, *, dark):
        super().__init__(
            translate("Munshi update"), "", dark=dark, icon=None,
            confirm_text=translate("Download"), cancel_text=translate("Later"), auto_accept=False,
        )
        self.heading = self.findChild(QLabel, "compactTitle")
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.version = QLabel(self)
        self.version.setObjectName("updateVersion")
        self.version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.version.setTextFormat(Qt.TextFormat.PlainText)
        self.version.hide()
        self.detail = self.findChild(QLabel, "compactDetail")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail.setContentsMargins(0, 0, 0, 0)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.setStyleSheet(self.styleSheet() + f"""
            QLabel#compactTitle {{ font-size: {TYPE.dialog_heading}px; }}
            QLabel#updateVersion {{
                color: {feature_color("dialog_muted", dark)};
                font-size: {TYPE.metadata}px;
            }}
        """)

        card_layout = self.layout()
        header = card_layout.takeAt(0).layout()
        header.setContentsMargins(0, 0, 0, 0)
        card_layout.takeAt(0)  # Detail
        card_layout.takeAt(0)  # Action spacer
        actions = card_layout.takeAt(0).layout()
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        self.artwork = SetupArtwork(round(self.width() * 0.50))
        card_layout.addWidget(self.artwork)

        self.body_layout = QVBoxLayout()
        self.body_layout.setContentsMargins(*([SPACING.standard] * 4))
        self.body_layout.setSpacing(SPACING.standard)
        title_group = QVBoxLayout()
        title_group.setSpacing(SPACING.related)
        title_group.addLayout(header)
        title_group.addWidget(self.version)
        self.body_layout.addLayout(title_group)
        self.body_layout.addWidget(self.detail)
        self.progress = QProgressBar(self)
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.body_layout.addWidget(self.progress)
        actions.setContentsMargins(0, 0, 0, 0)
        self.action_row = QWidget()
        self.action_row.setLayout(actions)
        self.body_layout.addWidget(self.action_row)
        card_layout.addLayout(self.body_layout)

        self.close_button.set_idle_color(feature_color("dialog_muted", False))
        self.close_button.raise_()
        self._outline = _TourOutline(self)

    def set_version(self, version):
        self.version.setText(translate("New Version: {version}", version=version))
        self.version.show()

    def _make_action_button(self, text):
        return _TourButton(text, self.dark)

    def _surface_color(self):
        color = QColor(theme_for(self.dark).panel)
        if self.acrylic:
            color.setAlpha(WELCOME_TOUR_ACRYLIC_ALPHA)
        return color

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(_tour_surface_path(self.rect()), self._surface_color())


class UpdateDialog(CompactTrayDialog):
    busy = False

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)
