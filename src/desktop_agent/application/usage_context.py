"""Associate provider calls with the request currently running in a graph node."""

import asyncio
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, copy_context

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


async def _await_provider_call(operation):
    task = asyncio.create_task(operation())
    try:
        while not task.done():
            check_request_cancelled()
            await asyncio.wait({task}, timeout=0.1)
        check_request_cancelled()
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def run_cancellable_provider_call(operation):
    """Run async provider I/O in the request's worker and close it on cancellation."""
    check_request_cancelled()
    scope = provider_resources.get()
    if scope is None:
        return asyncio.run(_await_provider_call(operation))
    cleanup, cache = scope
    if asyncio.Runner not in cache:
        cache[asyncio.Runner] = cleanup.enter_context(asyncio.Runner())
    return cache[asyncio.Runner].run(_await_provider_call(operation), context=copy_context())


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
