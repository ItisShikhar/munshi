"""Provider identifiers used by settings and model integrations."""

import json
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import files
from typing import Literal


class Provider(StrEnum):
    """LLM services that Munshi can be configured to call directly."""

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OPENROUTER = "openrouter"

    @property
    def display_name(self) -> str:
        """Return the user-facing provider name."""
        return {
            Provider.OPENAI: "OpenAI",
            Provider.ANTHROPIC: "Anthropic",
            Provider.OPENROUTER: "OpenRouter",
        }[self]


@dataclass(frozen=True, slots=True)
class ProviderConfiguration:
    """Platform metadata used by settings and model selection."""

    provider: Provider
    transcription_setting: str
    transcription_placeholder: str
    visual_models: tuple[tuple[str, str, str], ...]
    text_models: tuple[tuple[str, str, str | None], ...]
    model_id_is_namespaced: bool
    verification_model_label: str

    def accepts_model_id(self, model_id: str) -> bool:
        return bool(model_id) and (("/" in model_id) == self.model_id_is_namespaced)


ThinkingEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True, slots=True)
class ModelMetadata:
    name: str
    thinking_levels: tuple[ThinkingEffort, ...]
    default_effort: ThinkingEffort


@dataclass(frozen=True, slots=True)
class ModelCompany:
    name: str
    logo_icon: str | None


_catalog = json.loads(files("desktop_agent.domain").joinpath("model_catalog.json").read_text("utf-8"))
PROVIDERS = {
    Provider(key): ProviderConfiguration(
        provider=Provider(key),
        transcription_setting=config["transcription_setting"],
        transcription_placeholder=config["transcription_placeholder"],
        visual_models=tuple(map(tuple, config["visual_models"])),
        text_models=tuple(map(tuple, config["text_models"])),
        model_id_is_namespaced=config["model_id_is_namespaced"],
        verification_model_label=config["verification_model_label"],
    )
    for key, config in _catalog["providers"].items()
}
MODEL_METADATA = {
    model_id: ModelMetadata(info["name"], tuple(info["thinking_levels"]), info["default_effort"])
    for model_id, info in _catalog["models"].items()
}
MODEL_COMPANIES = {
    company_id: ModelCompany(info["name"], info["logo_icon"])
    for company_id, info in _catalog["model_companies"].items()
}
TRANSCRIPTION_MODELS = {
    Provider(key): tuple(map(tuple, models)) for key, models in _catalog["transcription_models"].items()
}
OPENAI_PRICE_CHECK_DATE = _catalog["openai_price_check_date"]
OPENAI_REFERENCE_PRICES = _catalog["openai_reference_prices"]
PER_SECOND_AUDIO_MODELS = frozenset(_catalog["per_second_audio_models"])
MODEL_CAPABILITIES = _catalog["capability_ratings"]
DECISION_MODELS: tuple[str, ...] = tuple(_catalog["decision_models"])


def model_company(model_id: str, provider: str = "") -> ModelCompany | None:
    """Look up the model author across direct calls and routed model IDs."""
    namespace, separator, _ = model_id.partition("/")
    return MODEL_COMPANIES.get((namespace if separator else provider).strip().casefold())


def model_metadata(model_id: str) -> ModelMetadata | None:
    return MODEL_METADATA.get(model_id.split(":", 1)[0])


def thinking_levels(model_id: str) -> tuple[ThinkingEffort, ...]:
    model = model_metadata(model_id)
    return model.thinking_levels if model else ()
