"""Settings use cases. This layer coordinates policy without knowing UI details."""

import logging
from dataclasses import dataclass

from desktop_agent.application.errors import SettingsError
from desktop_agent.application.ports import ModelConnectionTester, SecretStore, SettingsRepository
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.settings import AppSettings

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConnectionCheck:
    """A deliberately redacted result for a user-requested provider check."""

    succeeded: bool
    message: str


class SettingsService:
    """Coordinate preference persistence and secure API-key operations."""

    def __init__(
        self,
        repository: SettingsRepository,
        secret_store: SecretStore,
        connection_tester: ModelConnectionTester,
        runtime_secret_store: SecretStore | None = None,
        *,
        preview_required_providers: tuple[Provider, ...] = (),
    ) -> None:
        self._repository = repository
        self._secret_store = secret_store
        self._runtime_secret_store = runtime_secret_store or secret_store
        self._connection_tester = connection_tester
        self._preview_required_providers = preview_required_providers

    def load(self) -> AppSettings:
        """Load non-secret preferences."""
        return self._repository.load()

    def save(self, settings: AppSettings) -> None:
        """Persist non-secret preferences."""
        validated = AppSettings.model_validate(settings.model_dump())
        self._repository.save(validated)

    def save_configuration(
        self,
        settings: AppSettings,
        provider: Provider,
        api_key: str | None,
    ) -> None:
        """Save preferences and an optional new key, rolling the key back on failure."""
        validated = AppSettings.model_validate(settings.model_dump())
        cleaned_key = api_key.strip() if api_key and api_key.strip() else None
        previous_key = self._secret_store.get(provider) if cleaned_key else None
        if cleaned_key:
            self._secret_store.set(provider, cleaned_key)
        try:
            self._repository.save(validated)
        except Exception:
            if cleaned_key:
                try:
                    if previous_key is None:
                        self._secret_store.delete(provider)
                    else:
                        self._secret_store.set(provider, previous_key)
                except SettingsError:
                    raise SettingsError(
                        "Settings could not be saved, and the provider key could not be "
                        "restored. Check the saved key before continuing."
                    ) from None
            raise

    def missing_request_keys(self, *, voice: bool) -> tuple[Provider, ...]:
        if self._preview_required_providers:
            return tuple(
                provider for provider in self._preview_required_providers
                if not self._runtime_secret_store.get(provider)
            )
        settings = self.load()
        providers = [settings.selected_provider]
        if voice and settings.transcription_provider and settings.transcription_provider != settings.selected_provider:
            providers.append(settings.transcription_provider)
        return tuple(provider for provider in providers if not self._runtime_secret_store.get(provider))

    def has_api_key(self, provider: Provider) -> bool:
        """Report whether a provider key exists without returning its value."""
        return self._secret_store.get(provider) is not None

    def api_key_prefix(self, provider: Provider) -> str | None:
        """Expose only the first four characters for a masked settings placeholder."""
        key = self._runtime_secret_store.get(provider)
        return key[:4] if key else None

    def save_api_key(self, provider: Provider, api_key: str) -> None:
        """Store a non-empty key in the operating system's credential store."""
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise SettingsError("Enter an API key before saving it.")
        self._secret_store.set(provider, cleaned_key)

    def delete_api_key(self, provider: Provider) -> None:
        """Delete a provider key from secure storage."""
        self._secret_store.delete(provider)

    def test_connection(
        self, provider: Provider, model_id: str, api_key: str | None = None
    ) -> ConnectionCheck:
        """Make one explicit, small provider request without screen or audio data."""
        normalized_model = model_id.strip()
        if not normalized_model:
            return ConnectionCheck(False, "Enter a model identifier first.")

        try:
            key = api_key.strip() if api_key and api_key.strip() else None
            key = key or self._runtime_secret_store.get(provider)
            if key is None:
                return ConnectionCheck(False, "Save an API key or enter one for this check.")
            self._connection_tester.check(provider, normalized_model, key)
        except SettingsError:
            return ConnectionCheck(False, "Secure credential storage is unavailable.")
        except Exception as exc:  # Provider SDK exceptions may include request details.
            logger.warning(
                "Provider connection check failed",
                extra={"provider": provider.value, "error_type": type(exc).__name__},
            )
            return ConnectionCheck(
                False,
                "The provider check failed. Review the provider, model, key, and network connection.",
            )

        return ConnectionCheck(True, "Connection succeeded.")
