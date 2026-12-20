"""Request-scoped native images shared by local observation tools."""

from collections.abc import Callable, Hashable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import RLock
from time import monotonic
from typing import TypeVar, cast

from desktop_agent.domain.screen_capture import NativeOcrResult

T = TypeVar("T")


@dataclass
class NativeSnapshot:
    snapshot_id: str
    image: object
    bounds: tuple[int, int, int, int]
    captured_at: str
    monotonic_time: float
    source: str
    identity: tuple[int, int] | None = None
    dpi: int | None = None
    _derived: dict[Hashable, Future[object]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )


class SnapshotStore:
    """Own native images until invalidation or request completion."""

    def __init__(self, *, max_snapshots: int = 8):
        self._lock = RLock()
        self._items: dict[str, NativeSnapshot] = {}
        self._next = 1
        self._max_snapshots = max_snapshots

    def add(
        self, image, bounds, *, source, identity=None, dpi=None, captured_at=None, sampled_at=None
    ):
        if image.size != (bounds[2] - bounds[0], bounds[3] - bounds[1]):
            image.close()
            raise ValueError("snapshot_geometry_mismatch")
        with self._lock:
            while len(self._items) >= self._max_snapshots:
                self._items.pop(next(iter(self._items))).image.close()
            snapshot_id = f"snapshot-{self._next}"
            self._next += 1
            snapshot = NativeSnapshot(
                snapshot_id,
                image,
                bounds,
                captured_at or datetime.now(UTC).isoformat(),
                monotonic() if sampled_at is None else sampled_at,
                source,
                identity,
                dpi,
            )
            self._items[snapshot_id] = snapshot
            return snapshot

    def add_window_frame(self, image, bounds, *, identity, dpi):
        """Keep the latest window snapshot and its derived data when pixels match."""
        with self._lock:
            previous = next(
                (
                    item for item in reversed(self._items.values())
                    if item.source == "window" and item.identity == identity
                ),
                None,
            )
            if (
                previous is not None
                and previous.bounds == bounds
                and previous.dpi == dpi
                and previous.image.mode == image.mode
                and previous.image.size == image.size
                and previous.image.tobytes() == image.tobytes()
            ):
                image.close()
                return previous, True
            return self.add(image, bounds, source="window", identity=identity, dpi=dpi), False

    def copy(self, snapshot_id):
        """Copy pixels under the lock so parallel readers own their images."""
        with self._lock:
            snapshot = self.get(snapshot_id)
            return snapshot, snapshot.image.copy()

    def copy_region(self, snapshot: NativeSnapshot, region: tuple[int, int, int, int]):
        """Copy a desktop-coordinate crop while the source pixels are still owned."""
        left, top, right, bottom = region
        x1, y1, x2, y2 = snapshot.bounds
        if not (x1 <= left < right <= x2 and y1 <= top < bottom <= y2):
            raise ValueError("region_outside_snapshot")
        with self._lock:
            self.require_current(snapshot)
            return snapshot.image.crop((left - x1, top - y1, right - x1, bottom - y1))

    def get(self, snapshot_id) -> NativeSnapshot:
        """Read snapshot metadata without copying its pixels."""
        with self._lock:
            snapshot = self._items.get(snapshot_id)
            if snapshot is None:
                raise ValueError("snapshot_missing_or_stale")
            return snapshot

    def clear(self):
        with self._lock:
            items, self._items = self._items, {}
        for snapshot in items.values():
            snapshot.image.close()

    def read_ocr(
        self,
        snapshot: NativeSnapshot,
        languages: tuple[str, ...],
        recognize: Callable[..., NativeOcrResult],
    ) -> NativeOcrResult:
        """Share recognition for one frame and language order, including concurrent reads."""

        def read() -> NativeOcrResult:
            _, image = self.copy(snapshot.snapshot_id)
            try:
                return recognize(image, languages)
            finally:
                image.close()

        return self.derive(snapshot, ("ocr", languages), read)

    def derive(self, snapshot: NativeSnapshot, key: Hashable, compute: Callable[[], T]) -> T:
        """Reuse an observation specific to these pixels and processing arguments."""
        with self._lock:
            self.require_current(snapshot)
            pending = snapshot._derived.get(key)
            owns_read = pending is None
            if owns_read:
                pending = Future()
                snapshot._derived[key] = pending

        if not owns_read:
            return cast(T, pending.result())

        try:
            result = compute()
        except BaseException as exc:
            with self._lock:
                del snapshot._derived[key]
            pending.set_exception(exc)
            raise
        pending.set_result(result)
        return result

    def require_current(self, snapshot):
        with self._lock:
            if self._items.get(snapshot.snapshot_id) is not snapshot:
                raise ValueError("snapshot_missing_or_stale")

    close = clear


def validate_snapshot(session, capture, snapshot: NativeSnapshot) -> None:
    """Reject stale pixels when the source window or display geometry changed."""
    session.snapshots.require_current(snapshot)
    if snapshot.source.startswith("display-"):
        index = int(snapshot.source.removeprefix("display-"))
        displays = capture.display_bounds()
        if index >= len(displays) or tuple(displays[index]) != snapshot.bounds:
            raise ValueError("snapshot_display_geometry_changed")
    if snapshot.identity is None:
        return
    session.manager.agent_window_info(snapshot.identity)
    if capture.window_capture_bounds(snapshot.identity[0]) != snapshot.bounds:
        raise ValueError("snapshot_window_geometry_changed")
    if snapshot.dpi is not None and session.manager.window_dpi(snapshot.identity) != snapshot.dpi:
        raise ValueError("snapshot_window_dpi_changed")
