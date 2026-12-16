"""Coordinate user steering with safe planner boundaries."""

from contextvars import ContextVar
from threading import Lock


class SteeringInbox:
    def __init__(self) -> None:
        self._lock = Lock()
        self._messages: list[str] = []
        self.execution_state = None

    def begin_request(self) -> None:
        self.execution_state = None

    def put(self, text: str) -> None:
        with self._lock:
            self._messages.append(text)

    def pending(self) -> bool:
        with self._lock:
            return bool(self._messages)

    def take_all(self) -> tuple[str, ...]:
        with self._lock:
            messages = tuple(self._messages)
            self._messages.clear()
            return messages


class SteeringPending(Exception):
    """Stop a plan at a safe boundary so the planner can apply an update."""

    def __init__(self, history=()):
        super().__init__("user_steering_pending")
        self.history = tuple(history)


steering_context: ContextVar[SteeringInbox | None] = ContextVar(
    "desktop_agent_steering", default=None
)


def check_for_steering(history=()) -> None:
    inbox = steering_context.get()
    if inbox is not None and inbox.pending():
        raise SteeringPending(history)
