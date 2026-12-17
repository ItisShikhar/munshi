"""Retry transient failures from model-provider and transcription requests."""

import socket
import time
from collections.abc import Callable
from typing import TypeVar
from urllib.error import HTTPError, URLError

from desktop_agent.application.usage_context import cancel_requested_context, check_request_cancelled

T = TypeVar("T")


def retry_request(
    operation: Callable[[], T],
    *,
    retry_count: int,
    delay_seconds: float,
    on_retry: Callable[[int, Exception], None] | None = None,
) -> T:
    """Retry timeouts and transient network/server errors, then return or raise."""
    retries = max(0, min(int(retry_count), 6))
    for attempt in range(retries + 1):
        try:
            return operation()
        except Exception as exc:
            if attempt >= retries or not _is_transient(exc):
                raise
            if on_retry is not None:
                on_retry(attempt + 1, exc)
            delay = max(0.1, min(float(delay_seconds), 10.0))
            if cancel_requested_context.get() is None:
                time.sleep(delay)
                continue
            deadline = time.monotonic() + delay
            while (remaining := deadline - time.monotonic()) > 0:
                check_request_cancelled()
                time.sleep(min(0.1, remaining))
            check_request_cancelled()
    raise RuntimeError("Retry loop exited without a result.")


def _is_transient(error: Exception) -> bool:
    if isinstance(error, HTTPError):
        return error.code in {408, 425, 429} or 500 <= error.code <= 599
    status_code = getattr(error, "status_code", None)
    if isinstance(status_code, int):
        return status_code in {408, 425, 429} or 500 <= status_code <= 599
    if isinstance(error, (TimeoutError, socket.timeout, URLError, ConnectionError)):
        return True
    name = type(error).__name__.casefold()
    return any(part in name for part in ("timeout", "connectionerror", "connecterror", "ratelimit"))
