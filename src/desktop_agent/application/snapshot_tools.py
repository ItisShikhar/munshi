"""Reusable snapshot, OCR, and model-image tools for a single request."""

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from functools import lru_cache
from io import BytesIO
from time import monotonic, perf_counter, sleep
from typing import Annotated
from uuid import uuid4

from pydantic import Field, PrivateAttr

from desktop_agent.application.snapshot_store import validate_snapshot
from desktop_agent.application.tool_registry import (
    OcrCandidateGroup,
    ToolDefinition,
    ToolModel,
    ToolRegistry,
)
from desktop_agent.application.window_tool_session import window_tool_session
from desktop_agent.domain.desktop_action import LaunchReadinessQuestion
from desktop_agent.domain.screen_capture import CapturedScreen, OcrLine

EXPERIMENTAL_LAUNCH_UI_PROBE = True


def observe_application_launch(
    registry,
    capture,
    identity,
    question: LaunchReadinessQuestion | None,
    *,
    limits=None,
    application_name=None,
    **kwargs,
):
    """Use the configured readiness route for a new app window."""
    if registry.launch_readiness is not None:
        return registry.launch_readiness.observe(
            capture,
            identity,
            question,
            application_name=application_name,
            **kwargs,
        )
    if EXPERIMENTAL_LAUNCH_UI_PROBE:
        return observe_launched_window(capture, identity, limits=limits, **kwargs)
    return None


def _record_probe_event(diagnostics, request_id, event, **details):
    """Keep diagnostic failures from changing the probe result."""
    try:
        diagnostics.record_event(request_id, event, **details)
    except Exception:
        logging.getLogger(__name__).exception("Could not record launch probe diagnostics")


def _save_probe_images(diagnostics, request_id, probe_id, attempt, pictures):
    saved = []
    for name, picture in pictures:
        try:
            with BytesIO() as output:
                picture.save(output, format="PNG")
                diagnostics.save_image(
                    request_id,
                    output.getvalue(),
                    "image/png",
                    name,
                    picture.width,
                    picture.height,
                    local_diagnostic=True,
                )
            saved.append(f"local-diagnostics/{name}")
        except Exception as exc:
            _record_probe_event(
                diagnostics,
                request_id,
                "application_launch_ui_probe_diagnostic_failed",
                probe_id=probe_id,
                attempt=attempt,
                image=name,
                error_type=type(exc).__name__,
                error_message=str(exc)[:300],
            )
    return saved


def _queue_probe_images(diagnostics, request_id, probe_id, attempt, window, tile):
    pictures = [
        (f"launch-probe-{probe_id}-attempt-{attempt:02d}-{label}.png", image)
        for label, image in (("window", window), ("tile", tile))
    ]
    if not callable(getattr(type(diagnostics), "queue_artifact", None)):
        return _save_probe_images(diagnostics, request_id, probe_id, attempt, pictures), False
    owned = []
    queued = False

    def write():
        try:
            _save_probe_images(diagnostics, request_id, probe_id, attempt, owned)
        finally:
            for _, image in owned:
                image.close()

    try:
        for name, image in pictures:
            owned.append((name, image.copy()))
        queued = diagnostics.queue_artifact(request_id, write, optional_image=True)
    finally:
        if not queued:
            for _, image in owned:
                image.close()
    if not queued:
        _record_probe_event(
            diagnostics,
            request_id,
            "application_launch_ui_probe_artifacts_skipped",
            probe_id=probe_id,
            attempt=attempt,
        )
    return ([f"local-diagnostics/{name}" for name, _ in pictures] if queued else []), queued


class WindowSnapshotInput(ToolModel):
    window_id: str


class DisplaysSnapshotInput(ToolModel):
    pass


class SnapshotInput(ToolModel):
    snapshot_id: str


class SnapshotOcrInput(SnapshotInput):
    query: str | None = Field(default=None, min_length=1, max_length=200)
    queries: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=20
    )
    languages: list[str] = Field(default_factory=list)


class SnapshotBatchOcrInput(ToolModel):
    snapshot_ids: list[str] = Field(min_length=1, max_length=8)
    query: str = Field(min_length=1, max_length=200)
    languages: list[str] = Field(default_factory=list)


class SnapshotResult(ToolModel):
    snapshot: dict[str, object]


class DisplaySnapshotsResult(ToolModel):
    snapshots: list[dict[str, object]]


class SnapshotOcrResult(ToolModel):
    snapshot_id: str
    query: str | None
    matches: list[dict[str, object]]
    groups: list[OcrCandidateGroup] = Field(default_factory=list)
    available_languages: tuple[str, ...]
    used_languages: tuple[str, ...]
    unavailable_languages: tuple[str, ...]
    elapsed_ms: int
    view_fingerprint: str = ""
    _ocr_lines: tuple[OcrLine, ...] = PrivateAttr(default=())


class SnapshotBatchOcrResult(ToolModel):
    results: list[dict[str, object]]


class SnapshotImageResult(ToolModel):
    snapshot_id: str
    screen: CapturedScreen
    window_id: str | None = None


@lru_cache(maxsize=1)
def _ui_element_detector():
    from desktop_agent.application.ui_element_detection import UiElementDetector

    return UiElementDetector()


def warm_ui_element_detector() -> None:
    """Initialize the shared detector and run one inference away from the UI thread."""
    from PIL import Image

    detector = _ui_element_detector()
    if not detector.available():
        return
    with Image.new("RGB", (640, 640)) as image:
        detector.detect(image, (0, 0, 640, 640), 0.25)


def observe_launched_window(
    capture,
    identity,
    *,
    check_interruption=None,
    diagnostics=None,
    request_id=None,
    limits=None,
    snapshot_session=None,
):
    """Sample the window center locally; detected boxes are not proof of readiness."""
    started = perf_counter()
    if limits is None:
        from desktop_agent.domain.settings import AutomationLimits

        limits = AutomationLimits()
    settle_deadline = monotonic() + limits.post_action_ocr_settle_seconds
    probe_id = uuid4().hex[:12]
    try:
        detector = _ui_element_detector()
    except Exception as exc:
        sleep(limits.launch_ui_probe_interval_seconds)
        return {
            "status": "unavailable",
            "attempts": 0,
            "error_type": type(exc).__name__,
            "elapsed_ms": round((perf_counter() - started) * 1000),
        }
    for attempt in range(1, limits.launch_ui_probe_attempts + 1):
        attempt_started = perf_counter()
        sleep(limits.launch_ui_probe_interval_seconds)
        if check_interruption is not None:
            check_interruption()
        try:
            capture_started = perf_counter()
            if not detector.available():
                return {"status": "unavailable", "attempts": attempt}
            sampled_at = monotonic()
            eligible_session = snapshot_session if sampled_at >= settle_deadline else None
            dpi_reader = (
                getattr(eligible_session.manager, "window_dpi", None) if eligible_session else None
            )
            dpi = _optional_capture_dpi(dpi_reader, identity)
            image, bounds = capture.capture_native_window(identity[0])
            retained = None
            try:
                width, height = image.size
                left = max(0, (width - 640) // 2)
                top = max(0, (height - 640) // 2)
                right, bottom = min(width, left + 640), min(height, top + 640)
                with image.crop((left, top, right, bottom)) as tile:
                    region = (
                        bounds[0] + left,
                        bounds[1] + top,
                        bounds[0] + right,
                        bounds[1] + bottom,
                    )
                    capture_ms = round((perf_counter() - capture_started) * 1000)
                    inference_started = perf_counter()
                    detections, _ = detector.detect(tile, region, 0.25)
                    inference_ms = round((perf_counter() - inference_started) * 1000)
                    if diagnostics is not None and request_id:
                        try:
                            names, queued = _queue_probe_images(
                                diagnostics,
                                request_id,
                                probe_id,
                                attempt,
                                image,
                                tile,
                            )
                        except Exception as exc:
                            names, queued = [], False
                            _record_probe_event(
                                diagnostics,
                                request_id,
                                "application_launch_ui_probe_diagnostic_failed",
                                probe_id=probe_id,
                                attempt=attempt,
                                error_type=type(exc).__name__,
                            )
                        try:
                            _record_probe_event(
                                diagnostics,
                                request_id,
                                "application_launch_ui_probe_attempt",
                                probe_id=probe_id,
                                attempt=attempt,
                                window_bounds=list(bounds),
                                tile_bounds=list(region),
                                capture_ms=capture_ms,
                                inference_ms=inference_ms,
                                detection_count=len(detections),
                                detections=[
                                    d.model_dump(mode="json") if hasattr(d, "model_dump") else d
                                    for d in detections
                                ],
                                provider=detector.execution_provider,
                                files=names,
                                sent_to_model=False,
                                artifacts_queued=queued,
                            )
                        except Exception as exc:
                            _record_probe_event(
                                diagnostics,
                                request_id,
                                "application_launch_ui_probe_diagnostic_failed",
                                probe_id=probe_id,
                                attempt=attempt,
                                error_type=type(exc).__name__,
                                error_message=str(exc)[:300],
                            )
                if detections and eligible_session is not None:
                    try:
                        eligible_session.manager.agent_window_info(identity)
                        if capture.window_capture_bounds(identity[0]) == bounds and (
                            dpi is None or dpi_reader(identity) == dpi
                        ):
                            retained = eligible_session.snapshots.add(
                                image,
                                bounds,
                                source="window",
                                identity=identity,
                                dpi=dpi,
                                sampled_at=sampled_at,
                            )
                    except (OSError, RuntimeError, ValueError):
                        pass
            finally:
                if retained is None:
                    image.close()
        except Exception as exc:
            if diagnostics is not None and request_id:
                _record_probe_event(
                    diagnostics,
                    request_id,
                    "application_launch_ui_probe_attempt_failed",
                    probe_id=probe_id,
                    attempt=attempt,
                    error_type=type(exc).__name__,
                    error_message=str(exc)[:300],
                    duration_ms=round((perf_counter() - attempt_started) * 1000),
                )
            return {
                "status": "unavailable",
                "attempts": attempt,
                "error_type": type(exc).__name__,
                "elapsed_ms": round((perf_counter() - started) * 1000),
            }
        if detections:
            return {
                "status": "elements_detected",
                "attempts": attempt,
                "detection_count": len(detections),
                "provider": detector.execution_provider,
                **({"snapshot_id": retained.snapshot_id} if retained else {}),
                "elapsed_ms": round((perf_counter() - started) * 1000),
            }
    return {
        "status": "inconclusive",
        "attempts": limits.launch_ui_probe_attempts,
        "detection_count": 0,
        "elapsed_ms": round((perf_counter() - started) * 1000),
    }


def _optional_capture_dpi(reader, identity) -> int | None:
    try:
        dpi = reader(identity) if callable(reader) else None
    except (OSError, ValueError, RuntimeError):
        return None
    return dpi if type(dpi) is int and dpi > 0 else None


def read_native_snapshot_text(current, capture, snapshot_id: str, languages=()):
    """Read the captured native pixels and reject stale geometry on either side."""
    snapshot = current.snapshots.get(snapshot_id)
    validate_snapshot(current, capture, snapshot)
    result = current.snapshots.read_ocr(
        snapshot,
        tuple(dict.fromkeys(languages)),
        capture.recognize_native_image,
    )
    validate_snapshot(current, capture, snapshot)
    return snapshot, result


def snapshot_screen(snapshot, capture) -> CapturedScreen:
    """Describe the captured geometry before any model image has been rendered."""
    backend = getattr(capture, "native_window_capture_backend", "shared_native_snapshot")
    if snapshot.source != "window" or not isinstance(backend, str):
        backend = "shared_native_snapshot"
    left, top, right, bottom = snapshot.bounds
    return CapturedScreen(
        "Snapshot",
        "snapshot.webp",
        b"",
        "",
        right - left,
        bottom - top,
        snapshot.bounds,
        capture_backend=backend,
        snapshot_id=snapshot.snapshot_id,
    )


def register_snapshot_tools(
    registry: ToolRegistry, capture: object, observer=None, diagnostics=None, settings=None
) -> None:
    def session():
        current = window_tool_session.get()
        if current is None:
            raise ValueError("window_session_unavailable")
        return current

    def metadata(snapshot):
        return {
            "snapshot_id": snapshot.snapshot_id,
            "captured_at": snapshot.captured_at,
            "source": snapshot.source,
            "bounds": snapshot.bounds,
            "image_size": snapshot.image.size,
            "dpi": snapshot.dpi,
        }

    def publish_snapshot(snapshot, label, process_id=None):
        from desktop_agent.application.usage_context import request_id_context

        request_id = request_id_context.get()
        if not request_id or not callable(getattr(type(diagnostics), "queue_artifact", None)):
            return
        try:
            image = snapshot.image.copy()
        except Exception:
            logging.getLogger(__name__).exception("Could not prepare activity screenshot")
            return

        def write():
            try:
                with BytesIO() as output:
                    image.save(output, format="PNG")
                    diagnostics.save_image(
                        request_id,
                        output.getvalue(),
                        "image/png",
                        f"{snapshot.snapshot_id}.png",
                        image.width,
                        image.height,
                        local_diagnostic=True,
                        activity_label=label,
                        activity_process_id=process_id,
                    )
            finally:
                image.close()

        try:
            accepted = diagnostics.queue_artifact(request_id, write, optional_image=True)
        except Exception:
            accepted = False
            logging.getLogger(__name__).exception("Could not queue activity screenshot")
        if not accepted:
            image.close()

    def capture_window(args, _context=None):
        current = session()
        identity = current.resolve(args.window_id)
        before = current.get_window(args.window_id, include_title=True)
        dpi_reader = getattr(current.manager, "window_dpi", None)
        dpi = _optional_capture_dpi(dpi_reader, identity)
        image, bounds = capture.capture_native_window(identity[0])
        try:
            if before.get("bounds") != current.get_window(args.window_id).get("bounds"):
                raise ValueError("window_moved_during_capture")
            if dpi is not None and dpi_reader(identity) != dpi:
                raise ValueError("window_dpi_changed_during_capture")
            snapshot, reused = current.snapshots.add_window_frame(
                image, bounds, identity=identity, dpi=dpi
            )
        except Exception:
            image.close()
            raise
        if not reused:
            publish_snapshot(snapshot, str(before.get("title") or "App"), identity[1])
        return SnapshotResult(snapshot=metadata(snapshot))

    def capture_displays(_args, _context=None):
        current = session()
        images = capture.capture_native_displays()
        timestamp = datetime.now(UTC).isoformat()
        snapshots = []
        try:
            if len(images) > 8:
                raise ValueError("snapshot_display_capacity_exceeded")
            for index, (image, bounds) in enumerate(images):
                item = current.snapshots.add(
                    image, bounds, source=f"display-{index}", captured_at=timestamp
                )
                snapshots.append(metadata(item))
                publish_snapshot(item, f"Monitor {index + 1}")
            return DisplaySnapshotsResult(snapshots=snapshots)
        except Exception:
            current.snapshots.clear()
            for image, _ in images:
                image.close()
            raise

    def read_ocr(current, snapshot_id, query, languages, queries=()):
        import hashlib
        import json

        from desktop_agent.application.ocr_context import candidate_queries, match_candidate_lines

        candidates = candidate_queries(query, queries)

        started = perf_counter()
        snapshot, (lines, available, used, unavailable) = read_native_snapshot_text(
            current, capture, snapshot_id, languages
        )
        groups, matches = match_candidate_lines(lines, candidates, snapshot.bounds)
        result = SnapshotOcrResult(
            snapshot_id=snapshot_id,
            query=query,
            matches=matches,
            groups=groups,
            available_languages=available,
            used_languages=used,
            unavailable_languages=unavailable,
            elapsed_ms=round((perf_counter() - started) * 1000),
            view_fingerprint=hashlib.sha256(
                json.dumps(
                    [(line.text, line.language, line.bounds) for line in lines],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
        )
        result._ocr_lines = lines
        return result

    def recognize(args, _context=None):
        return read_ocr(session(), args.snapshot_id, args.query, args.languages, args.queries)

    def recognize_many(args, _context=None):
        current = session()

        def one(snapshot_id):
            try:
                result = read_ocr(current, snapshot_id, args.query, args.languages)
                return {"status": "ok", "result": result.model_dump(mode="python")}
            except Exception as exc:
                return {
                    "status": "error",
                    "snapshot_id": snapshot_id,
                    "error_type": type(exc).__name__,
                    "reason": str(exc)[:200],
                }

        with ThreadPoolExecutor(max_workers=min(4, len(args.snapshot_ids))) as workers:
            return SnapshotBatchOcrResult(results=list(workers.map(one, args.snapshot_ids)))

    def render(args, _context=None):
        current = session()
        snapshot = current.snapshots.get(args.snapshot_id)
        validate_snapshot(current, capture, snapshot)

        def encode():
            _, image = current.snapshots.copy(args.snapshot_id)
            try:
                return replace(
                    capture.encode_native_image(image, snapshot.bounds),
                    capture_backend=snapshot_screen(snapshot, capture).capture_backend,
                    snapshot_id=args.snapshot_id,
                )
            finally:
                image.close()

        screen = current.snapshots.derive(snapshot, "model_image", encode)
        validate_snapshot(current, capture, snapshot)
        return SnapshotImageResult(
            snapshot_id=args.snapshot_id,
            screen=screen,
            window_id=current.id_for_identity(snapshot.identity) if snapshot.identity else None,
        )

    for name, description, input_type, result_type, handler, capabilities in (
        (
            "capture_window_snapshot",
            "Capture a native window snapshot for OCR or model rendering.",
            WindowSnapshotInput,
            SnapshotResult,
            capture_window,
            ("window_capture", "window_management"),
        ),
        (
            "capture_display_snapshots",
            "Capture native snapshots of each display.",
            DisplaysSnapshotInput,
            DisplaySnapshotsResult,
            capture_displays,
            ("screen_capture",),
        ),
        (
            "recognize_snapshot_text",
            "Run on-device OCR once on an existing native snapshot for query or ordered queries, returning groups in candidate order and aggregate matches with image "
            "and desktop bounds, including nearby text as unverified spatial context, without another capture or vision-model call. Use for known text "
            "or a "
            "distinctive anchor. Matches are not verified controls; inspect a point before acting. "
            "An OCR miss is not proof of absence.",
            SnapshotOcrInput,
            SnapshotOcrResult,
            recognize,
            ("local_ocr",),
        ),
        (
            "recognize_snapshots_text",
            "Run on-device OCR concurrently on existing native snapshots and return matching text "
            "with bounds, without another capture or vision-model call. Use for known text or a "
            "distinctive anchor. Matches are not verified controls; inspect a point before acting. "
            "An OCR miss is not proof of absence.",
            SnapshotBatchOcrInput,
            SnapshotBatchOcrResult,
            recognize_many,
            ("local_ocr",),
        ),
        (
            "render_snapshot",
            "Resize and encode an existing snapshot for model vision.",
            SnapshotInput,
            SnapshotImageResult,
            render,
            ("image_processing",),
        ),
    ):
        registry.register(
            ToolDefinition(
                name,
                description,
                input_type,
                result_type,
                handler,
                planning_safe=True,
                conditional_plan_safe=True,
                requires_capabilities=capabilities,
            )
        )

    from desktop_agent.application.mobileclip2_icon_classifier import configured_icon_classifier
    from desktop_agent.application.screen_description import register_screen_description
    from desktop_agent.application.screen_icons import register_snapshot_icons
    from desktop_agent.application.ui_element_detection import (
        register_ui_element_detection,
    )

    detector = _ui_element_detector()
    register_ui_element_detection(registry, detector, capture)
    if settings is None:
        from desktop_agent.domain.settings import AppSettings
        settings = AppSettings.from_persisted_payload({})
    classifier = configured_icon_classifier(settings)
    register_snapshot_icons(registry, capture, detector, classifier, observer=observer)
    register_screen_description(registry, capture, observer=observer)
