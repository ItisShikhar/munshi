"""Provider identifiers used by settings and model integrations."""

from dataclasses import dataclass
from enum import StrEnum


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


PROVIDERS: dict[Provider, ProviderConfiguration] = {
    Provider.OPENROUTER: ProviderConfiguration(
        Provider.OPENROUTER,
        "transcription_model",
        "openai/whisper-large-v3-turbo",
        (
            ("GPT-6 Luna (Nitro, medium)", "openai/gpt-6-luna:nitro", "medium"),
            ("Claude Haiku 5.5 (Nitro, medium)", "anthropic/claude-haiku-5.5:nitro", "medium"),
            ("GPT-6.1 Terra (default routing, medium)", "openai/gpt-6.1-terra", "medium"),
            ("GPT-6.1 Terra (default routing, low)", "openai/gpt-6.1-terra", "low"),
            ("GPT-6.1 Terra (Nitro, medium)", "openai/gpt-6.1-terra:nitro", "medium"),
            ("GPT-6.1 Terra (Nitro, low)", "openai/gpt-6.1-terra:nitro", "low"),
            (
                "DeepSeek V4.1 Flash 1017 (Nitro, high)",
                "deepseek/deepseek-v4.1-flash-1017:nitro",
                "high",
            ),
            ("kimi-k3.1-pro (Nitro, high)", "moonshotai/kimi-k3.1-pro:nitro", "high"),
        ),
        (
            ("Use vision planner model", "", None),
            ("GPT-OSS 120B (Nitro, high)", "openai/gpt-oss-120b:nitro", "high"),
            (
                "DeepSeek V4.1 Flash 1017 (Nitro, high)",
                "deepseek/deepseek-v4.1-flash-1017:nitro",
                "high",
            ),
            ("GPT-6.1 Terra (Nitro, low)", "openai/gpt-6.1-terra:nitro", "low"),
        ),
        True,
        "GPT-6 Luna (Nitro, Fast, low)",
    ),
    Provider.OPENAI: ProviderConfiguration(
        Provider.OPENAI,
        "openai_transcription_model",
        "gpt-transcribe",
        (("GPT-6.1 Terra", "gpt-6.1-terra", "medium"), ("GPT-6 Luna", "gpt-6-luna", "medium")),
        (
            ("Use vision planner model", "", None),
            ("GPT-6 Luna", "gpt-6-luna", "medium"),
            ("GPT-6.1 Terra", "gpt-6.1-terra", "low"),
        ),
        False,
        "GPT-6 Luna (Fast, low)",
    ),
}


# Curated selector metadata. Live OpenRouter prices are fetched separately.
# OpenAI has no price feed here; these reference prices can become stale.
OPENAI_PRICE_CHECK_DATE = "2026-12-14"

TRANSCRIPTION_MODELS = {
    Provider.OPENROUTER: (
        ("Scribe v3 Live (realtime alpha)", "elevenlabs/scribe-v3-live"),
        ("Scribe v2 Realtime (alpha)", "elevenlabs/scribe-v2-realtime"),
        ("Whisper Large V3 Turbo", "openai/whisper-large-v3-turbo"),
        ("GPT Transcribe", "openai/gpt-transcribe"),
    ),
    Provider.OPENAI: (("GPT Live Transcribe (realtime)", "gpt-live-transcribe"), ("GPT Transcribe", "gpt-transcribe")),
}

# OpenAI standard published prices, checked 2026-12-14. Tiers may differ.
OPENAI_REFERENCE_PRICES = {
    "gpt-6.1-terra": "Input $1 / million tokens  ·  Output $5 / million tokens",
    "gpt-6-luna": "Input $0.10 / million tokens  ·  Output $0.50 / million tokens",
    "gpt-transcribe": "$0.0045 per minute of audio",
    "gpt-live-transcribe": "$0.017 per minute of audio",
    "gpt-4o-mini-transcribe": "Input $1.25 / million tokens  ·  Output $5 / million tokens",
    "gpt-4o-transcribe": "Input $2.50 / million tokens  ·  Output $10 / million tokens",
    "whisper-1": "$0.006 per minute of audio",
}
# These transcription endpoints bill for audio duration, not tokens. Do not
# infer the unit from an arbitrary model's price or context length.
PER_SECOND_AUDIO_MODELS = frozenset(
    {
        "openai/gpt-transcribe",
        "openai/whisper-large-v3-turbo",
        "openai/whisper-large-v3",
        "openai/whisper-1",
    }
)


# A rough, manually curated guide within each model's task category. These are
# not benchmark scores; unknown/custom models deliberately remain unrated.
MODEL_CAPABILITIES = {
    "openai/gpt-6-luna": 1,
    "gpt-6-luna": 1,
    "openai/gpt-6.1-terra": 2,
    "gpt-6.1-terra": 2,
    "anthropic/claude-haiku-5.5": 2,
    "deepseek/deepseek-v4.1-flash-1017": 2,
    "moonshotai/kimi-k3.1-pro": 3,
    "openai/gpt-oss-120b": 2,
    "openai/whisper-large-v3-turbo": 1,
    "whisper-1": 1,
    "openai/gpt-4o-mini-transcribe": 2,
    "gpt-4o-mini-transcribe": 2,
    "openai/gpt-4o-transcribe": 3,
    "gpt-4o-transcribe": 3,
    "openai/gpt-transcribe": 3,
    "gpt-transcribe": 3,
    "liquid/d1.3-ultra": 3,
    "liquid/d1.2-ultra": 3,
    "liquid/d1.2": 2,
    "liquid/d1-ultra": 2,
}
