"""Atomic JSON persistence for validated, non-secret preferences."""

import json
import os
import tempfile
from pathlib import Path

from desktop_agent.application.errors import SettingsPersistenceError
from desktop_agent.application.usage_context import model_overrides_context
from desktop_agent.domain.settings import AppSettings


class JsonSettingsRepository:
    """Store only AppSettings values in a user-local JSON file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> AppSettings:
        """Load preferences and apply request-scoped model selections."""
        if not self._path.exists():
            settings = AppSettings()
        else:
            try:
                payload = json.loads(self._path.read_text(encoding="utf-8"))
                settings = AppSettings.from_persisted_payload(payload)
            except (OSError, json.JSONDecodeError, TypeError):
                settings = AppSettings()
        overrides = model_overrides_context.get()
        if not overrides:
            return settings
        provider = settings.selected_provider.value
        updates = {}
        conversation = overrides.get("conversation")
        planner = overrides.get("planner")
        decision = overrides.get("decision")
        if conversation:
            updates["conversation_models"] = {**settings.conversation_models, provider: conversation}
        if planner:
            updates["provider_models"] = {**settings.provider_models, provider: planner}
            updates["text_planner_models"] = {**settings.text_planner_models, provider: planner}
            updates["text_planner_model"] = ""
        if decision:
            updates["decision_model"] = decision
            if settings.decision_model_for_tool_filtering != "off":
                updates["decision_model_for_tool_filtering"] = decision
        # A deliberate speed choice is request-scoped; Auto leaves routing unchanged.
        if provider == "openrouter":
            for category in ("conversation", "planner"):
                speed = overrides.get(f"{category}_speed")
                if speed not in {"on", "off"}:
                    continue
                configured = (settings.conversation_model_for() or settings.model_for()) if category == "conversation" else settings.model_for()
                model = overrides.get(category) or configured
                if model.endswith(":nitro"):
                    model = model[:-len(":nitro")]
                if speed == "on":
                    model += ":nitro"
                if category == "conversation":
                    updates["conversation_models"] = {**settings.conversation_models, provider: model}
                else:
                    updates["provider_models"] = {**settings.provider_models, provider: model}
                    updates["text_planner_models"] = {**settings.text_planner_models, provider: model}
                    updates["text_planner_model"] = ""
        return settings.model_copy(update=updates)

    def save(self, settings: AppSettings) -> None:
        """Atomically persist settings and ensure no extra fields can be serialized."""
        validated = AppSettings.model_validate(settings.model_dump())
        temporary_path: Path | None = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f"{self._path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(validated.model_dump_json(indent=2, by_alias=True))
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            temporary_path.replace(self._path)
        except OSError as exc:
            raise SettingsPersistenceError(
                "Munshi could not save its settings file. Check the folder permissions."
            ) from exc
        finally:
            if temporary_path is not None and temporary_path.exists():
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
