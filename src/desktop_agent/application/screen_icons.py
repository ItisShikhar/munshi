"""Locate UI glyph candidates and classify their native screenshot crops."""

from contextlib import ExitStack
from time import perf_counter
from typing import Protocol

import numpy as np
from PIL import Image
from pydantic import Field, field_validator

from desktop_agent.application.icon_classifier import IconMatch, TemplateIconClassifier
from desktop_agent.application.screen_accessibility import accessibility_for_boxes
from desktop_agent.application.snapshot_store import validate_snapshot
from desktop_agent.application.tool_registry import ToolDefinition, ToolModel, ToolRegistry
from desktop_agent.application.ui_element_detection import (
    UI_DETECTION_THRESHOLD,
    UiElementDetector,
    detect_snapshot_region,
)
from desktop_agent.application.window_tool_session import window_tool_session

_CANDIDATE_LIMIT = 32
_GLYPH_CATEGORIES = frozenset({"Button", "Navigation", "Visual_Elements", "Unknown", "Others"})


class IconClassifier(Protocol):
    backend: str

    def classify(self, image: Image.Image) -> IconMatch | None: ...


class SnapshotIconsInput(ToolModel):
    snapshot_id: str
    region: tuple[int, int, int, int] | None = None
    tight_crop: bool = False

    @field_validator("region", mode="before")
    @classmethod
    def accept_json_bounds(cls, value):
        return tuple(value) if isinstance(value, list) else value


class ScreenIcon(ToolModel):
    category: str
    label: str | None = None
    similarity: float | None = None
    desktop_bounds: tuple[int, int, int, int]
    desktop_point: tuple[int, int]
    label_source: str | None = None
    alternatives: tuple[tuple[str, float], ...] = ()
    accessibility_role: str | None = None


class SnapshotIconsResult(ToolModel):
    snapshot_id: str
    classifier: str
    region: tuple[int, int, int, int]
    icons: list[ScreenIcon] = Field(default_factory=list)
    elapsed_ms: int
    detector: str | None = None
    accessibility_candidates: int = 0
    accessibility_matches: int = 0
    accessibility_elapsed_ms: int = 0
    classifier_inputs: int = 0
    detection_elapsed_ms: int = 0
    icon_ocr_wait_ms: int = 0
    crop_preparation_elapsed_ms: int = 0
    classifier_elapsed_ms: int = 0


def _icon_result(category, bounds, match, source) -> ScreenIcon:
    if match is not None:
        x, y = bounds[:2]
        x1, y1, x2, y2 = match.bounds
        bounds = (x + x1, y + y1, x + x2, y + y2)
    x1, y1, x2, y2 = bounds
    return ScreenIcon(
        category=category,
        label=match.label if match else None,
        similarity=match.similarity if match else None,
        desktop_bounds=bounds,
        desktop_point=((x1 + x2) // 2, (y1 + y2) // 2),
        label_source=source if match else None,
        alternatives=match.alternatives if match else (),
    )


def _describe_icon(category, bounds, classifier: IconClassifier, image: Image.Image) -> ScreenIcon:
    return _icon_result(category, bounds, classifier.classify(image), classifier.backend)


def _text_for_box(bounds, lines, iou_threshold: float | None = None) -> str:
    left, top, right, bottom = bounds
    box_area = (right - left) * (bottom - top)
    matched = []
    for text, (x1, y1, x2, y2) in lines:
        area = (x2 - x1) * (y2 - y1)
        if not text or area <= 0:
            continue
        overlap = max(0, min(right, x2) - max(left, x1)) * max(0, min(bottom, y2) - max(top, y1))
        contained = overlap >= area * 0.75 and overlap >= box_area * 0.08
        union = box_area + area - overlap
        passes_iou = iou_threshold is not None and overlap > iou_threshold * union
        if contained or passes_iou:
            matched.append((y1, x1, text))
    return " ".join(text for _, _, text in sorted(matched))


def _covered_by_ocr(bounds, lines) -> bool:
    left, top, right, bottom = bounds
    box_area = (right - left) * (bottom - top)
    if box_area <= 0:
        return False
    for text, (x1, y1, x2, y2) in lines:
        overlap = max(0, min(right, x2) - max(left, x1)) * max(0, min(bottom, y2) - max(top, y1))
        if text and overlap >= box_area * 0.25:
            return True
    return False


def _glyphs_beside_text(image, region, bounds, lines):
    """Find bounded foreground next to OCR text inside a merged control box."""
    rx, ry = region[:2]
    left, top, right, bottom = bounds
    overlaps = [
        (max(left, x1), min(right, x2))
        for text, (x1, y1, x2, y2) in lines
        if text and x1 < right and x2 > left and y1 < bottom and y2 > top
    ]
    if not overlaps:
        return ()
    blocked = sorted(overlaps)
    spans = []
    start = left
    for x1, x2 in blocked:
        if x1 > start:
            spans.append((start, x1))
        start = max(start, x2)
    if start < right:
        spans.append((start, right))
    results = []
    for x1, x2 in spans:
        if x2 - x1 < 6 or bottom - top < 6:
            continue
        with image.crop((x1 - rx, top - ry, x2 - rx, bottom - ry)).convert("L") as crop:
            pixels = np.asarray(crop, dtype=np.int16)
        border = np.concatenate((pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]))
        if np.percentile(border, 75) - np.percentile(border, 25) > 40:
            continue
        rows, cols = np.nonzero(np.abs(pixels - np.median(border)) >= 36)
        if len(rows) < 8 or len(rows) > pixels.size * 0.6:
            continue
        gx1, gy1, gx2, gy2 = (
            x1 + int(cols.min()),
            top + int(rows.min()),
            x1 + int(cols.max()) + 1,
            top + int(rows.max()) + 1,
        )
        if not (6 <= gx2 - gx1 <= 112 and 6 <= gy2 - gy1 <= 112):
            continue
        results.append(
            (max(x1, gx1 - 3), max(top, gy1 - 3), min(x2, gx2 + 3), min(bottom, gy2 + 3))
        )
    return tuple(results)


def observe_icons(
    image: Image.Image,
    region,
    candidates,
    classifier: IconClassifier,
    *,
    ocr_lines=(),
    ocr_iou_threshold: float | None = None,
    accessibility_lookup=None,
    timings=None,
) -> list[ScreenIcon]:
    """Classify generic boxes in the original snapshot pixels."""
    x, y = region[:2]
    icons = []
    pending = []
    preparation_started = perf_counter()
    with ExitStack() as crops:
        for candidate in candidates:
            text = _text_for_box(candidate.desktop_bounds, ocr_lines, ocr_iou_threshold)
            if text:
                icons.append(
                    ScreenIcon(
                        category=candidate.category,
                        label=text,
                        label_source="ocr",
                        desktop_bounds=candidate.desktop_bounds,
                        desktop_point=candidate.desktop_point,
                    )
                )
                for left, top, right, bottom in _glyphs_beside_text(
                    image,
                    region,
                    candidate.desktop_bounds,
                    ocr_lines,
                ):
                    crop = crops.enter_context(
                        image.crop((left - x, top - y, right - x, bottom - y))
                    )
                    pending.append((candidate.category, (left, top, right, bottom), crop))
                continue
            if _covered_by_ocr(candidate.desktop_bounds, ocr_lines):
                continue
            if candidate.category not in _GLYPH_CATEGORIES:
                continue
            x1, y1, x2, y2 = candidate.region_relative_bounds
            if not (6 <= x2 - x1 <= 112 and 6 <= y2 - y1 <= 112):
                continue
            left, top = max(0, x1 - 3), max(0, y1 - 3)
            right, bottom = min(image.width, x2 + 3), min(image.height, y2 + 3)
            crop = crops.enter_context(image.crop((left, top, right, bottom)))
            pending.append((candidate.category, (x + left, y + top, x + right, y + bottom), crop))
        if timings is not None:
            timings["crop_preparation_elapsed_ms"] = round(
                (perf_counter() - preparation_started) * 1000
            )
        try:
            accessible = (
                accessibility_lookup([bounds for _, bounds, _ in pending])
                if accessibility_lookup
                else {}
            )
        except Exception:
            accessible = {}
        unresolved = []
        for category, bounds, crop in pending:
            match = accessible.get(bounds)
            if match:
                icons.append(
                    _icon_result(category, bounds, None, None).model_copy(
                        update={
                            "label": match["name"],
                            "label_source": "accessibility",
                            "accessibility_role": match.get("role"),
                        }
                    )
                )
            elif len(unresolved) < _CANDIDATE_LIMIT:
                unresolved.append((category, bounds, crop))
            else:
                icons.append(_icon_result(category, bounds, None, None))
        images = tuple(crop for _, _, crop in unresolved)
        if not images:
            return icons
        classify_many = getattr(classifier, "classify_many", None)
        classifier_started = perf_counter()
        matches = (
            classify_many(images)
            if callable(classify_many)
            else [classifier.classify(crop) for crop in images]
        )
        if timings is not None:
            timings["classifier_elapsed_ms"] = round((perf_counter() - classifier_started) * 1000)
        icons.extend(
            _icon_result(category, bounds, match, classifier.backend)
            for (category, bounds, _), match in zip(unresolved, matches, strict=True)
        )
    return icons


def register_snapshot_icons(
    registry: ToolRegistry,
    capture: object,
    detector: UiElementDetector,
    classifier: IconClassifier | None = None,
    *,
    ocr_iou_threshold: float | None = None,
    observer=None,
) -> None:
    if ocr_iou_threshold is not None and not 0 < ocr_iou_threshold < 1:
        raise ValueError("ocr_iou_threshold must be between zero and one")
    classifier = classifier if classifier is not None else TemplateIconClassifier()

    def recognize(args: SnapshotIconsInput, _context=None) -> SnapshotIconsResult:
        current = window_tool_session.get()
        if current is None:
            raise ValueError("window_session_unavailable")
        started = perf_counter()
        snapshot = current.snapshots.get(args.snapshot_id)
        validate_snapshot(current, capture, snapshot)
        region = args.region or snapshot.bounds
        left, top, right, bottom = region
        x1, y1, x2, y2 = snapshot.bounds
        if not (x1 <= left < right <= x2 and y1 <= top < bottom <= y2):
            raise ValueError("icon_region_outside_snapshot")
        if args.tight_crop and (args.region is None or max(right - left, bottom - top) > 128):
            raise ValueError("icon_classification_requires_tight_crop")
        detection_elapsed_ms = 0
        if not args.tight_crop:
            detection_started = perf_counter()
            candidates, _, _, _ = detect_snapshot_region(
                current.snapshots,
                snapshot,
                detector,
                region,
                UI_DETECTION_THRESHOLD,
                max_edge=getattr(type(detector), "preview_edge", None),
            )
            detection_elapsed_ms = round((perf_counter() - detection_started) * 1000)
        ocr_lines = ()
        ocr_wait_ms = 0
        if not args.tight_crop and registry.capability_available("local_ocr"):
            ocr_started = perf_counter()
            try:
                lines, _, _, _ = current.snapshots.read_ocr(
                    snapshot,
                    (),
                    capture.recognize_native_image,
                )
                ocr_lines = tuple(
                    (
                        " ".join(line.text.split()),
                        (
                            x1 + line.bounds[0],
                            y1 + line.bounds[1],
                            x1 + line.bounds[2],
                            y1 + line.bounds[3],
                        ),
                    )
                    for line in lines
                )
            except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError):
                pass
            finally:
                ocr_wait_ms = round((perf_counter() - ocr_started) * 1000)
        stats = {"candidates": 0, "matches": 0, "elapsed_ms": 0}
        timings = {}

        def lookup(boxes):
            stats["candidates"] = len(boxes)
            started_lookup = perf_counter()
            found = accessibility_for_boxes(observer, current, snapshot, boxes)
            stats["elapsed_ms"] = round((perf_counter() - started_lookup) * 1000)
            stats["matches"] = sum(tuple(box) in found for box in boxes)
            return found

        crop = current.snapshots.copy_region(snapshot, region)
        try:
            if args.tight_crop:
                classifier_started = perf_counter()
                icons = [_describe_icon("Crop", region, classifier, crop)]
                timings["classifier_elapsed_ms"] = round(
                    (perf_counter() - classifier_started) * 1000
                )
            else:
                icons = observe_icons(
                    crop,
                    region,
                    candidates,
                    classifier,
                    ocr_lines=ocr_lines,
                    ocr_iou_threshold=ocr_iou_threshold,
                    accessibility_lookup=lookup,
                    timings=timings,
                )
        finally:
            crop.close()
        validate_snapshot(current, capture, snapshot)
        return SnapshotIconsResult(
            snapshot_id=args.snapshot_id,
            classifier=classifier.backend,
            region=region,
            icons=icons,
            elapsed_ms=round((perf_counter() - started) * 1000),
            detector=None if args.tight_crop else getattr(type(detector), "model_name", None),
            accessibility_candidates=stats["candidates"],
            accessibility_matches=stats["matches"],
            accessibility_elapsed_ms=stats["elapsed_ms"],
            classifier_inputs=(
                1
                if args.tight_crop
                else min(
                    _CANDIDATE_LIMIT,
                    stats["candidates"] - stats["matches"],
                )
            ),
            detection_elapsed_ms=detection_elapsed_ms,
            icon_ocr_wait_ms=ocr_wait_ms,
            crop_preparation_elapsed_ms=timings.get("crop_preparation_elapsed_ms", 0),
            classifier_elapsed_ms=timings.get("classifier_elapsed_ms", 0),
        )

    registry.register(
        ToolDefinition(
            "recognize_snapshot_icons",
            "Label detected control boxes with local OCR or recognize common icons in a native "
            "snapshot. Optionally restrict detection to a "
            "desktop-coordinate region. Set tight_crop for a single icon crop up to 128 pixels per "
            "side. A null label means unknown. Similarity is shape evidence, never proof of purpose "
            "or clickability. Use the fresh result and verify the target and outcome before acting.",
            SnapshotIconsInput,
            SnapshotIconsResult,
            recognize,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("local_ui_detection",),
        )
    )
