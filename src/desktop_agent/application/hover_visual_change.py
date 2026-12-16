"""Compare pixels around a hover using local, unannotated captures."""

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw

from desktop_agent.application.previous_pointer_context import PreviousPointerAction
from desktop_agent.domain.screen_capture import CapturedScreen


@dataclass(frozen=True, slots=True)
class HoverChange:
    status: str
    reason: str
    changed_fraction: float | None = None


def compare_hover_region(
    previous: tuple[CapturedScreen, ...],
    current: tuple[CapturedScreen, ...],
    pointer: PreviousPointerAction | None,
    window_bounds: tuple[int, int, int, int],
    *,
    open_screen=None,
) -> HoverChange:
    """Report pixel evidence, without claiming what caused an observed change."""
    if pointer is None or pointer.kind != "hover" or pointer.intervening_actions:
        return HoverChange("unavailable", "hover_context_unavailable")
    if pointer.window_bounds != window_bounds:
        return HoverChange("unavailable", "window_geometry_changed")
    matches = [
        (a, b)
        for a in previous
        for b in current
        if a.screen_bounds is not None
        and a.screen_bounds == b.screen_bounds
        and (
            (a.width, a.height) == (b.width, b.height)
            or (open_screen is not None and not b.image_bytes and b.snapshot_id)
        )
        and a.capture_backend == b.capture_backend
        and a.capture_backend != "unknown"
    ]
    if len(matches) != 1:
        return HoverChange("unavailable", "capture_geometry_or_backend_changed")
    before, after = matches[0]
    left, top, right, bottom = before.screen_bounds
    x1, y1, x2, y2 = pointer.rectangle
    if not (left <= x1 < x2 <= right and top <= y1 < y2 <= bottom):
        return HoverChange("unavailable", "target_outside_capture")
    sx, sy = before.width / (right - left), before.height / (bottom - top)
    margin_x = max(8, round((x2 - x1) * sx * 0.2))
    margin_y = max(8, round((y2 - y1) * sy * 0.2))
    box = (
        max(0, round((x1 - left) * sx) - margin_x),
        max(0, round((y1 - top) * sy) - margin_y),
        min(before.width, round((x2 - left) * sx) + margin_x),
        min(before.height, round((y2 - top) * sy) + margin_y),
    )
    if open_screen is None:

        def open_screen(screen):
            return Image.open(BytesIO(screen.image_bytes))

    try:
        with open_screen(before) as a, open_screen(after) as b:
            if a.size != (before.width, before.height) or b.size != (after.width, after.height):
                return HoverChange("unavailable", "image_dimensions_changed")
            first = a.crop(box).convert("RGB")
            if b.size == a.size:
                second = b.crop(box).convert("RGB")
            else:
                scale_x, scale_y = b.width / a.width, b.height / a.height
                native_box = (
                    box[0] * scale_x,
                    box[1] * scale_y,
                    box[2] * scale_x,
                    box[3] * scale_y,
                )
                with b.resize(first.size, Image.Resampling.LANCZOS, box=native_box) as resized:
                    second = resized.convert("RGB")
            difference = ImageChops.difference(first, second)
            # A channel difference above 30 reduces sensitivity to WebP noise.
            channels = difference.split()
            maximum = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
            changed = maximum.point(lambda value: 255 if value > 30 else 0)
            # Exclude a small area at the pointer tip; captures may include the cursor.
            px = round((pointer.point[0] - left) * sx) - box[0]
            py = round((pointer.point[1] - top) * sy) - box[1]
            mask = Image.new("L", changed.size, 255)
            ImageDraw.Draw(mask).rectangle((px - 8, py - 8, px + 16, py + 20), fill=0)
            usable = mask.histogram()[255]
            if usable < 64 or usable < changed.width * changed.height / 2:
                return HoverChange("unavailable", "cursor_masks_target")
            count = ImageChops.multiply(changed, mask).histogram()[255]
            fraction = count / usable
            return HoverChange(
                "changed" if count >= 8 and fraction >= 0.01 else "unchanged",
                "pixel_comparison",
                round(fraction, 4),
            )
    except (OSError, ValueError, ZeroDivisionError):
        return HoverChange("unavailable", "image_comparison_failed")
