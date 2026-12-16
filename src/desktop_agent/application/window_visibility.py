"""Geometry helpers for exposing an offscreen window target."""


def target_is_on_display(
    point: tuple[int, int],
    displays: tuple[tuple[int, int, int, int], ...],
) -> bool:
    """Check individual display rectangles, including gaps in the virtual desktop."""
    x, y = point
    return any(left <= x < right and top <= y < bottom for left, top, right, bottom in displays)


def window_is_fully_visible(
    bounds: tuple[int, int, int, int],
    displays: tuple[tuple[int, int, int, int], ...],
) -> bool:
    """Check full coverage by the union of monitors, including staggered layouts."""
    left, top, right, bottom = bounds
    if right <= left or bottom <= top:
        return False
    x_edges = sorted(
        {left, right, *(max(left, min(right, x)) for d in displays for x in (d[0], d[2]))}
    )
    y_edges = sorted(
        {top, bottom, *(max(top, min(bottom, y)) for d in displays for y in (d[1], d[3]))}
    )
    return all(
        target_is_on_display((x1, y1), displays)
        for x1, x2 in zip(x_edges, x_edges[1:], strict=False)
        if x1 < x2
        for y1, y2 in zip(y_edges, y_edges[1:], strict=False)
        if y1 < y2
    )


def fit_window_to_display(
    bounds: tuple[int, int, int, int],
    displays: tuple[tuple[int, int, int, int], ...],
) -> tuple[int, int, int, int]:
    """Choose the nearest display and fit the window, moving before resizing."""
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise ValueError("Invalid window bounds")
    candidates = []
    for dl, dt, dr, db in displays:
        if dr <= dl or db <= dt:
            continue
        w, h = min(width, dr - dl), min(height, db - dt)
        x, y = max(dl, min(left, dr - w)), max(dt, min(top, db - h))
        resized = w != width or h != height
        distance = (x - left) ** 2 + (y - top) ** 2
        candidates.append((resized, distance, (x, y, x + w, y + h)))
    if not candidates:
        raise ValueError("No usable display")
    return min(candidates)[2]
