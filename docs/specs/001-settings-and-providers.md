# Spec 001: Settings and model providers

**Status:** Implementation in progress  
**Related PRD:** Sections 6, 13, 14, and 17

## User outcome

Users can choose an LLM provider, enter their own API key, choose a model, and configure Munshi without editing files or exposing secrets.

## Requirements

### Settings UI

- **SET-001** Munshi exposes Settings from its launcher or system tray.
- **SET-002** Settings expose provider choices for OpenAI, Anthropic, and OpenRouter.
- **SET-003** The selected provider exposes a model identifier field. The UI may offer a known-model list, but users can enter a supported model ID.
- **SET-004** API-key entry is masked. A stored key is never rendered back into the field.
- **SET-005** Users can replace or delete a provider key and can explicitly request a connection check.
- **SET-006** Connection checks do not run automatically while opening Settings. They use a low-cost, non-destructive provider request and do not include screenshots or microphone content.
- **SET-007** Settings expose hotkey, activation sound, pointer animation, voice, debug mode, and workflow preferences.
- **SET-008** Settings identify when a provider/model combination does not support image input or tool calls needed by an enabled workflow.

### Secret storage

- **SEC-001** Provider API keys entered in settings are stored through a `SecretStore` interface backed on Windows by the user's Windows credential store. Source development runs may fall back to provider-specific keys in the ignored repository `.env` file when no saved key exists; packaged apps do not load `.env`.
- **SEC-002** If the secure backend is unavailable or fails, Munshi must fail closed. It must not silently write a key to a plain-text file.
- **SEC-003** Non-secret settings may be stored in an app-local configuration file. That file must not contain API keys, access tokens, or provider credentials.
- **SEC-004** Secrets must not appear in application logs, debug overlays, crash reports, prompts, telemetry, screenshots, or GitHub build artifacts.
- **SEC-005** The key is retrieved only when needed for the selected provider call and is discarded from application references when the call completes where practical.
- **SEC-006** “Delete key” removes it from the Windows credential store and resets the provider's connection state.

### Provider integration

- **PRO-001** Provider integrations are isolated behind a `ChatModelFactory` interface.
- **PRO-002** The first provider set is OpenAI, Anthropic, and OpenRouter. Provider support does not imply identical model capabilities.
- **PRO-003** Before an agent workflow begins, Munshi validates the selected model's declared image-input and tool-calling capabilities.
- **PRO-004** If the provider rejects a request, Munshi shows a short actionable error, logs only a redacted error category, and does not retry a non-idempotent desktop action.
- **PRO-005** Requests go directly from the app to the user-selected provider. Munshi does not proxy or store user keys in a Munshi service in the initial release.
- **PRO-006** Provider settings are versioned and validated on load. Invalid non-secret settings use safe defaults; invalid secrets are never overwritten by defaults.

## Acceptance criteria

- A user can add an OpenAI, Anthropic, or OpenRouter key, close and reopen Munshi, and see the provider still configured while the key remains masked.
- The key does not appear in the local settings file, logs, debug trace, source tree, or app package.
- A user can replace or delete the key. Deletion is confirmed by a provider connection check returning the configured missing-key state.
- A model without image support cannot start a screen-grounded request. The user receives an explanation and can select another model.
- If secure storage is unavailable, Munshi explains the problem and does not save the key insecurely.

## Module boundaries

- `src/desktop_agent/domain/settings.py`: validated non-secret preference model.
- `src/desktop_agent/application/settings_service.py`: settings use cases and validation.
- `src/desktop_agent/application/ports.py`: repository, secret-store, and connection-checker interfaces.
- `src/desktop_agent/infrastructure/windows_credential_store.py`: Windows Credential Locker adapter.
- `src/desktop_agent/infrastructure/langchain_connection_tester.py`: explicit text-only provider check.
- `src/desktop_agent/ui/settings_window.py`: Settings window and provider presentation.
- `src/desktop_agent/infrastructure/json_settings_repository.py`: versioned non-secret preferences.
