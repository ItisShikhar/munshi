"""Trusted application-choice results produced after request planning."""

from dataclasses import dataclass
from enum import StrEnum


class ApplicationSelectionStatus(StrEnum):
    """Outcome categories when resolving an explicitly requested application."""

    SELECTED = "selected"
    NO_MATCH = "no_match"


@dataclass(frozen=True, slots=True)
class ApplicationSelection:
    """A model-selected catalog name, never an executable path or package ID."""

    status: ApplicationSelectionStatus
    application_name: str | None
    probability: float | None
    confidence: float | None
    model_id: str
    candidate_count: int
