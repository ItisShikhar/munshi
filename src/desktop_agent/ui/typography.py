"""Shared typography and bundled multilingual font registration."""

import logging
import sys
from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

_FONT_DIRECTORY = Path(__file__).resolve().parent.parent / "assets" / "fonts"
_BUNDLED_FONTS = {
    "latin": ("NotoSans.ttf", "Noto Sans"),
    "hi": ("NotoSansDevanagari.ttf", "Noto Sans Devanagari"),
    "ja": ("NotoSansJP.ttf", "Noto Sans JP"),
    "ko": ("NotoSansKR.ttf", "Noto Sans KR"),
}
_registered_families = set()


def _bundled_family(language: str) -> str | None:
    filename, family = _BUNDLED_FONTS[language]
    if family not in _registered_families:
        font_id = QFontDatabase.addApplicationFont(str(_FONT_DIRECTORY / filename))
        if font_id < 0 or family not in QFontDatabase.applicationFontFamilies(font_id):
            logging.getLogger(__name__).warning("Could not load bundled font %s", filename)
            return None
        _registered_families.add(family)
    return family


def medium_ui_font(font: QFont) -> QFont:
    """Use a real Medium face for the selected interface language."""
    from desktop_agent.i18n import current_language

    base = QFont(font)
    base.setWeight(QFont.Weight.Medium)
    language = current_language()
    if language in {"hi", "ja", "ko"}:
        family = _bundled_family(language)
    elif sys.platform == "win32" and QFontDatabase.hasFamily("Segoe UI Variable"):
        family = "Segoe UI Variable"
    else:
        family = _bundled_family("latin")
    if family:
        base.setFamily(family)
        axis = QFont.Tag.fromString("wght")
        if family == "Segoe UI Variable":
            base.setVariableAxis(axis, QFont.Weight.Medium.value)
        else:
            # Noto provides named weights; leave the axis free so headings can
            # still use semibold or bold independently of the base font.
            base.unsetVariableAxis(axis)
    return base
