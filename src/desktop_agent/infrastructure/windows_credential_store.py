"""Windows Credential Locker adapter that refuses insecure Keyring backends."""

import importlib
import os

import keyring

from desktop_agent.application.errors import SecureStorageUnavailable
from desktop_agent.domain.providers import Provider


class WindowsCredentialStore:
    """Store provider credentials through Keyring's Windows Vault backend only."""

    _SERVICE_NAME = "Munshi Desktop Assistant"

    def _ensure_secure_backend(self) -> None:
        if os.name != "nt":
            raise SecureStorageUnavailable(
                "Secure provider-key storage is available only on Windows in this release."
            )
        try:
            windows_backend = importlib.import_module("keyring.backends.Windows")
            expected_backend_type = windows_backend.WinVaultKeyring
            active_backend = keyring.get_keyring()
        except Exception as exc:
            raise SecureStorageUnavailable(
                "The Windows credential-store backend is unavailable."
            ) from exc
        if not isinstance(active_backend, expected_backend_type):
            raise SecureStorageUnavailable(
                "Munshi refused to use a non-Windows or insecure credential backend."
            )

    def get(self, provider: Provider) -> str | None:
        """Return a key from Windows Credential Locker, if one is saved."""
        self._ensure_secure_backend()
        try:
            return keyring.get_password(self._SERVICE_NAME, provider.value)
        except Exception as exc:
            raise SecureStorageUnavailable("Munshi could not read the saved provider key.") from exc

    def set(self, provider: Provider, secret: str) -> None:
        """Save a provider key in Windows Credential Locker."""
        self._ensure_secure_backend()
        try:
            keyring.set_password(self._SERVICE_NAME, provider.value, secret)
        except Exception as exc:
            raise SecureStorageUnavailable(
                "Munshi could not save the provider key securely."
            ) from exc

    def delete(self, provider: Provider) -> None:
        """Remove a provider key from Windows Credential Locker."""
        self._ensure_secure_backend()
        try:
            if keyring.get_password(self._SERVICE_NAME, provider.value) is not None:
                keyring.delete_password(self._SERVICE_NAME, provider.value)
        except Exception as exc:
            raise SecureStorageUnavailable(
                "Munshi could not delete the saved provider key."
            ) from exc
