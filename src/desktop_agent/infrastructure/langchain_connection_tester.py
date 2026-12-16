"""Small LangChain-backed provider check with no desktop context attached."""

from desktop_agent.domain.providers import Provider
from desktop_agent.infrastructure.providers.model_adapters import MODEL_ADAPTERS


class LangChainConnectionTester:
    """Verify credentials with one bounded text-only request."""

    def check(self, provider: Provider, model_id: str, api_key: str) -> None:
        """Raise on provider failure; callers must not display raw SDK errors."""
        from langchain_openai import ChatOpenAI

        model = MODEL_ADAPTERS[provider].create(
            ChatOpenAI,
            model_id=model_id,
            api_key=api_key,
            max_tokens=128,
            reasoning_effort="low",
            timeout=15,
        )

        model.invoke("Reply with OK.")
