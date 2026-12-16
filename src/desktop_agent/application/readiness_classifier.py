"""Local classifier interface for app launch readiness."""

from dataclasses import dataclass
from typing import Protocol

from PIL import Image


@dataclass(frozen=True, slots=True)
class ReadinessClassification:
    ready: bool | None
    margin: float
    tile_count: int


class ReadinessClassifierUnavailable(RuntimeError):
    """The local model or its reference data could not be used."""


class ReadinessClassifier(Protocol):
    def classify(self, model: str, image: Image.Image) -> ReadinessClassification: ...
