"""Screen-aware pointer paths and bounded animation curves."""

from collections import deque
from math import cos, exp, hypot, pi, sin


def arc_control_point(
    start: tuple[int, int],
    end: tuple[int, int],
    monitors: list[tuple[int, int, int, int]],
    *,
    bend: float = 0.4,
) -> tuple[float, float]:
    """Return a quadratic curve control point contained by a shared monitor."""
    middle_x = (start[0] + end[0]) / 2
    middle_y = (start[1] + end[1]) / 2
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = hypot(dx, dy)
    shared = next(
        (rect for rect in monitors if _contains(rect, start) and _contains(rect, end)), None
    )
    if not length or shared is None:
        return middle_x, middle_y
    left, top, right, bottom = shared
    offset = min(length * max(0, bend), (bottom - top) * 0.22)
    return (
        max(left, min(right - 1, middle_x + dy / length * offset)),
        max(top, min(bottom - 1, middle_y - dx / length * offset)),
    )


def point_on_arc(
    start: tuple[int, int],
    end: tuple[int, int],
    control: tuple[float, float],
    progress: float,
) -> tuple[int, int]:
    """Return a point on the quadratic arc for an eased progress value."""
    t = max(0.0, min(1.0, progress))
    return tuple(
        round((1 - t) ** 2 * start[axis] + 2 * (1 - t) * t * control[axis] + t**2 * end[axis])
        for axis in range(2)
    )


def easing_value(name: str, value: float) -> float:
    """Map progress to a position within the current path segment."""
    t = max(0.0, min(1.0, value))
    if t in (0.0, 1.0):
        return t
    if name == "ease_in":
        result = t * t
    elif name == "ease_out":
        result = 1 - (1 - t) ** 2
    elif name == "ease_in_out":
        result = t * t * (3 - 2 * t)
    elif name == "cubic":
        result = 4 * t**3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2
    elif name in {"spring", "ease_out_spring"}:
        result = 1 - exp(-6 * t) * cos(9 * t)
    elif name in {"elastic", "ease_out_elastic"}:
        result = 2 ** (-10 * t) * sin((t * 10 - 0.75) * (2 * pi / 3)) + 1
    else:
        result = t
    return max(0.0, min(1.0, result))


def _contains(rect: tuple[int, int, int, int], point: tuple[int, int]) -> bool:
    return rect[0] <= point[0] < rect[2] and rect[1] <= point[1] < rect[3]


def _crossing_coordinate(low: int, high: int, preferred: int) -> int:
    # Keep away from corners and taskbars when the shared edge has enough room.
    margin = min(80, (high - low) // 4)
    return max(low + margin, min(high - margin, preferred))


def _crossing(a, b, start, end):
    """Return points on either side of a shared horizontal or vertical edge."""
    if a[2] == b[0] or b[2] == a[0]:
        low, high = max(a[1], b[1]), min(a[3], b[3]) - 1
        if low <= high:
            y = _crossing_coordinate(low, high, round((start[1] + end[1]) / 2))
            return ((a[2] - 1, y), (b[0], y)) if a[2] == b[0] else ((a[0], y), (b[2] - 1, y))
    if a[3] == b[1] or b[3] == a[1]:
        low, high = max(a[0], b[0]), min(a[2], b[2]) - 1
        if low <= high:
            x = _crossing_coordinate(low, high, round((start[0] + end[0]) / 2))
            return ((x, a[3] - 1), (x, b[1])) if a[3] == b[1] else ((x, a[1]), (x, b[3] - 1))
    return None


def screen_route(start, end, monitors):
    """Route via shared monitor edges, or return None when no route is known."""
    sources = [i for i, rect in enumerate(monitors) if _contains(rect, start)]
    destinations = {i for i, rect in enumerate(monitors) if _contains(rect, end)}
    if not sources or not destinations:
        return None
    queue = deque((source, []) for source in sources)
    seen = set(sources)
    while queue:
        current, path = queue.popleft()
        if current in destinations:
            return [*path, end]
        for index, rect in enumerate(monitors):
            if index in seen:
                continue
            crossing = _crossing(monitors[current], rect, start, end)
            if crossing is not None:
                seen.add(index)
                queue.append((index, [*path, *crossing]))
    return None
