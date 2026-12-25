"""Secure first-run setup for a request waiting for provider credentials."""

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from desktop_agent.application.errors import SettingsError
from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.motion import QUICK_INPUT_CONFIRMATION_MS
from desktop_agent.ui.modal_overlay import ModalOverlay, ModalSurface
from desktop_agent.ui.quick_input import QuickInputPanel
from desktop_agent.ui.tertiary_button import TertiaryButton
from desktop_agent.ui.theme import feature_color, theme_for


def prompt_for_request_keys(window, settings, providers, *, voice: bool, floating: bool, quick_input=None) -> bool:
    dark = window._dark
    theme = theme_for(dark)
    attached = floating and quick_input is not None
    inline_save = attached and len(providers) == 1
    surface = QuickInputPanel() if attached else ModalSurface(feature_color("modal_background", dark))
    if not attached:
        surface.setMinimumWidth(DIALOG.minimum_width)
    field_padding = SPACING.related if attached else SPACING.compact
    field_background = feature_color("quick_input_key_field", dark) if attached else theme.field
    surface.setStyleSheet(f"""
        QLabel {{ color: {theme.text}; background: transparent; font-size: {TYPE.body}px; }}
        QLabel#keyPromptTitle {{ font-size: {TYPE.dialog_heading}px; font-weight: {TYPE.dialog_heading_weight}; }}
        QLabel#keyPromptDetail {{ color: {theme.muted}; }}
        QLineEdit {{ color: {theme.text}; background: {field_background}; border: 1px solid {theme.composer_border};
            border-radius: {CORNERS.window}px; padding: {field_padding}px; }}
        QLineEdit:focus {{ border: 1px solid {theme.switch_focus}; }}
        QPushButton {{ color: {theme.text}; background: {theme.field}; border: 1px solid transparent;
            border-radius: {CORNERS.squircle}px; padding: {DIALOG.button_vertical}px {DIALOG.button_horizontal}px; }}
        QPushButton:hover:enabled {{ background: {theme.hover}; }}
        QPushButton#continueRequest {{ font-weight: {TYPE.semibold}; background: {theme.dropdown_selected}; }}
        QPushButton#continueRequest:hover:enabled {{ background: {theme.sidebar_selected}; color: {theme.sidebar}; }}
        QPushButton:disabled {{ color: {theme.muted}; }}
    """)
    layout = QVBoxLayout(surface)
    padding = SPACING.related if attached else DIALOG.outer_padding
    layout.setContentsMargins(*([padding] * 4))
    layout.setSpacing(SPACING.related if attached else DIALOG.gap)
    title = translate("Add an API key") if len(providers) == 1 else translate("Add API keys")
    if not attached:
        heading = QLabel(title)
        heading.setObjectName("keyPromptTitle")
        layout.addWidget(heading)
        detail = QLabel(translate(
            "Once saved, Munshi will start listening." if voice else "Once saved, Munshi will send your message."
        ))
        detail.setObjectName("keyPromptDetail")
        detail.setWordWrap(True)
        layout.addWidget(detail)

    fields = {}
    row = QHBoxLayout()
    row.setSpacing(SPACING.related)
    for provider in providers:
        label_text = translate("{provider} API key", provider=provider.display_name)
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setAccessibleName(label_text)
        field.setPlaceholderText(label_text if attached else translate("Enter API key"))
        if attached:
            field.setMinimumHeight(SPACING.quick_input_button)
        else:
            label = QLabel(label_text)
            label.setBuddy(field)
            layout.addWidget(label)
        if inline_save:
            row.addWidget(field, 1)
        else:
            layout.addWidget(field)
        fields[provider] = field

    status = QLabel(translate("Keys are saved in Windows Credential Manager."))
    status.setObjectName("keyPromptDetail")
    status.setWordWrap(True)
    if attached:
        save = TertiaryButton(translate("Save"), dark=dark, icon_name="check", icon_y_offset=1)
        save.setFixedHeight(SPACING.quick_input_button)
        window._tooltip_controller.register(save, translate("Save and continue"))
        status.hide()
        if not inline_save:
            row.addStretch()
        layout.addLayout(row)
        layout.addWidget(status)
    else:
        cancel = QPushButton(translate("Cancel"))
        save = QPushButton(translate("Save and continue"))
        save.setObjectName("continueRequest")
        row.addStretch()
        layout.addWidget(status)
        layout.addLayout(row)
    save.setEnabled(False)
    if not attached:
        row.addWidget(cancel)
    row.addWidget(save)

    first_field = next(iter(fields.values()))
    if attached:
        def accept():
            surface.finished.emit(True)

        def present():
            return quick_input.exec_panel(surface, initial_focus=first_field)
    elif not floating and window.isVisible() and not window.isMinimized():
        modal = ModalOverlay(window, surface, initial_focus=first_field)
        present = modal.exec
        def accept():
            modal.done(True)

        def reject():
            modal.done(False)
    else:
        modal = QDialog(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        modal.setWindowTitle(title)
        modal.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        container = QVBoxLayout(modal)
        container.setContentsMargins(0, 0, 0, 0)
        container.addWidget(surface)
        modal.adjustSize()
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            modal.move(screen.availableGeometry().center() - QPoint(modal.width() // 2, modal.height() // 2))
        first_field.setFocus()
        accept, reject, present = modal.accept, modal.reject, modal.exec

    def update_save_button() -> None:
        save.setEnabled(all(field.text().strip() for field in fields.values()))

    def save_keys() -> None:
        if not save.isEnabled():
            return
        try:
            for provider, field in fields.items():
                settings.save_api_key(provider, field.text())
        except SettingsError:
            status.setText(translate("Could not save the API key. Check Windows Credential Manager and try again."))
            status.show()
            return
        for field in fields.values():
            field.clear()
        if not attached:
            accept()
            return
        surface.dismiss_result = True
        for field in fields.values():
            field.hide()
        save.hide()
        status.setAccessibleName(translate("API key saved"))
        status.setMinimumHeight(SPACING.quick_input_button)
        status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status.setPixmap(lucide_icon("check", theme.text).pixmap(18, 18))
        status.show()
        QTimer.singleShot(QUICK_INPUT_CONFIRMATION_MS, surface, accept)

    for field in fields.values():
        field.textChanged.connect(update_save_button)
        field.returnPressed.connect(save_keys)
    if not attached:
        cancel.clicked.connect(reject)
    save.clicked.connect(save_keys)
    result = bool(present())
    if not attached and isinstance(modal, QDialog):
        for field in fields.values():
            field.clear()
        modal.deleteLater()
    return result
