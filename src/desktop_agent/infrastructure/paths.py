"""Application data paths for local, non-secret state."""

import os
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
    """Store diagnostics next to local user data unless explicitly overridden."""
    configured_path = os.environ.get("MUNSHI_DIAGNOSTICS_DIR")
    if configured_path:
        return Path(configured_path).expanduser().resolve()
    return settings_file_path().parent / "diagnostics"
