"""JSON-backed localization service for all user-visible application text.

Locale catalogs use English source text as keys. Add a ``<language>.json`` file to
``locales`` to translate text without changing behavior or internal identifiers.
"""

from __future__ import annotations

import json
import locale
import os
import re
import string
from functools import lru_cache
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QTranslator

_SOURCE_PRODUCT_NAME = "Munshi"
PRODUCT_NAME = (
    os.environ.get("MUNSHI_PRODUCT_NAME", _SOURCE_PRODUCT_NAME).strip() or _SOURCE_PRODUCT_NAME
)
_CATALOG_DIRECTORY = Path(__file__).with_name("locales")


def user_catalog_directory() -> Path:
    from desktop_agent.infrastructure.paths import settings_file_path

    return settings_file_path().parent / "translations"


@lru_cache(maxsize=1)
def available_languages() -> tuple[tuple[str, str], ...]:
    """Discover languages and their native display names from JSON catalogs."""
    entries = {}
    for path in (*_CATALOG_DIRECTORY.glob("*.json"), *user_catalog_directory().glob("*.json")):
        if not re.fullmatch(r"[a-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*", path.stem):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            entries[path.stem] = str(
                payload.get("__language_name__", entries.get(path.stem, path.stem))
            )
    return (
        ("system", "System"),
        *sorted(entries.items(), key=lambda item: (item[0] != "en", item[0])),
    )


_selected_language = "system"
_qt_translator = None


class JsonCatalogTranslator(QTranslator):
    """Qt translator backed by editable JSON resources."""

    def isEmpty(self):
        return False

    def translate(self, context, source_text, disambiguation=None, n=-1):
        del disambiguation, n
        if context != "Munshi":
            return None
        return _load_catalog(current_language()).get(source_text)


def install_translation(application: QCoreApplication) -> None:
    global _qt_translator
    if _qt_translator is None:
        _qt_translator = JsonCatalogTranslator()
    application.installTranslator(_qt_translator)


def set_language(language: str) -> None:
    global _selected_language
    _selected_language = language if language in dict(available_languages()) else "system"


def _language_code(value: str | None) -> str:
    """Normalize locale names such as ``en_US.UTF-8`` to a catalog key."""
    if not value:
        return "en"
    return value.replace("-", "_").split(".", 1)[0].split("_", 1)[0].lower()


@lru_cache(maxsize=16)
def _load_catalog(language: str) -> dict[str, str]:
    result = {}
    english = _load_catalog("en") if language != "en" else {}
    for directory in (_CATALOG_DIRECTORY, user_catalog_directory()):
        try:
            payload: Any = json.loads(
                (directory / f"{language}.json").read_text(encoding="utf-8-sig")
            )
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
                continue
            if language != "en" and key != "__language_name__":
                try:
                    def placeholders(text):
                        return {
                                            name for _, name, _, _ in string.Formatter().parse(text) if name is not None
                                        }
                    if placeholders(value) != placeholders(english.get(key, key)):
                        continue
                except ValueError:
                    continue
            result[key] = value
    return result


def reload_catalogs() -> None:
    """Load newly added or edited translation files without restarting."""
    _load_catalog.cache_clear()
    available_languages.cache_clear()


def current_language() -> str:
    """Return the explicitly selected or operating-system language code."""
    if _selected_language != "system":
        return _selected_language
    configured = os.environ.get("MUNSHI_LANGUAGE")
    if configured:
        return _language_code(configured)
    try:
        system_locale = locale.getlocale()[0]
    except (ValueError, TypeError):
        system_locale = None
    return _language_code(system_locale)


def source_key(text: str) -> str:
    """Recover the source key from text rendered in a supported language."""
    clean = text.replace("&&", "&")
    for language in (
        current_language(),
        "en",
        *(code for code, _ in available_languages() if code != "system"),
    ):
        catalog = _load_catalog(language)
        if clean in catalog:
            return clean
        for key, value in catalog.items():
            if value == clean:
                return key
    return clean


def translate(message_id: str, /, **values: object) -> str:
    """Translate an ID or English source phrase, falling back to its source text."""
    language = current_language()
    source_message = message_id
    for name in {_SOURCE_PRODUCT_NAME, PRODUCT_NAME}:
        source_message = re.sub(
            rf"\b{re.escape(name)}\b",
            "{product_name}",
            source_message,
        )
    message = _load_catalog(language).get(message_id)
    if QCoreApplication.instance() is not None and _qt_translator is not None:
        qt_message = QCoreApplication.translate("Munshi", message_id)
        if qt_message and qt_message != message_id:
            message = qt_message
    if message is None:
        message = _load_catalog(language).get(source_message)
    if message is None:
        message = _load_catalog("en").get(
            message_id,
            _load_catalog("en").get(source_message, source_message),
        )
    format_values = {"product_name": PRODUCT_NAME, **values}
    try:
        return message.format_map(format_values)
    except (KeyError, ValueError):
        fallback = _load_catalog("en").get(message_id, source_message)
        try:
            return fallback.format_map(format_values)
        except (KeyError, ValueError):
            return fallback
