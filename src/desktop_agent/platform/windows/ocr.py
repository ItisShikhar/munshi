"""Windows OCR on an unscaled in-memory window capture."""

import asyncio
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from time import perf_counter

from desktop_agent.domain.screen_capture import NativeOcrResult
from desktop_agent.domain.screen_capture import OcrLine as OcrLine


@dataclass(frozen=True, slots=True)
class OcrObservation:
    image_size: tuple[int, int]
    desktop_bounds: tuple[int, int, int, int]
    lines: tuple[OcrLine, ...]
    available_languages: tuple[str, ...]
    used_languages: tuple[str, ...]
    unavailable_languages: tuple[str, ...]
    elapsed_ms: int


def ocr_capabilities() -> dict[str, object]:
    """Report local OCR availability without capturing or reading screen content."""
    try:
        from winrt.windows.media.ocr import OcrEngine

        languages = [item.language_tag for item in OcrEngine.available_recognizer_languages]
        engine = OcrEngine.try_create_from_user_profile_languages()
        return {
            "available": bool(languages),
            "available_languages": languages,
            "default_language": engine.recognizer_language.language_tag if engine else None,
            "maximum_image_dimension": OcrEngine.max_image_dimension,
            "input": "native_resolution_image_with_empty_result_upscale_retry",
            "outputs": ["matching_text", "bounds"],
        }
    except (ImportError, OSError, RuntimeError):
        return {"available": False, "available_languages": [], "default_language": None}


def recognize_native_window(
    handle: int, languages: tuple[str, ...] = (), *, show_border: bool = True
) -> OcrObservation:
    """Capture a fresh window frame and read it without resizing or encoding it."""
    from desktop_agent.platform.windows.graphics_capture import (
        capture_window_frame,
        visible_frame_bounds,
    )

    started = perf_counter()
    image, bounds = capture_window_frame(handle, show_border=show_border)
    try:
        lines, available, used, unavailable = recognize_image(image, languages)
        if visible_frame_bounds(handle) != bounds:
            raise RuntimeError("window_changed_during_ocr")
        return OcrObservation(
            image.size,
            bounds,
            lines,
            available,
            used,
            unavailable,
            round((perf_counter() - started) * 1000),
        )
    finally:
        image.close()


def recognize_image(
    image, languages: tuple[str, ...] = (), *, _allow_upscale: bool = True
) -> NativeOcrResult:
    """Return image-relative word rectangles and language availability."""
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import Buffer

    available = tuple(lang.language_tag for lang in OcrEngine.available_recognizer_languages)
    engines = []
    unavailable = []
    if languages:
        for tag in dict.fromkeys(languages):
            try:
                engine = OcrEngine.try_create_from_language(Language(tag))
            except (ValueError, OSError):
                engine = None
            if engine is None:
                unavailable.append(tag)
            else:
                engines.append(engine)
    else:
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is not None:
            engines.append(engine)
    if not engines:
        return (), available, (), tuple(unavailable)
    if max(image.size) > OcrEngine.max_image_dimension:
        raise ValueError("ocr_image_exceeds_windows_limit")

    pixels = image.convert("RGBA").tobytes("raw", "BGRA")
    buffer = Buffer(len(pixels))
    buffer.length = len(pixels)
    memoryview(buffer)[:] = pixels
    bitmap = SoftwareBitmap(BitmapPixelFormat.BGRA8, *image.size, BitmapAlphaMode.IGNORE)
    bitmap.copy_from_buffer(buffer)

    async def run():
        result = []
        for engine in engines:
            recognition = await engine.recognize_async(bitmap)
            language = engine.recognizer_language.language_tag
            for line in recognition.lines:
                words = list(line.words)
                if not words:
                    continue
                boxes = [word.bounding_rect for word in words]
                rect = (
                    int(min(box.x for box in boxes)),
                    int(min(box.y for box in boxes)),
                    int(max(box.x + box.width for box in boxes)),
                    int(max(box.y + box.height for box in boxes)),
                )
                result.append(OcrLine(line.text, rect, language))
        return tuple(result)

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            lines = asyncio.run(run())
        else:
            with ThreadPoolExecutor(max_workers=1) as executor:
                lines = executor.submit(lambda: asyncio.run(run())).result()
        if not lines and _allow_upscale and max(image.size) * 2 <= OcrEngine.max_image_dimension:
            from PIL import Image

            with image.resize(
                (image.width * 2, image.height * 2), Image.Resampling.LANCZOS
            ) as enlarged:
                larger, _, _, _ = recognize_image(enlarged, languages, _allow_upscale=False)
            lines = tuple(
                OcrLine(
                    line.text,
                    (
                        line.bounds[0] // 2,
                        line.bounds[1] // 2,
                        math.ceil(line.bounds[2] / 2),
                        math.ceil(line.bounds[3] / 2),
                    ),
                    line.language,
                )
                for line in larger
            )
        return (
            lines,
            available,
            tuple(e.recognizer_language.language_tag for e in engines),
            tuple(unavailable),
        )
    finally:
        bitmap.close()
