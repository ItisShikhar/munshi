"""Shared notice for an operation waiting on the active request."""

from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import show_compact_dialog


def show_busy_dialog(parent) -> None:
    show_compact_dialog(
        parent,
        translate("Munshi is busy"),
        translate("Finish or cancel the current request before closing."),
        dark=parent._dark,
        icon="clock",
    )
