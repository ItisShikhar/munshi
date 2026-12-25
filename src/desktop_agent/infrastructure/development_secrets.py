"""Optional local development keys, without changing secure key storage."""

import os
import sys
from pathlib import Path

from desktop_agent.domain.providers import Provider


_SOURCE_ENV = Path(__file__).resolve().parents[3] / ".env"


def key_preview_mode() -> str:
    """Read the preview setting from the process or the source checkout's local .env."""
    flag = "MUNSHI_PREVIEW_MISSING_KEYS"
    if flag in os.environ:
        return os.environ[flag].strip().lower()
    if getattr(sys, "frozen", False) or not _SOURCE_ENV.is_file():
        return ""
    from dotenv import dotenv_values

    return (dotenv_values(_SOURCE_ENV, interpolate=False).get(flag) or "").strip().lower()


class DevelopmentSecretStore:
    """Prefer saved credentials; fall back to the source checkout's .env."""

    def __init__(self, secure_store, env_path: Path | None = None):
        self._secure_store = secure_store
        self._env_path = env_path

    def get(self, provider: Provider) -> str | None:
        saved = self._secure_store.get(provider)
        if saved:
            return saved
        if getattr(sys, "frozen", False):
            return None
        path = self._env_path or _SOURCE_ENV
        if not path.is_file():
            return None
        from dotenv import dotenv_values

        values = dotenv_values(path, interpolate=False)
        legacy_names = {
            Provider.OPENAI: "OPEN_AI_API_SECRET",
            Provider.OPENROUTER: "OPEN_ROUTER_API_SECRET",
        }
        for name in (f"{provider.value.upper()}_API_KEY", legacy_names.get(provider)):
            value = values.get(name) if name else None
            if value and value.strip():
                return value.strip()
        return None

    def set(self, provider: Provider, secret: str) -> None:
        self._secure_store.set(provider, secret)

    def delete(self, provider: Provider) -> None:
        self._secure_store.delete(provider)



class PreviewSecretStore:
    """Isolate credential setup previews from environment and saved keys."""

    def __init__(self) -> None:
        self._keys: dict[Provider, str] = {}

    def get(self, provider: Provider) -> str | None:
        return self._keys.get(provider)

    def set(self, provider: Provider, secret: str) -> None:
        self._keys[provider] = secret

    def delete(self, provider: Provider) -> None:
        self._keys.pop(provider, None)
