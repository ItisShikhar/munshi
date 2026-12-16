"""Result of matching a requested desktop action to one fresh UI Automation control."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ControlSelection:
    """A Decision-1 selection or an explicit abstention."""

    target_id: str | None
    probability: float | None
    confidence: float | None

    @property
    def selected(self) -> bool:
        return self.target_id is not None
