"""Confirmation before enabling automatic desktop actions."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.modal_overlay import ModalSurface, show_modal
from desktop_agent.ui.theme import feature_color


def confirm_full_access(parent) -> bool:
    """Show the effects of Full access and return explicit confirmation."""
    dark = getattr(parent, "_dark", parent.palette().color(QPalette.ColorRole.Window).lightness() < 128)
    background, panel, text, muted = (
        feature_color(name, dark)
        for name in ("modal_background", "modal_panel", "modal_text", "modal_muted")
    )
    dialog = ModalSurface(background)
    dialog.setObjectName("fullAccessDialog")
    dialog.setWindowTitle(translate("Turn on Full access?"))
    dialog.setMinimumWidth(DIALOG.minimum_width)
    dialog.setStyleSheet(f"""
        QLabel {{ color: {text}; background: transparent; font-weight: {TYPE.medium}; }}
        QLabel#fullAccessHeading {{ font-size: {TYPE.dialog_heading}px; font-weight: {TYPE.semibold}; }}
        QLabel#fullAccessMuted {{ color: {muted}; font-size: {TYPE.body}px; }}
        QLabel#fullAccessItemTitle {{ font-size: {TYPE.body}px; font-weight: {TYPE.semibold}; }}
        QWidget#fullAccessPanel {{ background: {panel}; border-radius: {CORNERS.panel}px; }}
        QPushButton {{ border: 1px solid transparent; border-radius: {CORNERS.squircle}px;
            padding: {DIALOG.button_vertical}px {DIALOG.button_horizontal}px; font-weight: {TYPE.semibold}; color: {text}; background: {panel}; }}
        QPushButton#confirmFullAccess {{ color: {feature_color("modal_confirm_text", dark)};
            background: {feature_color("modal_confirm_background", dark)}; font-weight: {TYPE.semibold}; }}
        QPushButton:hover:enabled {{ background: {feature_color("modal_button_hover", dark)}; }}
        QPushButton#confirmFullAccess:hover:enabled {{ color: {feature_color("modal_confirm_text", dark)}; background: {feature_color("modal_confirm_hover", dark)}; }}
    """)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(*([DIALOG.outer_padding] * 4))
    layout.setSpacing(DIALOG.gap)
    heading = QLabel(translate("Turn on Full access?"))
    heading.setObjectName("fullAccessHeading")
    layout.addWidget(heading)
    intro = QLabel(translate("Munshi can perform desktop actions without asking for approval. This can include:"))
    intro.setObjectName("fullAccessMuted")
    intro.setWordWrap(True)
    layout.addWidget(intro)
    panel = QWidget()
    panel.setObjectName("fullAccessPanel")
    items = QVBoxLayout(panel)
    items.setContentsMargins(DIALOG.panel_horizontal, DIALOG.panel_vertical, DIALOG.panel_horizontal, DIALOG.panel_vertical)
    items.setSpacing(DIALOG.gap)
    for icon_name, title, detail in (
        ("cursor", "Desktop controls", "Click, type, open apps and change settings."),
        ("folder-open", "Files and websites", "Interact with files and websites through desktop apps."),
    ):
        title_label = QLabel(translate(title))
        title_label.setObjectName("fullAccessItemTitle")
        detail_label = QLabel(translate(detail))
        detail_label.setObjectName("fullAccessMuted")
        detail_label.setWordWrap(True)
        row = QHBoxLayout()
        row.setSpacing(DIALOG.icon_gap)
        icon = QLabel()
        icon.setFixedSize(DIALOG.icon_size, DIALOG.icon_size)
        icon.setPixmap(lucide_icon(icon_name, text, size=DIALOG.icon_size).pixmap(DIALOG.icon_size, DIALOG.icon_size))
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        labels = QVBoxLayout()
        labels.setSpacing(SPACING.related)
        labels.addWidget(title_label)
        labels.addWidget(detail_label)
        row.addLayout(labels, 1)
        items.addLayout(row)
    layout.addWidget(panel)
    note = QLabel(translate("Actions may change or expose data. You can switch back to Ask for approval at any time."))
    note.setObjectName("fullAccessMuted")
    note.setWordWrap(True)
    layout.addWidget(note)
    actions = QHBoxLayout()
    actions.addStretch()
    cancel = QPushButton(translate("Cancel"))
    cancel.setDefault(True)
    confirm = QPushButton(translate("Confirm"))
    confirm.setObjectName("confirmFullAccess")
    actions.addWidget(cancel)
    actions.addWidget(confirm)
    layout.addLayout(actions)
    return show_modal(parent, dialog, cancel, confirm)
