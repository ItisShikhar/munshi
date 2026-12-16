"""Build a bounded, request-local map of text and icons from screen captures."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import ceil, floor
from typing import TYPE_CHECKING, Literal, NotRequired, Protocol

from typing_extensions import TypedDict

from desktop_agent.domain.screen_capture import CapturedScreen

if TYPE_CHECKING:
    from desktop_agent.application.screen_icons import ScreenIcon

_MAX_LINES = 256
_MAX_LINE_LENGTH = 96
_MAX_MAP_CHARACTERS_PER_ENTRY = 88
ScreenElementKind = Literal["text", "icon", "unknown"]


class ScreenTextLine(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def bounds(self) -> tuple[int, int, int, int]: ...


@dataclass(frozen=True, slots=True)
class ScreenTextElement:
    id: str
    text: str
    screen_index: int
    box_1000: tuple[int, int, int, int]
    kind: ScreenElementKind = "text"
    similarity: float | None = None
    click_rejection: str | None = None
    label_source: str | None = None
    alternatives: tuple[tuple[str, float], ...] = ()
    accessibility_name: str | None = None
    accessibility_role: str | None = None


@dataclass(frozen=True, slots=True)
class ScreenTextCapture:
    screen: CapturedScreen
    lines: Iterable[ScreenTextLine] | None
    icons: tuple[ScreenIcon, ...] = ()
    accessibility: dict[tuple[int, int, int, int], dict[str, object]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OmittedScreenTextElement:
    element: ScreenTextElement
    reason: str


class ScreenMapEntry(TypedDict):
    id: str
    text: str
    kind: ScreenElementKind
    position: str
    similarity: NotRequired[float]
    similarity_type: NotRequired[Literal["shape", "embedding"]]
    click_rejection: NotRequired[str]
    alternatives: NotRequired[list[dict[str, str | float]]]
    source: NotRequired[str]
    accessibility_name: NotRequired[str]
    accessibility_role: NotRequired[str]


class ScreenMapSurface(TypedDict):
    label: str
    ocr_available: bool
    elements: list[ScreenMapEntry]


class ScreenMapData(TypedDict):
    surfaces: list[ScreenMapSurface]
    omitted_lines: int


def _entry_for_model(element: ScreenTextElement, *, entry_id: str) -> ScreenMapEntry:
    x1, y1, x2, y2 = element.box_1000
    horizontal = ("left", "center", "right")[min(2, (x1 + x2) * 3 // 2000)]
    vertical = ("top", "middle", "bottom")[min(2, (y1 + y2) * 3 // 2000)]
    entry = ScreenMapEntry(
        id=entry_id,
        text=element.text[:_MAX_LINE_LENGTH],
        kind=element.kind,
        position=f"{vertical}/{horizontal}",
    )
    if element.label_source == "accessibility":
        entry["source"] = "accessibility"
    if element.accessibility_name:
        entry["accessibility_name"] = element.accessibility_name[:_MAX_LINE_LENGTH]
    if element.accessibility_role:
        entry["accessibility_role"] = element.accessibility_role[:64]
    if element.kind == "icon" and element.similarity is not None:
        entry["similarity"] = round(element.similarity, 2)
        entry["similarity_type"] = (
            "embedding"
            if element.label_source and element.label_source != "glyph_templates"
            else "shape"
        )
        if element.alternatives:
            entry["alternatives"] = [
                {"label": label[:_MAX_LINE_LENGTH], "similarity": round(score, 2)}
                for label, score in element.alternatives[:2]
            ]
    if element.click_rejection:
        entry["click_rejection"] = element.click_rejection
    return entry


@dataclass(frozen=True, slots=True)
class ScreenTextMap:
    surfaces: tuple[str, ...]
    elements: tuple[ScreenTextElement, ...]
    omitted_lines: int
    unavailable_surfaces: tuple[int, ...]
    omitted_elements: tuple[OmittedScreenTextElement, ...] = ()

    def find(self, element_id: str) -> ScreenTextElement | None:
        return next((element for element in self.elements if element.id == element_id), None)

    def for_model(self) -> ScreenMapData:
        surfaces = [
            ScreenMapSurface(
                label=label[:120],
                ocr_available=index not in self.unavailable_surfaces,
                elements=[],
            )
            for index, label in enumerate(self.surfaces)
        ]
        for element in self.elements:
            surfaces[element.screen_index]["elements"].append(
                _entry_for_model(element, entry_id=element.id),
            )
        return ScreenMapData(surfaces=surfaces, omitted_lines=self.omitted_lines)


def build_screen_text_map(
    captures: Iterable[ScreenTextCapture],
    goal: str,
    text_limit: int = _MAX_LINES,
) -> ScreenTextMap:
    """Keep coordinates local and prefer goal terms while preserving reading order."""
    terms = set(re.findall(r"[^\W_]{2,}", goal.casefold()))
    labels = []
    unavailable = []
    text_candidates = []
    icon_candidates = []
    for index, capture in enumerate(captures):
        screen, lines = capture.screen, capture.lines
        labels.append(screen.label)
        if lines is None or screen.screen_bounds is None:
            unavailable.append(index)
        if screen.screen_bounds is None:
            continue
        left, top, right, bottom = screen.screen_bounds
        width, height = right - left, bottom - top
        seen = set()
        for line in lines or ():
            content = " ".join(line.text.split())
            box = _normalize_box(line.bounds, width, height)
            if not content or box is None:
                continue
            key = content.casefold(), box
            if key in seen:
                continue
            seen.add(key)
            accessibility = capture.accessibility.get(tuple(line.bounds), {})
            accessible_name = accessibility.get("name")
            text_candidates.append(
                ScreenTextElement(
                    "",
                    content,
                    index,
                    box,
                    accessibility_name=(
                        accessible_name
                        if isinstance(accessible_name, str)
                        and accessible_name.casefold() != content.casefold()
                        else None
                    ),
                    accessibility_role=accessibility.get("role"),
                )
            )
        surface_text = [row for row in text_candidates if row.screen_index == index]
        for icon in sorted(capture.icons, key=lambda item: -(item.similarity or 0)):
            x1, y1, x2, y2 = icon.desktop_bounds
            box = _normalize_box((x1 - left, y1 - top, x2 - left, y2 - top), width, height)
            if box is None:
                continue
            if icon.label_source == "ocr" and icon.label:
                if not any(
                    row.text == icon.label and _contains_most(row.box_1000, box)
                    for row in surface_text
                ):
                    row = ScreenTextElement("", icon.label, index, box, label_source="ocr")
                    surface_text.append(row)
                    text_candidates.append(row)
                continue
            if any(_contains_most(box, row.box_1000) for row in surface_text):
                continue
            if any(
                row.screen_index == index and _contains_most(box, row.box_1000)
                for row in icon_candidates
            ):
                continue
            kind = "icon" if icon.label is not None else "unknown"
            icon_candidates.append(
                ScreenTextElement(
                    "",
                    icon.label or icon.category,
                    index,
                    box,
                    kind,
                    icon.similarity,
                    label_source=icon.label_source,
                    alternatives=icon.alternatives,
                    accessibility_role=icon.accessibility_role,
                )
            )

    def reading_order(element):
        left, top, _, _ = element.box_1000
        return element.screen_index, top, left

    def relevance(element):
        labels = " ".join(
            (
                element.text,
                element.accessibility_name or "",
                *(label for label, _ in element.alternatives),
            )
        )
        score = len(terms.intersection(re.findall(r"[^\W_]+", labels.casefold())))
        return element.kind == "unknown", -score, *reading_order(element)

    ranked_text = sorted(text_candidates, key=relevance)
    ranked_icons = sorted(icon_candidates, key=relevance)
    candidates = [*ranked_text[:text_limit], *ranked_icons]
    omitted = [
        *(OmittedScreenTextElement(row, "text_entry_limit") for row in ranked_text[text_limit:]),
    ]
    selected = []
    total_entries = len(text_candidates) + len(icon_candidates)
    empty_map = ScreenTextMap(tuple(labels), (), total_entries, tuple(unavailable)).for_model()
    remaining = max(4200, text_limit * _MAX_MAP_CHARACTERS_PER_ENTRY) - len(
        json.dumps(
            empty_map,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
    for candidate in sorted(candidates, key=relevance):
        cost = 1 + len(
            json.dumps(
                _entry_for_model(candidate, entry_id="e99"),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        if candidate.kind != "text" or cost <= remaining:
            selected.append(candidate)
            remaining -= cost
        else:
            omitted.append(OmittedScreenTextElement(candidate, "character_budget"))
    selected.sort(key=reading_order)
    elements = tuple(
        ScreenTextElement(
            f"e{number}",
            row.text,
            row.screen_index,
            row.box_1000,
            row.kind,
            row.similarity,
            label_source=row.label_source,
            alternatives=row.alternatives,
            accessibility_name=row.accessibility_name,
            accessibility_role=row.accessibility_role,
        )
        for number, row in enumerate(selected, 1)
    )
    return ScreenTextMap(
        surfaces=tuple(labels),
        elements=elements,
        omitted_lines=total_entries - len(elements),
        unavailable_surfaces=tuple(unavailable),
        omitted_elements=tuple(omitted),
    )


def _normalize_box(bounds, width, height):
    x1, y1, x2, y2 = bounds
    if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
        return None
    return (
        floor(x1 * 1000 / width),
        floor(y1 * 1000 / height),
        ceil(x2 * 1000 / width),
        ceil(y2 * 1000 / height),
    )


def _contains_most(first, second) -> bool:
    left, top, right, bottom = first
    x1, y1, x2, y2 = second
    overlap = max(0, min(right, x2) - max(left, x1)) * max(0, min(bottom, y2) - max(top, y1))
    return overlap >= (right - left) * (bottom - top) * 0.8
