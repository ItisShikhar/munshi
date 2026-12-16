"""Read useful, window-bound accessibility names for screen-map candidates."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

_ACTIONABLE = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "edit",
        "hyperlink",
        "listitem",
        "menuitem",
        "radiobutton",
        "splitbutton",
        "tabitem",
        "treeitem",
    }
)
_GENERIC = frozenset({"button", "icon", "image", "control", "text", "unknown", "item"})


@contextmanager
def _com_apartment():
    try:
        import pythoncom
    except ImportError:
        yield
        return
    initialized = False
    try:
        pythoncom.CoInitialize()
        initialized = True
        yield
    finally:
        if initialized:
            pythoncom.CoUninitialize()


def accessibility_for_boxes(observer, session, snapshot, boxes, *, actionable_only=True):
    """Return verified UIA names keyed by bounding box; unavailable data is omitted."""
    if observer is None or snapshot.identity is None or not boxes:
        return {}
    identity = snapshot.identity

    def read(bounds):
        left, top, right, bottom = bounds
        if right <= left or bottom <= top:
            return bounds, None
        point = ((left + right) // 2, (top + bottom) // 2)

        def query():
            with _com_apartment():
                hit = observer.element_at_point(point)
                if not isinstance(hit, dict):
                    return None
                name = " ".join(str(hit.get("name") or "").split())[:96]
                role = str(hit.get("role") or "").strip()
                rectangle = hit.get("rectangle")
                if (
                    not name
                    or name.casefold() in _GENERIC
                    or role.casefold() not in _ACTIONABLE | {"text"}
                    or hit.get("enabled") is not True
                    or not isinstance(rectangle, (tuple, list))
                    or len(rectangle) != 4
                ):
                    return None
                x1, y1, x2, y2 = rectangle
                width, height = x2 - x1, y2 - y1
                if (
                    not (x1 <= point[0] < x2 and y1 <= point[1] < y2)
                    or width <= 0
                    or height <= 0
                    or width > 600
                    or height > 300
                ):
                    return None
                owns = getattr(observer, "surface_owns_point", None)
                belongs = bool(callable(owns) and owns(identity, point) is True)
                if not belongs:
                    relation = getattr(observer, "uia_element_belongs_to_window_at_point", None)
                    pid = int(hit.get("process_id") or 0)
                    belongs = bool(
                        pid and callable(relation) and relation(point, identity, pid) is True
                    )
                return {"name": name, "role": role, "bounds": tuple(rectangle)} if belongs else None

        try:
            # Share point tests between overlapping OCR and icon candidates on this snapshot.
            result = session.snapshots.derive(snapshot, ("screen_map_uia", point), query)
        except Exception:
            result = None
        if result:
            x1, y1, x2, y2 = result["bounds"]
            if (actionable_only and result["role"].casefold() not in _ACTIONABLE) or (x2 - x1) * (
                y2 - y1
            ) > (right - left) * (bottom - top) * 16:
                result = None
        return bounds, result

    unique = list(dict.fromkeys(tuple(box) for box in boxes))
    with ThreadPoolExecutor(max_workers=min(4, len(unique))) as pool:
        return {bounds: result for bounds, result in pool.map(read, unique) if result is not None}
