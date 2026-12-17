"""Associate provider calls with the request currently running in a graph node."""

from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar

from desktop_agent.domain.providers import Provider

model_overrides_context: ContextVar[dict[str, str] | None] = ContextVar("model_overrides", default=None)

cancel_requested_context: ContextVar[Callable | None] = ContextVar("cancel_requested", default=None)

def check_request_cancelled() -> None:
    callback = cancel_requested_context.get()
    if callback is not None and callback():
        from desktop_agent.application.errors import UserInterruptedPointerMove
        raise UserInterruptedPointerMove("The user cancelled the request.")


request_id_context: ContextVar[str | None] = ContextVar("desktop_agent_request_id", default=None)
conversation_history_context: ContextVar[tuple[tuple[str, str], ...]] = ContextVar(
    "desktop_agent_conversation_history", default=()
)
launch_trace_context: ContextVar[Callable | None] = ContextVar(
    "desktop_agent_launch_trace", default=None
)
provider_context: ContextVar[Provider | None] = ContextVar("desktop_agent_provider", default=None)
provider_resources: ContextVar[tuple[ExitStack, dict] | None] = ContextVar(
    "provider_resources", default=None
)


@contextmanager
def provider_request(
    provider: Provider,
    cancel_requested=None,
):
    """Keep provider resources alive across graph nodes for one desktop request."""
    provider_token = provider_context.set(provider)
    cancel_token = cancel_requested_context.set(cancel_requested)
    with ExitStack() as cleanup:
        resources_token = provider_resources.set((cleanup, {}))
        try:
            yield
        finally:
            provider_resources.reset(resources_token)
            provider_context.reset(provider_token)
            cancel_requested_context.reset(cancel_token)
