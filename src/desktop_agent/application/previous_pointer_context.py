"""Represent a past pointer action in a fresh screenshot without hiding controls."""

from dataclasses import dataclass, replace

from desktop_agent.domain.screen_capture import CapturedScreen


@dataclass(frozen=True, slots=True)
class PreviousPointerAction:
    kind: str
    description: str
    point: tuple[int, int]
    rectangle: tuple[int, int, int, int]
    window_bounds: tuple[int, int, int, int]
    intervening_actions: tuple[str, ...] = ()


def prepare_pointer_context(
    screens: tuple[CapturedScreen, ...],
    previous: PreviousPointerAction | None,
    window_bounds: tuple[int, int, int, int],
    mode: str,
) -> tuple[tuple[CapturedScreen, ...], str, str]:
    """Project only onto matching geometry and optionally annotate the current image."""
    if mode == "off" or previous is None:
        return screens, "", "disabled_or_no_pointer"
    if previous.window_bounds != window_bounds:
        return screens, "", "window_geometry_changed"
    x, y = previous.point
    candidates = [
        (i, screen)
        for i, screen in enumerate(screens)
        if screen.screen_bounds
        and screen.screen_bounds[0] <= x < screen.screen_bounds[2]
        and screen.screen_bounds[1] <= y < screen.screen_bounds[3]
    ]
    if len(candidates) != 1:
        return screens, "", "ambiguous_or_missing_screen"
    index, screen = candidates[0]
    left, top, right, bottom = screen.screen_bounds
    norm_x = round((x - left) * 1000 / (right - left), 1)
    norm_y = round((y - top) * 1000 / (bottom - top), 1)
    bx1, by1, bx2, by2 = previous.rectangle
    box = [
        round(max(0, min(1000, (v - origin) * 1000 / size)), 1)
        for v, origin, size in (
            (bx1, left, right - left),
            (by1, top, bottom - top),
            (bx2, left, right - left),
            (by2, top, bottom - top),
        )
    ]
    context = (
        f"Previous pointer action: {previous.kind} on {previous.description!r}; "
        f"actual point in the previous image {index}, normalized 0..1000: [{norm_x}, {norm_y}]; "
        f"previous proposed box projected into that image: {box}. "
        f"Later keyboard actions: {list(previous.intervening_actions)}. "
        "This is historical location on the previous image only; UI content can move or change. It is not "
        "evidence of success and does not limit where to act next."
    )
    if mode == "text":
        return screens, context, "text"
    if mode not in {"point", "region"}:
        return screens, "", "invalid_mode"
    try:
        import pyvips

        image = pyvips.Image.new_from_buffer(screen.image_bytes, "").copy_memory()
        if (image.width, image.height) != (screen.width, screen.height):
            return screens, context, "image_geometry_mismatch_text_only"
        if image.bands > 3:
            image = image.extract_band(0, n=3).copy_memory()
        px = round(norm_x * image.width / 1000)
        py = round(norm_y * image.height / 1000)
        if mode == "point":
            image = image.draw_circle([0, 0, 0], px, py, 10, fill=False)
            image = image.draw_circle([0, 255, 255], px, py, 9, fill=False)
            context += " The cyan ring marks the previous pointer point."
        else:
            x1, y1, x2, y2 = (
                box[0] * image.width / 1000,
                box[1] * image.height / 1000,
                box[2] * image.width / 1000,
                box[3] * image.height / 1000,
            )
            mx, my = max(24, (x2 - x1) * 0.1), max(24, (y2 - y1) * 0.1)
            x1, y1 = max(0, round(x1 - mx)), max(0, round(y1 - my))
            x2, y2 = min(image.width - 1, round(x2 + mx)), min(image.height - 1, round(y2 + my))
            if x2 <= x1 or y2 <= y1:
                return screens, context, "region_unavailable_text_only"
            for inset in range(3):
                if x2 - x1 > inset * 2 and y2 - y1 > inset * 2:
                    image = image.draw_rect(
                        [255, 165, 0],
                        x1 + inset,
                        y1 + inset,
                        x2 - x1 + 1 - inset * 2,
                        y2 - y1 + 1 - inset * 2,
                        fill=False,
                    )
            context += " The orange outline marks an expanded previous proposal area."
        encoded = bytes(image.write_to_buffer(".webp", Q=90, effort=1))
        name = f"previous-pointer-{mode}-{screen.file_name.rsplit('.', 1)[0]}.webp"
        marked = replace(screen, image_bytes=encoded, mime_type="image/webp", file_name=name)
        output = list(screens)
        output[index] = marked
        return tuple(output), context, mode
    except Exception:
        return screens, context, "annotation_failed_text_only"


def add_coordinate_grid(
    screens: tuple[CapturedScreen, ...],
) -> tuple[tuple[CapturedScreen, ...], tuple[int, ...]]:
    """Draw a fine 0..1000 coordinate guide without changing image bounds.

    Grid lines are spaced 25 pixels apart in the submitted image. Numeric labels
    remain at 100-pixel intervals and show normalized 0..1000 coordinates so
    they map directly to the model's target-box coordinate system.
    """
    try:
        import pyvips
    except ImportError:
        return screens, ()
    result = list(screens)
    applied = []
    for index, screen in enumerate(screens):
        try:
            image = pyvips.Image.new_from_buffer(screen.image_bytes, "").copy_memory()
            if (image.width, image.height) != (screen.width, screen.height):
                continue
            if image.bands > 3:
                image = image.extract_band(0, n=3).copy_memory()
            w, h = image.width, image.height
            font = max(9, min(13, round(min(w, h) * 0.015)))
            minor_lines = []
            major_lines = []
            labels = []
            for x in range(25, w, 25):
                target = major_lines if x % 100 == 0 else minor_lines
                target.append(f'<path d="M{x} 0 V{h}" />')
                if x % 100 == 0:
                    label = round(x * 1000 / w)
                    labels.append(f'<text x="{x + 2}" y="{font + 1}">{label}</text>')
            for y in range(25, h, 25):
                target = major_lines if y % 100 == 0 else minor_lines
                target.append(f'<path d="M0 {y} H{w}" />')
                if y % 100 == 0:
                    label = round(y * 1000 / h)
                    labels.append(f'<text x="1" y="{min(h - 1, y + font)}">{label}</text>')
            minor_grid = "".join(minor_lines)
            major_grid = "".join(major_lines)
            grid_labels = "".join(labels)
            svg = (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
                f'<g stroke="#ffd200" stroke-opacity="0.15" stroke-width="0.6" fill="none">{minor_grid}</g>'
                f'<g stroke="#ffd200" stroke-opacity="0.28" stroke-width="1" fill="none">{major_grid}</g>'
                f'<g font-family="sans-serif" font-size="{font}" fill="#ffd200" fill-opacity="0.85" '
                f'stroke="#000000" stroke-opacity="0.7" stroke-width="0.5" paint-order="stroke">{grid_labels}</g></svg>'
            )
            overlay = pyvips.Image.new_from_buffer(svg.encode("utf-8"), "")
            encoded = bytes(
                image.composite2(overlay, "over").write_to_buffer(".webp", Q=90, effort=1)
            )
            result[index] = replace(
                screen,
                image_bytes=encoded,
                mime_type="image/webp",
                file_name=f"grid-{screen.file_name.rsplit('.', 1)[0]}.webp",
            )
            applied.append(index)
        except Exception:
            continue
    return tuple(result), tuple(applied)
