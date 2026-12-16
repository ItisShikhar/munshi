"""User-visible request lifecycle states."""

from enum import StrEnum


class InteractionState(StrEnum):
    """Finite states for one voice request and its automatic reset path."""

    IDLE = "idle"
    PREPARING = "preparing"
    LISTENING = "listening"
    CANCELLING = "cancelling"
    PROCESSING = "processing"
    COOLDOWN = "cooldown"
