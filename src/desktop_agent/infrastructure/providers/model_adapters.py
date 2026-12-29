"""Provider-specific model client construction behind a shared interface."""

from dataclasses import dataclass
from inspect import iscoroutinefunction
from typing import Protocol

from desktop_agent.application.usage_context import (
    cancel_requested_context,
    run_cancellable_provider_call,
)
from desktop_agent.domain.providers import Provider, model_metadata


@dataclass(frozen=True)
class ProgramScope:
    visual: bool = False
    window_id: str | None = None
    snapshot_id: str | None = None


class ModelAdapter(Protocol):
    def create(
        self,
        model_class,
        *,
        model_id: str,
        api_key: str,
        max_tokens: int,
        reasoning_effort: str,
        timeout: int,
        settings: object | None = None,
        text_verification: bool = False,
    ): ...

    def invoke(self, model, messages, *, retry, **options): ...


def _supported_reasoning_effort(model_id: str, effort: str) -> str:
    metadata = model_metadata(model_id)
    if metadata and metadata.thinking_levels and effort not in metadata.thinking_levels:
        return metadata.default_effort
    return effort


class OpenAIModelAdapter:
    def invoke(self, model, messages, *, retry, **options):
        from desktop_agent.infrastructure.providers.openai_responses import invoke_responses

        return invoke_responses(model, messages, retry=retry, **options)

    def create(
        self,
        model_class,
        *,
        model_id,
        api_key,
        max_tokens,
        reasoning_effort,
        timeout,
        settings=None,
        text_verification=False,
    ):
        if text_verification:
            reasoning = {"effort": "low"}
            verbosity = "low"
            service_tier = "fast"
        else:
            effort = getattr(settings, "openai_reasoning_effort", reasoning_effort)
            reasoning = {"effort": _supported_reasoning_effort(model_id, effort)}
            summary = getattr(settings, "openai_reasoning_summary", "none")
            if summary != "none":
                reasoning["summary"] = summary
            verbosity = getattr(settings, "openai_verbosity", "low")
            service_tier = getattr(settings, "openai_service_tier", "default")
        return model_class(
            model=model_id,
            api_key=api_key,
            timeout=timeout,
            max_retries=0,
            base_url="https://api.openai.com/v1",
            max_completion_tokens=max_tokens,
            use_responses_api=True,
            reasoning=reasoning,
            verbosity=verbosity,
            service_tier=service_tier,
            store=False,
            include=["reasoning.encrypted_content"],
        )


class OpenRouterModelAdapter:
    def invoke(self, model, messages, *, retry, **_options):
        if cancel_requested_context.get() is not None and iscoroutinefunction(getattr(model, "ainvoke", None)):
            return retry(lambda: run_cancellable_provider_call(lambda: model.ainvoke(messages)))
        return retry(lambda: model.invoke(messages))

    def create(
        self,
        model_class,
        *,
        model_id,
        api_key,
        max_tokens,
        reasoning_effort,
        timeout,
        settings=None,
        text_verification=False,
    ):
        return model_class(
            model=model_id,
            api_key=api_key,
            timeout=timeout,
            max_retries=0,
            base_url="https://openrouter.ai/api/v1",
            max_tokens=max_tokens,
            extra_body={
                "reasoning": {"effort": "low" if text_verification else _supported_reasoning_effort(model_id, reasoning_effort)},
                "service_tier": "fast" if text_verification else "default",
                "usage": {"include": True},
                "provider": {"require_parameters": True},
            },
        )


MODEL_ADAPTERS: dict[Provider, ModelAdapter] = {
    Provider.OPENAI: OpenAIModelAdapter(),
    Provider.OPENROUTER: OpenRouterModelAdapter(),
}
