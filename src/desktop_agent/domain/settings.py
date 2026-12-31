"""Validated application preferences. Secret values are intentionally excluded."""

import json
from copy import deepcopy
from functools import lru_cache
from importlib.resources import files
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from desktop_agent.domain.providers import DECISION_MODELS, PROVIDERS, Provider, ThinkingEffort

def _validate_decision_model(model_id: str) -> str:
    if model_id not in DECISION_MODELS:
        raise ValueError("Unknown decision model")
    return model_id


DecisionModel = Annotated[str, AfterValidator(_validate_decision_model)]
ToastMonitorMode = Literal["all", "current", "off"]


@lru_cache(maxsize=1)
def _default_settings_payload() -> dict[str, Any]:
    """Load immutable packaged defaults once for the process."""
    raw = files("desktop_agent.domain").joinpath("default_settings.json").read_text("utf-8")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise RuntimeError("default_settings.json must contain a JSON object")
    return payload


def _copy_default_settings_payload() -> dict[str, Any]:
    """Return an isolated defaults tree for one validation attempt."""
    return deepcopy(_default_settings_payload())


class AutomationLimits(BaseModel):
    """Limits for window recovery and screen-based automation."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    window_recovery_attempts: int = Field(ge=0, le=1000)
    ocr_target_retries: int = Field(ge=0, le=1000)
    post_action_ocr_retries: int = Field(ge=0, le=1000)
    post_action_ocr_settle_seconds: float = Field(ge=0, le=60)
    post_action_ocr_interval_seconds: float = Field(ge=0, le=60)
    post_action_ocr_max_retry_interval_seconds: float = Field(ge=0, le=3600)
    foreground_activation_retries: int = Field(ge=0, le=1000)
    visual_planning_retries: int = Field(ge=0, le=1000)
    visual_planning_retry_delay_seconds: float = Field(ge=0, le=60)
    geometry_replans: int = Field(ge=0, le=10000)
    direct_click_attempts: int = Field(ge=1, le=1000)
    interface_loading_timeout_seconds: float = Field(ge=1, le=3600)
    outcome_reassessments: int = Field(ge=0, le=1000)
    playback_recoveries: int = Field(ge=0, le=1000)
    changed_interface_retries: int = Field(ge=0, le=1000)
    launch_ui_probe_attempts: int = Field(ge=1, le=1000)
    launch_ui_probe_interval_seconds: float = Field(ge=0.1, le=60)

    @model_validator(mode="before")
    @classmethod
    def add_missing_defaults(cls, value: object) -> object:
        """Fill omitted limit values from the packaged settings defaults."""
        if isinstance(value, cls):
            return value.model_dump()
        if not isinstance(value, dict):
            return value
        defaults = _copy_default_settings_payload()["automation_limits"]
        return {**defaults, **value}


class AppSettings(BaseModel):
    """Persistable preferences that are safe to store as local JSON."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    automation_limits: AutomationLimits
    selected_provider: Provider
    appearance: Literal["system", "light", "dark"]
    language: str = Field(pattern=r"^(system|[a-z]{2,3}([-_][A-Za-z0-9]{2,8})*)$")
    reduce_motion: Literal["system", "on", "off"]
    busy_message_behavior: Literal["queue", "steer"]
    approval_mode: Literal["ask", "autonomous"]
    toast_monitor_mode: ToastMonitorMode
    transcription_provider: Provider | None = None
    transcription_model: str
    openai_transcription_model: str
    microphone_device_index: int | None = Field(ge=0)
    microphone_device_name: str | None
    microphone_host_api: str | None
    provider_models: dict[str, str]
    text_planner_models: dict[str, str]
    conversation_models: dict[str, str]
    text_verification_models: dict[str, str]
    decision_models_enabled: bool
    decision_model: DecisionModel
    tool_filtering_enabled: bool
    tool_filter_min_probability: float = Field(ge=0, le=1)
    decision_wait_seconds: float = Field(ge=0.1, le=5)
    decision_min_probability: float = Field(ge=0.5, le=1)
    conversation_min_probability: float = Field(ge=0.5, le=1)
    decision_min_choice_margin: float = Field(ge=0, le=1)
    launch_readiness_mode: Literal["image", "text", "off"]
    launch_readiness_classifier: Literal["mobilenet-v3-small", "mobilenet-v4-small", "off"]
    launch_readiness_attempts: int = Field(ge=1, le=8)
    launch_readiness_cycles: int = Field(ge=1, le=8)
    activation_hotkey: Literal["double-left-ctrl", "hold-left-ctrl", "disabled"]
    auto_download_updates: bool = True
    voice_pointer_questions: bool = True
    voice_wake_enabled: bool = False
    voice_read_replies: bool = False
    sounds_enabled: bool
    activation_sound_enabled: bool
    pointer_animation_enabled: bool
    mouse_trail_enabled: bool
    local_diagnostics_enabled: bool
    target_highlight_enabled: bool
    target_highlight_labels: bool
    active_cursor_style: Literal["default", "glow"]
    cursor_companion: Literal["off", "mascot"]
    cursor_companion_visibility: Literal["active", "always"]
    cursor_movement_seconds: float = Field(ge=0.2, le=3.0)
    cursor_easing: Literal[
        "linear",
        "ease_in",
        "ease_out",
        "ease_in_out",
        "cubic",
        "spring",
        "elastic",
        "ease_out_spring",
        "ease_out_elastic",
    ]
    use_native_cursor: bool
    previous_pointer_context: Literal["off", "text", "point", "region"]
    include_previous_visual_state: bool
    teaching_mode_enabled: bool
    tool_choice_explanations_enabled: bool
    coordinate_grid_enabled: bool
    icon_model_source: Literal["bundled", "custom"]
    icon_model_repository: str
    screen_text_first_enabled: bool
    screen_map_text_limit: int = Field(ge=1, le=1000)
    focused_click_grounding_enabled: bool
    debug_mode_enabled: bool
    show_capture_privacy_indicators: bool
    planner_max_output_tokens: int = Field(ge=128, le=32768)
    planner_reasoning_effort: ThinkingEffort
    openai_reasoning_effort: ThinkingEffort
    openai_verbosity: Literal["low", "medium", "high"]
    openai_reasoning_summary: Literal["none", "auto", "concise", "detailed"]
    openai_service_tier: Literal["default", "auto", "fast", "flex"]
    openai_transport: Literal["http", "websocket"]
    openai_programmatic_tools: bool
    openai_programmatic_max_rounds: int = Field(ge=1, le=64)
    text_planner_model: str
    text_planner_reasoning_effort: ThinkingEffort
    llm_retry_count: int = Field(ge=0, le=6)
    llm_retry_delay_seconds: float = Field(ge=0.1, le=10.0)
    media_poll_min_seconds: float = Field(ge=1.0, le=600.0)
    media_poll_max_seconds: float = Field(ge=1.0, le=600.0)
    media_poll_interval_seconds: float = Field(ge=0.05, le=10.0)
    guided_step_limit: int = Field(ge=0, le=1000)
    local_plan_execution_limit: int = Field(ge=1, le=1024)
    local_plan_step_limit: int = Field(ge=1, le=1024)
    auto_correct_spelling: bool
    foreground_activation_order: tuple[Literal["native", "title_bar", "task_view"], ...]

    @model_validator(mode="before")
    @classmethod
    def add_missing_defaults(cls, value: object) -> object:
        """Fill omitted settings with values from the packaged defaults file."""
        if isinstance(value, cls):
            return value.model_dump()
        if not isinstance(value, dict):
            return value
        defaults = _copy_default_settings_payload()
        merged = {**defaults, **value}
        raw_limits = value.get("automation_limits")
        if isinstance(raw_limits, dict):
            merged["automation_limits"] = {**defaults["automation_limits"], **raw_limits}
        return merged

    @model_validator(mode="after")
    def validate_media_poll_limits(self):
        if self.media_poll_min_seconds > self.media_poll_max_seconds:
            raise ValueError("Media polling minimum must not exceed maximum")
        return self

    @field_validator("selected_provider")
    @classmethod
    def validate_selected_provider(cls, provider: Provider) -> Provider:
        """Allow only platforms implemented by the desktop request pipeline."""
        if provider not in PROVIDERS:
            raise ValueError("Select a supported provider platform")
        return provider

    @field_validator("transcription_provider")
    @classmethod
    def validate_transcription_provider(cls, provider: Provider | None) -> Provider | None:
        if provider is not None and provider not in PROVIDERS:
            raise ValueError("Select a supported transcription platform")
        return provider

    @field_validator("foreground_activation_order")
    @classmethod
    def validate_foreground_activation_order(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != 3 or set(value) != {"native", "title_bar", "task_view"}:
            raise ValueError("Activation order must contain each method exactly once")
        return value

    @field_validator("transcription_model")
    @classmethod
    def normalize_transcription_model(cls, model_id: str) -> str:
        """Require a usable transcription model identifier."""
        normalized = model_id.strip()
        if not normalized:
            raise ValueError("Transcription model cannot be empty")
        return normalized

    @field_validator("openai_transcription_model")
    @classmethod
    def normalize_openai_transcription_model(cls, model_id: str) -> str:
        normalized = model_id.strip()
        if not normalized:
            raise ValueError("OpenAI transcription model cannot be empty")
        return normalized

    @field_validator("text_planner_model")
    @classmethod
    def normalize_text_planner_model(cls, model_id: str) -> str:
        return model_id.strip()

    @field_validator("provider_models")
    @classmethod
    def normalize_provider_models(cls, models: dict[str, str]) -> dict[str, str]:
        """Reject unknown providers and normalize blank model identifiers."""
        allowed = {provider.value for provider in Provider}
        unknown = set(models) - allowed
        if unknown:
            raise ValueError(f"Unknown provider settings: {', '.join(sorted(unknown))}")
        return {name: model.strip() for name, model in models.items()}

    @field_validator("text_planner_models")
    @classmethod
    def normalize_text_planner_models(cls, models: dict[str, str]) -> dict[str, str]:
        allowed = {provider.value for provider in PROVIDERS}
        unknown = set(models) - allowed
        if unknown:
            raise ValueError(f"Unknown text planner providers: {', '.join(sorted(unknown))}")
        return {name: model.strip() for name, model in models.items()}

    @field_validator("conversation_models")
    @classmethod
    def normalize_conversation_models(cls, models: dict[str, str]) -> dict[str, str]:
        unknown = set(models) - {provider.value for provider in PROVIDERS}
        if unknown:
            raise ValueError(f"Unknown conversation providers: {', '.join(sorted(unknown))}")
        return {name: model.strip() for name, model in models.items()}

    def conversation_model_for(self, provider: Provider | None = None) -> str:
        selected = provider or self.selected_provider
        model = self.conversation_models.get(selected.value, "")
        return model if PROVIDERS[selected].accepts_model_id(model) else ""

    def model_for(self, provider: Provider | None = None) -> str:
        """Return the model configured for a provider, or an empty string."""
        selected = provider or self.selected_provider
        return self.provider_models.get(selected.value, "")

    def transcription_model_for(self, provider: Provider | None = None) -> str:
        """Return the transcription model for a supported provider platform."""
        selected = provider or self.selected_provider
        return getattr(self, PROVIDERS[selected].transcription_setting)

    def text_model_for(self, provider: Provider | None = None) -> str:
        """Return the text-only model configured for one provider platform."""
        selected = provider or self.selected_provider
        model = self.text_planner_models.get(selected.value, "") or self.text_planner_model
        return model if PROVIDERS[selected].accepts_model_id(model) else ""

    @field_validator("text_verification_models")
    @classmethod
    def validate_verification_models(cls, models: dict[str, str]) -> dict[str, str]:
        normalized = {}
        for name, model in models.items():
            provider = Provider(name)
            model = model.strip()
            if provider not in PROVIDERS or not PROVIDERS[provider].accepts_model_id(model):
                raise ValueError("Enter a supported provider model ID for text verification")
            normalized[provider.value] = model
        return normalized

    def verification_model_for(self, provider: Provider | None = None) -> str:
        selected = provider or self.selected_provider
        return self.text_verification_models.get(selected.value) or (
            self.default_verification_model_for(selected)
        )

    @staticmethod
    def default_verification_model_for(provider: Provider) -> str:
        return _default_settings_payload()["text_verification_models"][provider.value]

    def with_provider_model(self, provider: Provider, model_id: str) -> "AppSettings":
        """Return a new settings value with one provider's model updated."""
        models = dict(self.provider_models)
        models[provider.value] = model_id.strip()
        return AppSettings.model_validate(
            {
                **self.model_dump(),
                "selected_provider": provider,
                "provider_models": models,
            }
        )

    @classmethod
    def from_persisted_payload(cls, value: object) -> Self:
        """Load JSON preferences, restoring only invalid or missing settings to defaults."""
        if not isinstance(value, dict):
            return cls()

        defaults = _copy_default_settings_payload()
        payload = {key: item for key, item in value.items() if key in defaults}
        # Preserve an explicit Off from older settings without rewriting files on load.
        if "tool_filtering_enabled" not in payload and value.get("decisionModelForToolFiltering") == "off":
            payload["tool_filtering_enabled"] = False
        candidate = {**defaults, **payload}
        raw_provider_models = payload.get("provider_models")
        if isinstance(raw_provider_models, dict):
            candidate["provider_models"] = {
                **defaults["provider_models"],
                **{
                    key: item
                    for key, item in raw_provider_models.items()
                    if key in defaults["provider_models"]
                },
            }
        raw_conversation_models = payload.get("conversation_models")
        if isinstance(raw_conversation_models, dict):
            candidate["conversation_models"] = {
                **defaults["conversation_models"],
                **{key: item for key, item in raw_conversation_models.items()
                   if key in defaults["conversation_models"]},
            }
        raw_text_planner_models = payload.get("text_planner_models")
        if isinstance(raw_text_planner_models, dict):
            candidate["text_planner_models"] = {
                **defaults["text_planner_models"],
                **{
                    key: item
                    for key, item in raw_text_planner_models.items()
                    if key in defaults["text_planner_models"]
                },
            }
        raw_limits = payload.get("automation_limits")
        if isinstance(raw_limits, dict):
            candidate["automation_limits"] = {
                **defaults["automation_limits"],
                **{
                    key: item
                    for key, item in raw_limits.items()
                    if key in defaults["automation_limits"]
                },
            }

        for _ in range(len(defaults) + len(defaults["automation_limits"]) + 1):
            try:
                return cls.model_validate(candidate)
            except ValidationError as error:
                changed = False
                for item in error.errors():
                    location = tuple(item["loc"])
                    if not location:
                        for key in (
                            "media_poll_min_seconds",
                            "media_poll_max_seconds",
                            "media_poll_interval_seconds",
                        ):
                            candidate[key] = defaults[key]
                        changed = True
                        continue
                    key = location[0]
                    if key == "automation_limits" and len(location) > 1:
                        limit = location[1]
                        if limit in defaults["automation_limits"]:
                            candidate["automation_limits"][limit] = defaults["automation_limits"][
                                limit
                            ]
                            changed = True
                    elif key in defaults:
                        candidate[key] = defaults[key]
                        changed = True
                if not changed:
                    return cls()
        return cls()
