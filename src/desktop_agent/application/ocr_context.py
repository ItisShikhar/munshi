"""Build bounded spatial context around OCR matches."""

import re
from dataclasses import dataclass
from math import ceil, floor

from desktop_agent.domain.screen_capture import CapturedScreen


@dataclass(frozen=True, slots=True)
class OcrCandidateContext:
    label: str
    nearby_labels: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OcrPlanChoice:
    intended_action: str
    inspected_name: str | None
    inspected_role: str | None
    enabled: bool | None


@dataclass(frozen=True, slots=True)
class OcrTargetAmbiguity:
    count: int
    labels: tuple[str, ...]
    candidates: tuple[OcrCandidateContext, ...] = ()
    plan_choice: OcrPlanChoice | None = None


def find_ocr_target_ambiguity(result: object) -> OcrTargetAmbiguity | None:
    """Count distinct OCR hits, including hits from different query groups or surfaces."""
    candidates = {}

    def collect(value):
        if not isinstance(value, dict):
            return
        matches = value.get("matches")
        if not isinstance(matches, list):
            for item in value.get("results") or ():
                if isinstance(item, dict):
                    collect(item.get("result"))
            return

        groups = value.get("groups") or (value,)
        for group in groups:
            if not isinstance(group, dict):
                continue
            query = str(group.get("query") or "").strip().casefold()
            for match in group.get("matches", ()):
                if not isinstance(match, dict):
                    continue
                label = str(match.get("text") or "")
                bounds = match.get("desktop_bounds") or match.get("image_bounds")
                key = (value.get("snapshot_id"), tuple(bounds)) if bounds else id(match)
                # OCR may have grouped repeated labels into one line and box.
                count = label.casefold().count(query) if query else 1
                if key not in candidates:
                    nearby = tuple(
                        dict.fromkeys(
                            item["text"][:80]
                            for item in match.get("nearby_text", ())
                            if isinstance(item, dict) and isinstance(item.get("text"), str)
                        )
                    )[:4]
                    candidates[key] = 0, OcrCandidateContext(label[:120], nearby)
                previous_count, context = candidates[key]
                candidates[key] = max(1, count, previous_count), context

    collect(result)
    count = sum(count for count, _ in candidates.values())
    if count < 2:
        return None
    contexts = tuple(context for _, context in candidates.values() if context.label)
    labels = tuple(dict.fromkeys(context.label for context in contexts))
    return OcrTargetAmbiguity(count, labels[:8], contexts[:6])


def ocr_label_matches_control(label: str, control_name: str) -> bool:
    """Match whole words while allowing OCR or accessibility to include extra text."""
    label_words = " ".join(re.findall(r"[^\W_]+", label.casefold()))
    control_words = " ".join(re.findall(r"[^\W_]+", control_name.casefold()))
    return (
        not label_words
        or not control_words
        or f" {label_words} " in f" {control_words} "
        or f" {control_words} " in f" {label_words} "
    )


def candidate_queries(query, queries):
    """Normalize candidate labels while preserving the caller's order."""
    values = ([query] if query else []) + list(queries or [])
    seen = set()
    result = []
    for value in values:
        value = value.strip()
        if not value:
            raise ValueError("ocr_query_empty")
        if value.casefold() not in seen:
            seen.add(value.casefold())
            result.append(value)
    if not result:
        raise ValueError("ocr_query_required")
    return result


def match_candidate_lines(lines, queries, bounds):
    groups = [
        {"query": query, "matches": matching_lines_with_context(lines, query, bounds)}
        for query in queries
    ]
    # Deduplicate the aggregate when two candidate labels match the same line.
    unique = {}
    for group in groups:
        for match in group["matches"]:
            key = (tuple(match["image_bounds"]), match["text"], match["language"])
            unique.setdefault(key, match)
    return groups, list(unique.values())


def matching_lines_with_context(lines, query, bounds):
    left, top, right, bottom = bounds
    valid = [
        line
        for line in lines
        if 0 <= line.bounds[0] < line.bounds[2] <= right - left
        and 0 <= line.bounds[1] < line.bounds[3] <= bottom - top
    ]

    def describe(line):
        x1, y1, x2, y2 = line.bounds
        desktop = (left + x1, top + y1, left + x2, top + y2)
        return {
            "text": line.text,
            "language": line.language,
            "image_bounds": line.bounds,
            "desktop_bounds": desktop,
            "desktop_point": ((desktop[0] + desktop[2]) // 2, (desktop[1] + desktop[3]) // 2),
        }

    matches = []
    for line in valid:
        if query.casefold() not in line.text.casefold():
            continue
        x1, y1, x2, y2 = line.bounds
        height = y2 - y1
        candidates = []
        for other in valid:
            if other is line or other.language != line.language:
                continue
            a, b, c, d = other.bounds
            dx = max(0, a - x2, x1 - c)
            dy = max(0, b - y2, y1 - d)
            if dx <= 300 and dy <= max(80, 3 * height):
                candidates.append((dy * 2 + dx, b, a, other))
        candidates.sort(key=lambda item: item[:3])
        match = describe(line)
        match["nearby_text"] = [describe(item[3]) for item in candidates[:8]]
        matches.append(match)
    return matches


def align_visual_ocr(
    result: dict,
    screens: tuple[CapturedScreen, ...],
    window_ids: tuple[str | None, ...],
) -> None:
    """Project native OCR onto matching current images for the visual tool response."""
    for item in result.get("results", ()):
        if item.get("status") == "ok":
            align_visual_ocr(item["result"], screens, window_ids)

    snapshot_id = result.get("snapshot_id")
    window_id = result.get("window_id")
    capture_bounds = result.get("capture_bounds")
    candidates = []
    for index, (screen, image_window_id) in enumerate(zip(screens, window_ids, strict=True)):
        if screen.screen_bounds is None:
            continue
        if snapshot_id is not None:
            same_source = screen.snapshot_id == snapshot_id
        else:
            same_source = (
                window_id is not None
                and window_id == image_window_id
                and capture_bounds is not None
                and tuple(capture_bounds) == screen.screen_bounds
            )
        if same_source:
            candidates.append((index, screen.screen_bounds))

    def align_line(line: dict) -> None:
        # Native pixel coordinates are only meaningful to the OCR tool.
        line.pop("image_bounds", None)
        x1, y1, x2, y2 = line["desktop_bounds"]
        targets = []
        for index, (left, top, right, bottom) in candidates:
            if not (left <= x1 < x2 <= right and top <= y1 < y2 <= bottom):
                continue
            width, height = right - left, bottom - top
            targets.append(
                {
                    "screen_index": index,
                    "box_1000": [
                        floor((x1 - left) * 1000 / width),
                        floor((y1 - top) * 1000 / height),
                        ceil((x2 - left) * 1000 / width),
                        ceil((y2 - top) * 1000 / height),
                    ],
                }
            )
        line["screen_targets"] = targets

    collections = [result.get("matches", ())]
    collections.extend(group["matches"] for group in result.get("groups", ()))
    for matches in collections:
        for match in matches:
            align_line(match)
            for line in match.get("nearby_text", ()):
                align_line(line)
