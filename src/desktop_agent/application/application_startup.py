"""Overlap an explicitly requested app's startup with request planning."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from threading import Lock

from desktop_agent.domain.desktop_action import WindowActivation

_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="app-startup")


@dataclass(frozen=True)
class StartupDecision:
    model: str
    questions: dict
    resolve: Callable[[dict], str | None]


class ConcurrentAppStartup:
    """Stop uncommitted launches when planning ends and join committed launches."""

    def __init__(
        self,
        select_app: Callable[[], str | None],
        launch_app: Callable[[str], WindowActivation | None],
        prepare_decision: Callable[[str], StartupDecision | None] | None = None,
    ) -> None:
        self.prepare_decision = prepare_decision
        self._select_app = select_app
        self._launch_app = launch_app
        self._lock = Lock()
        self._stopped = False
        self._launching = False
        self._future = None

    def start(self, select_app: Callable[[], str | None] | None = None) -> None:
        def run() -> tuple[str, WindowActivation] | None:
            name = (select_app or self._select_app)()
            if name is None:
                return None
            with self._lock:
                if self._stopped:
                    return None
                self._launching = True
            activation = self._launch_app(name)
            return (name, activation) if activation is not None else None

        self._future = _WORKERS.submit(copy_context().run, run)

    def finish(self) -> tuple[str, WindowActivation] | None:
        if self._future is None:
            return None
        with self._lock:
            self._stopped = True
            launching = self._launching
        if launching or self._future.done():
            return self._future.result()
        self._future.cancel()
        return None
