"""Capture focused windows or individual Windows displays as bounded images."""

import ctypes
import json
import logging
import os
import platform
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from threading import Lock
from typing import Any

from desktop_agent.application.errors import ScreenCaptureError
from desktop_agent.domain.screen_capture import CapturedScreen, ScreenCaptureTarget


class WindowsScreenCapture:
    """Capture the screen context selected by settings and the spoken request."""

    _IMAGE_SCALE = 0.5
    _MIN_LANDSCAPE_SIZE = (960, 540)
    _MIN_PORTRAIT_SIZE = (540, 960)
    _MAX_LANDSCAPE_SIZE = (1600, 900)
    _MAX_PORTRAIT_SIZE = (900, 1600)
    _WEBP_QUALITY = 90
    _WEBP_METHOD = 0
    _JPEG_FALLBACK_QUALITY = 82
    native_window_capture_backend = "windows_graphics_capture"

    def __init__(self) -> None:
        self._show_capture_privacy_indicators = lambda: True
        self._companion_activity_callback = None
        self._capture_workers = ThreadPoolExecutor(
            max_workers=8, thread_name_prefix="desktop-agent-display"
        )

    def close(self) -> None:
        """Release reusable display-processing threads when the application exits."""
        self._capture_workers.shutdown(wait=False)

    def set_privacy_indicator_provider(self, provider: Callable[[], bool]) -> None:
        self._show_capture_privacy_indicators = provider

    def set_companion_activity_callback(self, callback: Callable[[], None]) -> None:
        self._companion_activity_callback = callback

    def _notify_capture_started(self) -> None:
        callback = getattr(self, "_companion_activity_callback", None)
        if callback is not None:
            try:
                callback()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Capture activity notification failed", exc_info=True
                )

    def recognize_window_text(self, handle: int, languages: tuple[str, ...] = ()):
        """Run local OCR before the resized model-image pipeline."""
        self._notify_capture_started()
        from desktop_agent.platform.windows.ocr import recognize_native_window

        return recognize_native_window(
            handle, languages, show_border=self._show_capture_privacy_indicators()
        )

    @staticmethod
    def launch_readiness_blocker(handle: int) -> str | None:
        """Return a local reason to wait before sampling the target window."""
        from ctypes import wintypes

        import pywintypes
        import win32con
        import win32gui

        try:
            is_hung = ctypes.WinDLL("user32").IsHungAppWindow
            is_hung.argtypes = (wintypes.HWND,)
            is_hung.restype = wintypes.BOOL
            if is_hung(handle):
                return "window_hung"
        except (AttributeError, OSError):
            # This Windows function may be unavailable. The cursor check still applies.
            pass

        try:
            flags, cursor, point = win32gui.GetCursorInfo()
            if not cursor or not flags & win32con.CURSOR_SHOWING:
                return None
            busy_cursors = (
                win32gui.LoadCursor(0, win32con.IDC_WAIT),
                win32gui.LoadCursor(0, win32con.IDC_APPSTARTING),
            )
            if cursor in busy_cursors:
                hovered = win32gui.WindowFromPoint(point)
                if hovered and win32gui.GetAncestor(hovered, win32con.GA_ROOT) == handle:
                    return "busy_cursor"
        except pywintypes.error:
            # Cursor state may be inaccessible, for example on a different input desktop.
            pass
        return None

    def capture_native_window(self, handle: int):
        """Return an owned native-resolution image and physical desktop bounds."""
        self._notify_capture_started()
        from desktop_agent.application.usage_context import launch_trace_context
        from desktop_agent.platform.windows.graphics_capture import capture_window_frame

        trace = launch_trace_context.get()
        started = time.perf_counter()
        try:
            image, bounds = capture_window_frame(
                handle, show_border=self._show_capture_privacy_indicators()
            )
        except Exception as exc:
            if trace:
                trace(
                    "launch_capture_frame",
                    status="error",
                    error_type=type(exc).__name__,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )
            raise
        if trace:
            trace(
                "launch_capture_frame",
                status="ok",
                bounds=bounds,
                width=image.width,
                height=image.height,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        started = time.perf_counter()
        black = self._looks_black(image)
        if trace:
            trace(
                "launch_capture_blank_check",
                status="blank" if black else "ok",
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        if black:
            image.close()
            raise ScreenCaptureError("Windows Graphics Capture returned a blank frame.")
        return image, bounds

    def capture_native_displays(self):
        """Capture the virtual desktop once and return owned native display crops."""
        self._notify_capture_started()
        from PIL import ImageGrab

        displays = self._display_bounds()
        if not displays:
            raise ScreenCaptureError("No displays are available.")
        origin_x = min(bounds[0] for bounds, _ in displays)
        origin_y = min(bounds[1] for bounds, _ in displays)
        desktop = ImageGrab.grab(all_screens=True, include_layered_windows=True)
        images = []
        try:
            expected_size = (
                max(bounds[2] for bounds, _ in displays) - origin_x,
                max(bounds[3] for bounds, _ in displays) - origin_y,
            )
            if desktop.size != expected_size:
                raise ScreenCaptureError(
                    "Desktop capture dimensions do not match display geometry."
                )
            for bounds, _ in displays:
                left, top, right, bottom = bounds
                image = desktop.crop(
                    (left - origin_x, top - origin_y, right - origin_x, bottom - origin_y)
                )
                if self._looks_black(image):
                    image.close()
                    raise ScreenCaptureError("A display capture was blank.")
                images.append((image, bounds))
            return images
        except Exception:
            for image, _ in images:
                image.close()
            raise
        finally:
            desktop.close()

    def recognize_native_image(self, image, languages: tuple[str, ...] = ()):
        from desktop_agent.platform.windows.ocr import recognize_image

        return recognize_image(image, languages)

    def encode_native_image(self, image, bounds, *, timing_callback=None):
        """Consume a copy and create the model's resized encoded image."""
        return self._encode_image(
            image,
            "Snapshot",
            "snapshot.webp",
            screen_bounds=bounds,
            timing_callback=timing_callback,
        )

    @classmethod
    def environment_context(cls) -> str:
        """Return compact, locally collected OS and monitor facts for model prompts."""
        from desktop_agent.platform.windows.ocr import ocr_capabilities

        try:
            displays = [
                {
                    "width": rectangle[2] - rectangle[0],
                    "height": rectangle[3] - rectangle[1],
                    "primary": is_primary,
                }
                for rectangle, is_primary in cls._display_bounds()
            ]
        except Exception:
            displays = []
        return json.dumps(
            {
                "os": platform.system(),
                "os_release": platform.release(),
                "monitors": displays,
                "monitor_count": len(displays),
                "local_ocr": ocr_capabilities(),
            },
            ensure_ascii=True,
            separators=(",", ":"),
        )

    def capture_window(self, handle: int) -> CapturedScreen:
        """Capture a window by HWND, including content hidden behind other windows."""
        self._notify_capture_started()
        if os.name != "nt":
            raise ScreenCaptureError("Screen capture is available only on Windows.")
        from ctypes import wintypes

        from desktop_agent.platform.windows.graphics_capture import capture_window_frame

        try:
            image, bounds = capture_window_frame(
                handle, show_border=self._show_capture_privacy_indicators()
            )
            if self._looks_black(image):
                image.close()
                raise ScreenCaptureError("Windows Graphics Capture returned a blank frame.")
            screen = self._encode_image(
                image,
                "Target app window (window capture)",
                "target-app-window.webp",
                screen_bounds=bounds,
            )
            return replace(screen, capture_backend="windows_graphics_capture")
        except Exception as exc:
            fallback_reason = f"{type(exc).__name__}: {str(exc)[:200]}"

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        bounds = self._foreground_window_bounds(user32, wintypes, handle)
        try:
            screen = self._capture_window(
                handle,
                screen_bounds=bounds,
                label="Target app window (window capture)",
                file_name="target-app-window.webp",
                require_exact_bounds=True,
            )
        except Exception as exc:
            raise ScreenCaptureError(
                f"Graphics capture failed ({fallback_reason}); window fallback failed "
                f"({type(exc).__name__}: {str(exc)[:200]})."
            ) from exc
        return replace(
            screen, capture_backend="pillow_window", capture_fallback_reason=fallback_reason
        )

    @staticmethod
    def window_capture_bounds(handle: int) -> tuple[int, int, int, int]:
        from desktop_agent.platform.windows.graphics_capture import visible_frame_bounds

        return visible_frame_bounds(handle)

    def capture_window_region(
        self,
        bounds: tuple[int, int, int, int],
        *,
        timing_callback: Callable[[str, int], None] | None = None,
    ) -> CapturedScreen:
        """Capture a visible desktop crop at the target window's native pixel density."""
        image = self.capture_native_region(bounds, timing_callback=timing_callback)
        return self._encode_image(
            image,
            "Visible target app window region",
            "target-app-window-region.webp",
            screen_bounds=bounds,
            timing_callback=(
                lambda stage, duration: timing_callback(f"window_region_{stage}", duration)
            )
            if timing_callback
            else None,
        )

    def capture_native_region(
        self,
        bounds: tuple[int, int, int, int],
        *,
        timing_callback: Callable[[str, int], None] | None = None,
    ):
        """Return an owned native-resolution desktop crop."""
        self._notify_capture_started()
        if os.name != "nt":
            raise ScreenCaptureError("Screen capture is available only on Windows.")
        from PIL import ImageGrab

        left, top, right, bottom = bounds
        if right <= left or bottom <= top:
            raise ScreenCaptureError("The target app window has invalid screen bounds.")
        started = time.perf_counter()
        image = ImageGrab.grab(
            bbox=bounds,
            all_screens=True,
            include_layered_windows=True,
        )
        if timing_callback:
            timing_callback("window_region_grab", round((time.perf_counter() - started) * 1000))
        started = time.perf_counter()
        if image.size != (right - left, bottom - top):
            image.close()
            raise ScreenCaptureError("Window capture pixels do not match desktop coordinates.")
        if self._looks_black(image):
            image.close()
            raise ScreenCaptureError("The target app window region capture was blank.")
        if timing_callback:
            timing_callback("window_region_check", round((time.perf_counter() - started) * 1000))
        return image

    def display_bounds(self) -> tuple[tuple[int, int, int, int], ...]:
        """Return current virtual-desktop monitor rectangles without capturing pixels."""
        if os.name != "nt":
            raise ScreenCaptureError("Screen capture is available only on Windows.")
        return tuple(bounds for bounds, _is_primary in self._display_bounds())

    def capture_displays(
        self,
        *,
        timing_callback: Callable[[str, int], None] | None = None,
    ) -> tuple[CapturedScreen, ...]:
        """Capture each full display separately with its desktop coordinate bounds."""
        self._notify_capture_started()
        if os.name != "nt":
            raise ScreenCaptureError("Screen capture is available only on Windows.")
        from PIL import ImageGrab

        displays = self._display_bounds()
        if not displays:
            raise ScreenCaptureError("Munshi could not find any connected displays.")

        left = min(bounds[0] for bounds, _ in displays)
        top = min(bounds[1] for bounds, _ in displays)
        right = max(bounds[2] for bounds, _ in displays)
        bottom = max(bounds[3] for bounds, _ in displays)
        started = time.perf_counter()
        desktop = ImageGrab.grab(all_screens=True, include_layered_windows=True)
        if timing_callback:
            timing_callback("desktop_grab", round((time.perf_counter() - started) * 1000))
        try:
            shared_desktop = desktop.size == (right - left, bottom - top)
            if not shared_desktop:
                raise ScreenCaptureError(
                    "The captured desktop dimensions do not match the monitor coordinates. "
                    "Check Windows display scaling and restart Munshi."
                )
            crop_lock = Lock()

            def process_display(
                index: int, bounds: tuple[int, int, int, int], is_primary: bool
            ) -> tuple[CapturedScreen, list[tuple[str, int]]]:
                timings: list[tuple[str, int]] = []
                started = time.perf_counter()
                # Protect the shared source image; resizing and encoding run in parallel.
                with crop_lock:
                    image = desktop.crop(
                        (bounds[0] - left, bounds[1] - top, bounds[2] - left, bounds[3] - top)
                    )
                label = f"Display {index}" + (" (main)" if is_primary else "")
                if self._looks_black(image):
                    image.close()
                    raise ScreenCaptureError(
                        f"Windows returned a black image for {label}. Keep the display awake and retry."
                    )
                timings.append(
                    (
                        f"display_{index}_crop_and_check",
                        round((time.perf_counter() - started) * 1000),
                    )
                )
                screen = self._encode_image(
                    image,
                    label,
                    f"display-{index:02d}" + ("-main" if is_primary else "") + ".webp",
                    screen_bounds=bounds,
                    timing_callback=lambda stage, duration: timings.append(
                        (f"display_{index}_{stage}", duration)
                    ),
                )
                return screen, timings

            if len(displays) == 1:
                results = [process_display(1, *displays[0])]
            else:
                futures = [
                    self._capture_workers.submit(process_display, index, bounds, primary)
                    for index, (bounds, primary) in enumerate(displays, start=1)
                ]
                # Wait for all workers before closing their shared source image,
                # including when one worker failed.
                wait(futures)
                results = [future.result() for future in futures]
            if timing_callback:
                for _, timings in results:
                    for stage, duration in timings:
                        timing_callback(stage, duration)
            return tuple(screen for screen, _ in results)
        finally:
            desktop.close()

    _BROAD_SCREEN_QUESTION = re.compile(
        r"\b(?:what(?:'s| is|’s)\s+(?:currently\s+)?on\s+(?:my\s+)?"
        r"(?:screen|screens|display|displays|monitor|monitors|desktop)|"
        r"what\s+do\s+you\s+see\s+on\s+(?:my\s+)?(?:screen|display|monitor|desktop)|"
        r"what\s+am\s+i\s+looking\s+at|"
        r"(?:show|describe|summari[sz]e|inspect)\s+(?:all\s+of\s+)?(?:my\s+)?"
        r"(?:screen|screens|display|displays|monitor|monitors|desktop))\b",
        re.IGNORECASE,
    )
    _NON_APP_WORDS = frozenset(
        {
            "about",
            "app",
            "application",
            "button",
            "change",
            "click",
            "create",
            "desktop",
            "display",
            "file",
            "for",
            "from",
            "here",
            "how",
            "image",
            "into",
            "menu",
            "monitor",
            "my",
            "open",
            "screen",
            "show",
            "that",
            "the",
            "this",
            "what",
            "where",
            "with",
        }
    )

    def capture_screens(
        self,
        target: ScreenCaptureTarget,
        transcript: str,
    ) -> tuple[CapturedScreen, ...]:
        """Capture every display for broad questions, or one relevant window otherwise."""
        self._notify_capture_started()
        if os.name != "nt":
            raise ScreenCaptureError("Screen capture is available only on Windows.")

        try:
            if target is ScreenCaptureTarget.ALL_DISPLAYS:
                return self._capture_all_displays()
            if target is ScreenCaptureTarget.PRIMARY_DISPLAY:
                return (self._capture_primary_display(),)
            if target is ScreenCaptureTarget.FOREGROUND_WINDOW:
                return (self._capture_foreground_window(),)

            mentioned_window = self._find_mentioned_window(transcript)
            if mentioned_window is not None:
                handle, _title = mentioned_window
                return (self._capture_window(handle),)

            if self._BROAD_SCREEN_QUESTION.search(transcript):
                return self._capture_all_displays()

            return (self._capture_foreground_window(),)
        except ScreenCaptureError:
            raise
        except Exception:
            raise ScreenCaptureError(
                "Munshi could not capture the selected screen context. Keep it visible and try again."
            ) from None

    def _capture_primary_display(self) -> CapturedScreen:
        """Capture the Windows primary display as one labeled image."""
        from PIL import ImageGrab

        image = ImageGrab.grab(all_screens=False)
        if self._looks_black(image):
            image.close()
            raise ScreenCaptureError(
                "Windows returned a black image for the primary display. Keep it awake and retry."
            )
        return self._encode_image(image, "Primary display", "display-01-main.webp")

    def _capture_all_displays(self) -> tuple[CapturedScreen, ...]:
        """Capture each connected display separately to preserve readable detail."""
        from PIL import ImageGrab

        bounds = self._display_bounds()
        if not bounds:
            image = ImageGrab.grab(all_screens=True)
            if self._looks_black(image):
                image.close()
                raise ScreenCaptureError("Windows returned a black image for all displays.")
            return (self._encode_image(image, "All displays", "all-displays.webp"),)

        captured: list[CapturedScreen] = []
        for index, (rectangle, is_primary) in enumerate(bounds, start=1):
            left, top, right, bottom = rectangle
            label = f"Display {index}" + (" (main)" if is_primary else "")
            file_name = f"display-{index:02d}" + ("-main" if is_primary else "") + ".webp"
            image = ImageGrab.grab(
                bbox=(left, top, right, bottom),
                all_screens=True,
            )
            if self._looks_black(image):
                image.close()
                raise ScreenCaptureError(
                    f"Windows returned a black image for {label}. Keep the display awake and retry."
                )
            captured.append(self._encode_image(image, label, file_name))
        return tuple(captured)

    def _capture_foreground_window(self) -> CapturedScreen:
        """Capture the current foreground window with a visible-bounds fallback."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_foreground_window = user32.GetForegroundWindow
        get_foreground_window.argtypes = ()
        get_foreground_window.restype = wintypes.HWND
        window_handle = get_foreground_window()
        if not window_handle:
            raise ScreenCaptureError("There is no foreground window to capture.")
        bounds = self._foreground_window_bounds(user32, wintypes, window_handle)
        return self._capture_window(
            window_handle,
            allow_bounds_fallback=True,
            screen_bounds=bounds,
        )

    def _capture_window(
        self,
        window_handle: Any,
        *,
        allow_bounds_fallback: bool = False,
        screen_bounds: tuple[int, int, int, int] | None = None,
        label: str = "Selected application window",
        file_name: str = "application-window.webp",
        require_exact_bounds: bool = False,
    ) -> CapturedScreen:
        """Capture a selected window without silently substituting another window."""
        from ctypes import wintypes

        from PIL import ImageGrab

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        handle_value = getattr(window_handle, "value", window_handle)
        if not handle_value:
            raise ScreenCaptureError("The selected application window is no longer available.")
        if screen_bounds is None:
            screen_bounds = self._foreground_window_bounds(user32, wintypes, window_handle)
        captured_window = ImageGrab.grab(
            window=int(handle_value),
            include_layered_windows=True,
        )
        if self._looks_black(captured_window) and allow_bounds_fallback:
            captured_window.close()
            bounds = self._foreground_window_bounds(user32, wintypes, window_handle)
            captured_window = ImageGrab.grab(
                bbox=bounds,
                all_screens=True,
                include_layered_windows=True,
            )
        if self._looks_black(captured_window):
            captured_window.close()
            raise ScreenCaptureError("Windows returned a blank image for the selected app window.")
        if require_exact_bounds and captured_window.size != (
            screen_bounds[2] - screen_bounds[0],
            screen_bounds[3] - screen_bounds[1],
        ):
            captured_window.close()
            raise ScreenCaptureError("Window capture pixels do not match desktop coordinates.")
        return self._encode_image(
            captured_window,
            label,
            file_name,
            screen_bounds=screen_bounds,
        )

    @staticmethod
    def _find_mentioned_window(transcript: str) -> tuple[Any, str] | None:
        """Find a visible top-level window whose title names an app in the request."""
        tokens = {
            token
            for token in re.findall(r"[a-z0-9+#.-]+", transcript.casefold())
            if len(token) >= 4 and token not in WindowsScreenCapture._NON_APP_WORDS
        }
        if not tokens:
            return None

        candidates = WindowsScreenCapture._visible_windows()
        ranked = [
            (len(tokens & set(re.findall(r"[a-z0-9+#.-]+", title.casefold()))), handle, title)
            for handle, title in candidates
        ]
        matches = [candidate for candidate in ranked if candidate[0] > 0]
        if not matches:
            return None
        _score, handle, title = max(matches, key=lambda item: item[0])
        return handle, title

    @staticmethod
    def _visible_windows() -> list[tuple[Any, str]]:
        """Return visible, non-minimized top-level window handles and titles."""
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        is_window_visible = user32.IsWindowVisible
        is_window_visible.argtypes = (wintypes.HWND,)
        is_window_visible.restype = wintypes.BOOL
        is_iconic = user32.IsIconic
        is_iconic.argtypes = (wintypes.HWND,)
        is_iconic.restype = wintypes.BOOL
        get_window_text_length = user32.GetWindowTextLengthW
        get_window_text_length.argtypes = (wintypes.HWND,)
        get_window_text_length.restype = ctypes.c_int
        get_window_text = user32.GetWindowTextW
        get_window_text.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        get_window_text.restype = ctypes.c_int
        windows: list[tuple[Any, str]] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def collect_window(window_handle: Any, _parameter: int) -> bool:
            if not is_window_visible(window_handle) or is_iconic(window_handle):
                return True
            title_length = get_window_text_length(window_handle)
            if title_length <= 0:
                return True
            title_buffer = ctypes.create_unicode_buffer(title_length + 1)
            get_window_text(window_handle, title_buffer, len(title_buffer))
            title = title_buffer.value.strip()
            if title:
                windows.append((window_handle, title))
            return True

        callback = callback_type(collect_window)
        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL
        if not user32.EnumWindows(callback, 0):
            raise ScreenCaptureError("Munshi could not inspect visible application windows.")
        return windows

    @staticmethod
    def _display_bounds() -> list[tuple[tuple[int, int, int, int], bool]]:
        """Return virtual-desktop rectangles for connected monitors, with primary first."""
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = (
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            )

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        monitors: list[tuple[tuple[int, int, int, int], bool]] = []
        get_monitor_info = user32.GetMonitorInfoW
        get_monitor_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(MonitorInfo))
        get_monitor_info.restype = wintypes.BOOL
        callback_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HANDLE,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        def collect_monitor(
            monitor: Any,
            _device_context: Any,
            _rectangle: Any,
            _parameter: int,
        ) -> bool:
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(info)
            if not get_monitor_info(monitor, ctypes.byref(info)):
                return True
            rect = info.rcMonitor
            bounds = (rect.left, rect.top, rect.right, rect.bottom)
            is_primary = bool(info.dwFlags & 1)
            monitors.append((bounds, is_primary))
            return True

        callback = callback_type(collect_monitor)
        user32.EnumDisplayMonitors.argtypes = (
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            callback_type,
            wintypes.LPARAM,
        )
        user32.EnumDisplayMonitors.restype = wintypes.BOOL
        if not user32.EnumDisplayMonitors(None, None, callback, 0):
            raise ScreenCaptureError("Munshi could not enumerate connected displays.")
        return sorted(monitors, key=lambda item: (not item[1], item[0][1], item[0][0]))

    @staticmethod
    def _foreground_window_bounds(
        user32: Any,
        wintypes: Any,
        window_handle: Any,
    ) -> tuple[int, int, int, int]:
        """Return screen coordinates for a foreground-window pixel fallback."""
        rect = wintypes.RECT()
        get_window_rect = user32.GetWindowRect
        get_window_rect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        get_window_rect.restype = wintypes.BOOL
        if not get_window_rect(window_handle, ctypes.byref(rect)):
            raise ScreenCaptureError("Munshi could not determine the foreground-window bounds.")
        bounds = (rect.left, rect.top, rect.right, rect.bottom)
        if rect.right <= rect.left or rect.bottom <= rect.top:
            raise ScreenCaptureError("The foreground window has no visible screen area.")
        return bounds

    def _encode_image(
        self,
        image: Any,
        label: str,
        file_name: str,
        *,
        screen_bounds: tuple[int, int, int, int] | None = None,
        timing_callback: Callable[[str, int], None] | None = None,
    ) -> CapturedScreen:
        import pyvips

        started = time.perf_counter()
        rgb_image = image.convert("RGB")
        image.close()
        try:
            raw_pixels = rgb_image.tobytes()
            source = pyvips.Image.new_from_memory(
                raw_pixels, rgb_image.width, rgb_image.height, 3, "uchar"
            ).copy(interpretation="srgb")
            scale = self._capture_resize_scale(rgb_image.width, rgb_image.height)
            processed = source.resize(scale, kernel="lanczos3") if scale < 1 else source
            width, height = processed.width, processed.height
            if timing_callback:
                timing_callback("convert_resize", round((time.perf_counter() - started) * 1000))
            started = time.perf_counter()
            mime_type = "image/webp"
            try:
                image_bytes = bytes(
                    processed.write_to_buffer(
                        ".webp", Q=self._WEBP_QUALITY, effort=self._WEBP_METHOD
                    )
                )
            except pyvips.Error:
                image_bytes = bytes(
                    processed.write_to_buffer(".jpg", Q=self._JPEG_FALLBACK_QUALITY)
                )
                file_name = file_name.removesuffix(".webp") + ".jpg"
                mime_type = "image/jpeg"
        finally:
            rgb_image.close()
        if timing_callback:
            timing_callback("encode", round((time.perf_counter() - started) * 1000))
        return CapturedScreen(
            label=label,
            file_name=file_name,
            image_bytes=image_bytes,
            mime_type=mime_type,
            width=width,
            height=height,
            screen_bounds=screen_bounds,
        )

    @classmethod
    def _capture_resize_scale(cls, width: int, height: int) -> float:
        """Calculate one aspect-preserving scale, prioritizing the maximum bounds."""
        if width <= 0 or height <= 0:
            raise ValueError("Capture dimensions must be positive")
        min_width, min_height = (
            cls._MIN_LANDSCAPE_SIZE if width >= height else cls._MIN_PORTRAIT_SIZE
        )
        max_width, max_height = (
            cls._MAX_LANDSCAPE_SIZE if width >= height else cls._MAX_PORTRAIT_SIZE
        )
        preferred = max(cls._IMAGE_SCALE, min_width / width, min_height / height)
        return min(1.0, preferred, max_width / width, max_height / height)

    @staticmethod
    def _looks_black(image: Any) -> bool:
        """Reject fully or nearly black captures without rejecting dark interfaces."""
        grayscale = image.convert("L")
        histogram = grayscale.histogram()
        grayscale.close()
        total_pixels = image.width * image.height
        visible_pixels = sum(histogram[12:])
        return total_pixels == 0 or visible_pixels / total_pixels < 0.001
