"""Share one local screen description between navigation and planner tools."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from time import perf_counter

from pydantic import Field, PrivateAttr, model_validator

from desktop_agent.application.screen_accessibility import accessibility_for_boxes
from desktop_agent.application.screen_text import (
    ScreenMapData,
    ScreenTextCapture,
    ScreenTextMap,
    build_screen_text_map,
)
from desktop_agent.application.snapshot_store import validate_snapshot
from desktop_agent.application.snapshot_tools import read_native_snapshot_text, snapshot_screen
from desktop_agent.application.tool_registry import ToolDefinition, ToolModel, ToolRegistry
from desktop_agent.application.window_tool_session import window_tool_session
from desktop_agent.domain.screen_capture import CapturedScreen
from desktop_agent.domain.voice_request import explicit_click_label

_icon_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="desktop-agent-icons")


def describe_capture(
    screen: CapturedScreen,
    registry: ToolRegistry,
    capture: object,
    *,
    icon_region: tuple[int, int, int, int] | None = None,
    record=None,
    observer=None,
    prefer_text_label: str | None = None,
) -> ScreenTextCapture:
    """Read local text and classify icons when the requested label still needs evidence."""
    session = window_tool_session.get()
    if session is None or not screen.snapshot_id:
        return ScreenTextCapture(screen, None)
    ocr_available = registry.capability_available("local_ocr")
    def recognize_icons():
        snapshot = session.snapshots.get(screen.snapshot_id)
        validate_snapshot(session, capture, snapshot)
        return session.snapshots.derive(
            snapshot,
            ("screen_map_icons", icon_region),
            lambda: registry.call(
                "recognize_snapshot_icons",
                {"snapshot_id": screen.snapshot_id, "region": icon_region},
            ),
        )

    read_icons = recognize_icons if registry.is_available("recognize_snapshot_icons") else None
    icon_job = (
        _icon_workers.submit(copy_context().run, read_icons)
        if ocr_available and read_icons is not None and prefer_text_label is None
        else None
    )

    lines = None
    accessibility = {}
    if ocr_available:
        try:
            ocr_started = perf_counter()
            snapshot, (recognized, _, used, _) = read_native_snapshot_text(
                session,
                capture,
                screen.snapshot_id,
            )
            lines = recognized if used else None
            if record:
                record(
                    "screen_map_ocr_observed",
                    duration_ms=round((perf_counter() - ocr_started) * 1000),
                    line_count=len(lines or ()),
                    available=lines is not None,
                )
            if lines and observer is not None and snapshot.identity is not None:
                left, top, _, _ = snapshot.bounds
                bounds = [
                    (
                        left + line.bounds[0],
                        top + line.bounds[1],
                        left + line.bounds[2],
                        top + line.bounds[3],
                    )
                    for line in lines
                ]
                started_accessibility = perf_counter()
                found = accessibility_for_boxes(
                    observer, session, snapshot, bounds, actionable_only=False
                )
                accessibility = {
                    tuple(line.bounds): found[box]
                    for line, box in zip(lines, bounds, strict=True)
                    if box in found
                }
                if record:
                    record(
                        "screen_map_ocr_accessibility_observed",
                        candidate_count=len(bounds),
                        matched_count=len(accessibility),
                        duration_ms=round((perf_counter() - started_accessibility) * 1000),
                    )
            if snapshot.identity is not None:
                window_id = session.id_for_identity(snapshot.identity)
                if window_id:
                    screen = replace(screen, label=f"{screen.label} ({window_id})")
        except Exception as exc:
            if record:
                record("screen_text_ocr_failed", error_type=type(exc).__name__)

    icons = ()
    text_matches = 0
    if prefer_text_label:
        wanted = " ".join(prefer_text_label.casefold().split())
        text_matches = sum(" ".join(line.text.casefold().split()) == wanted for line in lines or ())
        if text_matches == 1 and record:
            record("screen_map_icons_skipped", reason="unique_ocr_label")
    if read_icons is not None and text_matches != 1:
        try:
            observed = icon_job.result() if icon_job is not None else read_icons()
            icons = tuple(observed.icons)
            if record:
                record(
                    "screen_map_icons_observed",
                    duration_ms=observed.elapsed_ms,
                    region=observed.region,
                    candidate_count=len(icons),
                    labeled_count=sum(icon.label is not None for icon in icons),
                    classifier=observed.classifier,
                    detector=observed.detector,
                    accessibility_candidates=getattr(observed, "accessibility_candidates", 0),
                    accessibility_matches=getattr(observed, "accessibility_matches", 0),
                    accessibility_elapsed_ms=getattr(observed, "accessibility_elapsed_ms", 0),
                    classifier_inputs=getattr(observed, "classifier_inputs", 0),
                    detection_elapsed_ms=getattr(observed, "detection_elapsed_ms", 0),
                    icon_ocr_wait_ms=getattr(observed, "icon_ocr_wait_ms", 0),
                    crop_preparation_elapsed_ms=getattr(observed, "crop_preparation_elapsed_ms", 0),
                    classifier_elapsed_ms=getattr(observed, "classifier_elapsed_ms", 0),
                )
        except Exception as exc:
            if record:
                record("screen_map_icons_unavailable", error_type=type(exc).__name__)
    return ScreenTextCapture(screen, lines, icons, accessibility)


class DescribeSnapshotInput(ToolModel):
    snapshot_id: str | None = Field(default=None, min_length=1, max_length=64)
    window_id: str | None = Field(default=None, min_length=1, max_length=64)
    goal: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def require_one_source(self):
        if (self.snapshot_id is None) == (self.window_id is None):
            raise ValueError("describe_snapshot_requires_one_source")
        return self


class DescribeSnapshotResult(ToolModel):
    snapshot_id: str
    description: ScreenMapData
    _screen_map: ScreenTextMap = PrivateAttr()
    _resolve_screen: Callable[[], CapturedScreen] = PrivateAttr()

    @property
    def screen_map(self) -> ScreenTextMap:
        return self._screen_map

    def resolve_screen(self) -> CapturedScreen:
        return self._resolve_screen()


def register_screen_description(registry: ToolRegistry, capture: object, *, observer=None) -> None:
    def describe(args: DescribeSnapshotInput, _context=None) -> DescribeSnapshotResult:
        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        snapshot_id = args.snapshot_id
        if args.window_id is not None:
            captured = registry.call("capture_window_snapshot", {"window_id": args.window_id})
            snapshot_id = captured.snapshot["snapshot_id"]
        snapshot = session.snapshots.get(snapshot_id)
        validate_snapshot(session, capture, snapshot)
        screen = replace(
            snapshot_screen(snapshot, capture),
            label="Current window" if snapshot.identity is not None else "Captured surface",
        )
        description = describe_capture(
            screen, registry, capture, observer=observer, prefer_text_label=explicit_click_label(args.goal),
        )
        screen_map = build_screen_text_map((description,), args.goal)
        validate_snapshot(session, capture, snapshot)
        result = DescribeSnapshotResult(
            snapshot_id=snapshot.snapshot_id,
            description=screen_map.for_model(),
        )
        result._screen_map = screen_map

        def resolve_screen() -> CapturedScreen:
            validate_snapshot(session, capture, snapshot)
            return screen

        result._resolve_screen = resolve_screen
        return result

    registry.register(
        ToolDefinition(
            "describe_snapshot",
            "Describe OCR text and known icon shapes. Pass snapshot_id to reuse a native frame "
            "or window_id to capture a fresh window. Goal is optional and ranks relevant entries. "
            "Returns a structured screen map. Request a rendered image if the map is insufficient.",
            DescribeSnapshotInput,
            DescribeSnapshotResult,
            describe,
            planning_safe=True,
            conditional_plan_safe=True,
        )
    )
