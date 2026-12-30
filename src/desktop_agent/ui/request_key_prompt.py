"""Credential setup that resumes the request after a successful save."""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from desktop_agent.application.errors import SettingsError
from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import CompactDialogContent, dialog_host, present_dialog
from desktop_agent.ui.design_tokens import CORNERS, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.motion import QUICK_INPUT_CONFIRMATION_MS
from desktop_agent.ui.quick_input import QuickInputPanel
from desktop_agent.ui.tertiary_button import TertiaryButton
from desktop_agent.ui.theme import feature_color


def prompt_for_request_keys(
    window, settings, providers, *, voice: bool, floating: bool, quick_input=None, keep_bar_open: bool = False,
) -> bool:
    host = dialog_host(window)
    dark = getattr(host, "_dark", window._dark)
    app_visible = host is not None and host.isVisible() and not host.isMinimized()
    attached = floating and quick_input is not None and (keep_bar_open or not app_visible)
    inline_save = attached and len(providers) == 1
    title = translate("Add an API key") if len(providers) == 1 else translate("Add API keys")
    if attached:
        surface = QuickInputPanel()
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(*([SPACING.related] * 4))
        save = TertiaryButton(translate("Save"), dark=dark, icon_name="check", icon_y_offset=1)
        save.setStyleSheet(save.styleSheet() + f"QPushButton#tertiaryButton {{ font-weight: {TYPE.semibold}; }}")
        save.setFixedHeight(SPACING.quick_input_button)
        window._tooltip_controller.register(save, translate("Save and continue"))
    else:
        surface = CompactDialogContent(
            title, "", dark=dark, confirm_text=translate("Save"),
            cancel_text=translate("Cancel"), auto_accept=False,
        )
        surface.findChild(QLabel, "compactDetail").hide()
        layout = QVBoxLayout()
        surface.layout().insertLayout(2, layout)
        save = surface.confirm
    layout.setSpacing(SPACING.related)
    field_background = feature_color("quick_input_key_field", dark) if attached else feature_color("dialog_button", dark)
    surface.setStyleSheet(surface.styleSheet() + f"""
        QLabel {{ color: {feature_color('dialog_muted', dark)}; background: transparent;
            font-size: {TYPE.body}px; font-weight: {TYPE.medium}; }}
        QLineEdit {{ color: {feature_color('dialog_text', dark)}; background: {field_background};
            border: 1px solid {feature_color('dialog_border', dark)};
            border-radius: {CORNERS.window}px; padding: {SPACING.related}px; }}
        QLineEdit:focus {{ border-color: {feature_color('dialog_muted', dark)}; }}
        QPushButton:disabled {{ color: {feature_color('dialog_muted', dark)}; }}
    """)
    fields = {}
    row = QHBoxLayout()
    row.setSpacing(SPACING.related)
    for provider in providers:
        label = translate("{provider} API key", provider=provider.display_name)
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setAccessibleName(label)
        field.setPlaceholderText(label)
        field.setMinimumHeight(SPACING.quick_input_button)
        if inline_save:
            row.addWidget(field, 1)
        else:
            layout.addWidget(field)
        fields[provider] = field
    status = QLabel()
    status.setWordWrap(True)
    status.hide()
    layout.addWidget(status)
    if attached:
        if not inline_save:
            row.addStretch()
        row.addWidget(save)
        layout.addLayout(row)
    save.setEnabled(False)
    first_field = next(iter(fields.values()))

    def accept():
        surface.finished.emit(True)

    def save_keys():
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
        status.setPixmap(lucide_icon("check", feature_color("dialog_text", dark)).pixmap(18, 18))
        status.show()
        QTimer.singleShot(QUICK_INPUT_CONFIRMATION_MS, surface, accept)

    for field in fields.values():
        field.textChanged.connect(lambda: save.setEnabled(all(item.text().strip() for item in fields.values())))
        field.returnPressed.connect(save_keys)
    save.clicked.connect(save_keys)
    try:
        if attached:
            return bool(quick_input.exec_panel(surface, initial_focus=first_field, hide_on_accept=not keep_bar_open))
        return bool(present_dialog(window, surface, initial_focus=first_field))
    finally:
        for field in fields.values():
            field.clear()
