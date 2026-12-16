"""Annotate screenshot targets for visual verification."""

from dataclasses import replace
from math import ceil, floor


def mark_target_on_capture(screen, rectangle, *, padding_pixels: int = 6):
    """Frame target bounds outside the control in the captured image."""
    import pyvips

    if padding_pixels < 2:
        raise ValueError("Target frame padding must leave room for its outline")
    left, top, right, bottom = screen.screen_bounds
    x1, y1, x2, y2 = rectangle
    if not (left <= x1 < x2 <= right and top <= y1 < y2 <= bottom):
        raise ValueError("Target rectangle is outside the captured desktop bounds")
    image = pyvips.Image.new_from_buffer(screen.image_bytes, "").copy_memory()
    if image.bands > 3:
        image = image.extract_band(0, n=3).copy_memory()
    scale_x = image.width / (right - left)
    scale_y = image.height / (bottom - top)
    target_left = floor((x1 - left) * scale_x)
    target_top = floor((y1 - top) * scale_y)
    target_right = ceil((x2 - left) * scale_x)
    target_bottom = ceil((y2 - top) * scale_y)
    color = [255, 0, 180]
    line_width = 2
    horizontal_left = max(0, target_left - padding_pixels)
    horizontal_right = min(image.width - 1, target_right + padding_pixels)
    vertical_top = max(0, target_top - padding_pixels)
    vertical_bottom = min(image.height - 1, target_bottom + padding_pixels)

    # Draw each side only when there is space outside the proposed bounds. This
    # keeps even tiny hover controls visible to the verifier.
    if target_top - padding_pixels >= 0:
        image.draw_rect(
            color,
            horizontal_left,
            target_top - padding_pixels,
            horizontal_right - horizontal_left + 1,
            line_width,
            fill=True,
        )
    if target_bottom + padding_pixels < image.height:
        image.draw_rect(
            color,
            horizontal_left,
            target_bottom + padding_pixels,
            horizontal_right - horizontal_left + 1,
            min(line_width, image.height - target_bottom - padding_pixels),
            fill=True,
        )
    if target_left - padding_pixels >= 0:
        image.draw_rect(
            color,
            target_left - padding_pixels,
            vertical_top,
            line_width,
            vertical_bottom - vertical_top + 1,
            fill=True,
        )
    if target_right + padding_pixels < image.width:
        image.draw_rect(
            color,
            target_right + padding_pixels,
            vertical_top,
            min(line_width, image.width - target_right - padding_pixels),
            vertical_bottom - vertical_top + 1,
            fill=True,
        )
    output = image.write_to_buffer(".webp", Q=90)
    return replace(
        screen,
        label="Target close-up: magenta frame marks the proposed control bounds",
        image_bytes=bytes(output),
        mime_type="image/webp",
    )
