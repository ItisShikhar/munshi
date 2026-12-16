"""Application data paths for local, non-secret state."""

import os
import sys
from pathlib import Path


def settings_file_path() -> Path:
    """Return the per-user settings path without creating it."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data)
    elif os.name == "nt":
        base = Path.home() / "AppData" / "Local"
    else:
        base = Path.home() / ".local" / "share"
    return base / "munshi" / "settings.json"


def conversation_history_path() -> Path:
    """Keep conversations with the user's local application data."""
    return settings_file_path().parent / "conversations.sqlite3"


def diagnostics_root_path() -> Path:
    """Return the ignored, repository-local folder used for development artifacts."""
    configured_path = os.environ.get("MUNSHI_DIAGNOSTICS_DIR")
    if configured_path:
        return Path(configured_path).expanduser().resolve()
    if getattr(sys, "frozen", False):
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "munshi" / "diagnostics"
    repository_root = Path(__file__).resolve().parents[3]
    return repository_root / "temp" / "diagnostics"
