"""Window references valid only within one desktop request."""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from desktop_agent.application.snapshot_store import SnapshotStore
from desktop_agent.domain.desktop_action import WindowActivation


@dataclass
class WindowToolSession:
    manager: object
    _ids: dict[tuple[int, int], str] = field(default_factory=dict)
    _windows: dict[str, tuple[int, int]] = field(default_factory=dict)
    snapshots: SnapshotStore = field(default_factory=SnapshotStore)
    early_application: tuple[str, WindowActivation] | None = None
    hovered_identity: tuple[int, int] | None = None
    selected_capture_window: tuple[int, int] | None = None
    planner_tool_groups: dict[str, str] = field(default_factory=dict)
    document_snapshots: dict[str, object] = field(default_factory=dict)
    extracted_information: dict[str, dict[str, str]] = field(default_factory=dict)
    select_accessible_control: Callable[[str, list[dict[str, str]]], str | None] | None = None
    accessible_selection_attempts: set[tuple[tuple[int, int], str]] = field(default_factory=set)
    uia_preflight_windows: set[tuple[int, int]] = field(default_factory=set)
    uia_lookup_windows: set[tuple[int, int]] = field(default_factory=set)

    def needs_uia_before_pixels(self, window_id: str) -> bool:
        identity = self._windows.get(window_id)
        return bool(
            self.select_accessible_control is not None and self.selected_capture_window is None
            and identity is not None and identity not in self.uia_lookup_windows
            and identity not in self.uia_preflight_windows
        )

    def remember_information(self, entries):
        """Keep task facts across screen changes until this request ends."""
        updated = {**self.extracted_information, **{entry["key"]: dict(entry) for entry in entries}}
        if len(updated) > 32:
            raise ValueError("request_information_capacity_reached")
        self.extracted_information = updated

    def take_early_application(self, name: str) -> WindowActivation | None:
        early = self.early_application
        if early is None or early[0].casefold() != name.strip().casefold():
            return None
        self.early_application = None
        try:
            self.manager.agent_window_info(early[1].identity)
        except (OSError, ValueError, RuntimeError):
            return None
        return early[1]

    def close(self) -> None:
        self.snapshots.close()
        self.document_snapshots.clear()
        self.extracted_information.clear()

    def list_windows(self, *, include_titles: bool = False) -> list[dict[str, object]]:
        result = []
        for info in self.manager.list_agent_windows(include_titles=include_titles):
            identity = (info["handle"], info["process_id"])
            window_id = self.register(identity)
            entry = {
                key: value for key, value in info.items() if key not in {"handle", "process_id"}
            }
            result.append({**entry, "window_id": window_id})
        return result

    def get_window(self, window_id: str, *, include_title: bool = False) -> dict[str, object]:
        identity = self._windows.get(window_id)
        if identity is None:
            raise ValueError("unknown_window_id")
        info = self.manager.agent_window_info(identity, include_title=include_title)
        return {
            key: value for key, value in info.items() if key not in {"handle", "process_id"}
        } | {"window_id": window_id}

    def resolve(self, window_id: str) -> tuple[int, int]:
        identity = self._windows.get(window_id)
        if identity is None:
            raise ValueError("unknown_window_id")
        self.manager.agent_window_info(identity)
        return identity

    def register(self, identity: tuple[int, int]) -> str:
        """Assign or reuse a request-scoped ID for a verified window identity."""
        if identity not in self._ids:
            window_id = f"window-{len(self._ids) + 1}"
            self._ids[identity] = window_id
            self._windows[window_id] = identity
        return self._ids[identity]

    def id_for_identity(self, identity: tuple[int, int]) -> str | None:
        return self._ids.get(identity)


window_tool_session: ContextVar[WindowToolSession | None] = ContextVar(
    "window_tool_session",
    default=None,
)
