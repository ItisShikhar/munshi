"""Prepare local before-and-after evidence for a visual planning step."""

from dataclasses import replace

from desktop_agent.domain.screen_capture import CapturedScreen


def resize_previous_screen(screen: CapturedScreen, max_edge: int = 640) -> CapturedScreen:
    """Preserve the whole pre-action view, downscaling it without upscaling."""
    if max_edge < 1 or screen.width < 1 or screen.height < 1:
        raise ValueError("Invalid previous screenshot dimensions")
    import pyvips

    image = pyvips.Image.new_from_buffer(screen.image_bytes, "")
    if (image.width, image.height) != (screen.width, screen.height):
        raise ValueError("Previous screenshot metadata does not match its pixels")
    scale = min(1.0, max_edge / max(image.width, image.height))
    if scale < 1:
        image = image.resize(scale, kernel="lanczos3")
    return replace(
        screen,
        label="Full app view captured before the last action",
        file_name="before-last-action.webp",
        width=image.width,
        height=image.height,
        mime_type="image/webp",
        image_bytes=bytes(image.write_to_buffer(".webp", Q=90, effort=1)),
    )


def prepare_visual_change_context(
    previous: tuple[CapturedScreen, ...],
    current: tuple[CapturedScreen, ...],
    action_point: tuple[int, int] | None,
    *,
    include_previous_image: bool = True,
) -> tuple[tuple[CapturedScreen, ...], str, str]:
    """Return optional previous visual evidence without interpreting screen changes."""
    if not previous:
        return (), "No previous action image is available.", "none"
    if action_point is None:
        candidates = [
            s
            for s in previous
            if any(
                s.screen_bounds == c.screen_bounds and (s.width, s.height) == (c.width, c.height)
                for c in current
            )
        ]
        if len(candidates) != 1:
            return previous, "The previous action position is unknown.", "full_no_point"
    else:
        x, y = action_point
        candidates = [
            s
            for s in previous
            if s.screen_bounds
            and s.screen_bounds[0] <= x < s.screen_bounds[2]
            and s.screen_bounds[1] <= y < s.screen_bounds[3]
        ]
    if not candidates:
        return previous, "The action is outside the previous images.", "full_no_match"
    before = min(candidates, key=lambda s: s.width * s.height)
    after = next(
        (
            s
            for s in current
            if s.screen_bounds == before.screen_bounds
            and (s.width, s.height) == (before.width, before.height)
        ),
        None,
    )
    if after is None:
        return previous, "Capture geometry or scope changed.", "full_geometry_changed"
    summary = "Use the current screen and action history to assess the result."
    if not include_previous_image:
        return (), summary, "previous_image_bypassed"
    if action_point is None:
        return previous, summary, "full_no_point"
    try:
        import pyvips

        left, top, right, bottom = before.screen_bounds
        px = round((x - left) * before.width / (right - left))
        py = round((y - top) * before.height / (bottom - top))
        crop_width, crop_height = min(384, before.width), min(384, before.height)
        cx = max(0, min(before.width - crop_width, px - crop_width // 2))
        cy = max(0, min(before.height - crop_height, py - crop_height // 2))
        image = pyvips.Image.new_from_buffer(before.image_bytes, "")
        cropped = image.crop(cx, cy, crop_width, crop_height)
        bounds = (
            left + round(cx * (right - left) / before.width),
            top + round(cy * (bottom - top) / before.height),
            left + round((cx + crop_width) * (right - left) / before.width),
            top + round((cy + crop_height) * (bottom - top) / before.height),
        )
        result = replace(
            before,
            label="Previous action area",
            width=crop_width,
            height=crop_height,
            screen_bounds=bounds,
            image_bytes=bytes(cropped.write_to_buffer(".webp", Q=90, effort=1)),
            mime_type="image/webp",
        )
        return (result,), summary, "action_crop"
    except Exception:
        return previous, summary + " Previous action crop was unavailable.", "full_crop_failed"
