"""Monitor-aware timing for pointer-following overlays."""


def interval_for_refresh(refresh: float) -> int:
    """Approximate display refresh with Qt's millisecond timers, capped at 240 Hz."""
    if not isinstance(refresh, (int, float)) or not 30 <= refresh <= 500:
        refresh = 60.0
    return max(4, min(33, round(1000 / refresh)))
