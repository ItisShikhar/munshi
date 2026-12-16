"""Optional local development keys, without changing secure key storage."""

import sys
from pathlib import Path

from desktop_agent.domain.providers import Provider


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
        path = self._env_path or Path(__file__).resolve().parents[3] / ".env"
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
