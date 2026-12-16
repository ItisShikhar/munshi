"""Local, model-backed detection of generic UI element boxes."""

from __future__ import annotations

import os
from importlib.resources import files
from importlib.util import find_spec
from logging import getLogger
from threading import Lock
from time import perf_counter

import numpy as np
from PIL import Image
from pydantic import Field, field_validator

from desktop_agent.application.onnx_sessions import session_options
from desktop_agent.application.snapshot_store import validate_snapshot
from desktop_agent.application.tool_registry import ToolDefinition, ToolModel, ToolRegistry
from desktop_agent.application.window_tool_session import window_tool_session

_MODEL_ASSETS = files("desktop_agent").joinpath("assets", "models")
_MODEL_RESOURCE = _MODEL_ASSETS.joinpath("uitag-yolo-ui.onnx")
_CLASS_NAMES = (
    "Button",
    "Menu",
    "Input_Elements",
    "Navigation",
    "Information_Display",
    "Sidebar",
    "Visual_Elements",
    "Others",
    "Unknown",
)
_TILE_SIZE = 640
_TILE_OVERLAP = 0.2
UI_DETECTION_THRESHOLD = 0.05
_PREFER_GPU = False
_GPU_PROVIDER = "CUDAExecutionProvider"
_CPU_PROVIDER = "CPUExecutionProvider"
_LOGGER = getLogger(__name__)


class DetectUiElementsInput(ToolModel):
    snapshot_id: str
    region: tuple[int, int, int, int] | None = None
    confidence_threshold: float = Field(default=UI_DETECTION_THRESHOLD, ge=0.01, le=0.99)

    @field_validator("region", mode="before")
    @classmethod
    def accept_json_bounds(cls, value):
        return tuple(value) if isinstance(value, list) else value


class UiElementBox(ToolModel):
    category: str
    confidence: float
    region_relative_bounds: tuple[int, int, int, int]
    desktop_bounds: tuple[int, int, int, int]
    desktop_point: tuple[int, int]


class DetectUiElementsResult(ToolModel):
    snapshot_id: str
    window_id: str | None = None
    region: tuple[int, int, int, int]
    snapshot_bounds: tuple[int, int, int, int]
    dpi: int | None = None
    tile_count: int
    detections: list[UiElementBox]
    elapsed_ms: int
    model: str
    execution_provider: str
    provider_fallback: bool
    provider_fallback_reason: str | None = None


class CompareUiDetectionsInput(ToolModel):
    before: DetectUiElementsResult
    after: DetectUiElementsResult


class CompareUiDetectionsResult(ToolModel):
    snapshot_id: str
    new_detections: list[UiElementBox]
    new_count: int


def _overlap_ratio(first, second) -> float:
    left, top, right, bottom = first
    x1, y1, x2, y2 = second
    intersection = max(0, min(right, x2) - max(left, x1)) * max(0, min(bottom, y2) - max(top, y1))
    union = (right - left) * (bottom - top) + (x2 - x1) * (y2 - y1) - intersection
    return intersection / union if union > 0 else 0.0


class UiElementDetector:
    """Load UI-TAG once and run it on native snapshot pixels, optionally cropped."""

    model_name = "UI-TAG YOLO11s"
    preview_edge = None
    model_resource = _MODEL_RESOURCE

    def __init__(self, *, cpu_threads: int = 4, model_path=None) -> None:
        self._cpu_threads = cpu_threads
        self._model_path = model_path if model_path is not None else self.model_resource
        self._session = None
        self._session_lock = Lock()
        self._execution_provider: str | None = None
        self._provider_fallback_reason: str | None = None
        self._dll_directories = []

    @classmethod
    def available(cls) -> bool:
        try:
            return cls.model_resource.is_file()
        except (OSError, TypeError):
            return False

    def _get_session(self):
        if self._session is not None:
            return self._session
        with self._session_lock:
            if self._session is None:
                if not self._model_path.is_file():
                    raise RuntimeError("local_ui_model_missing")
                try:
                    import onnxruntime as ort
                except ImportError as exc:
                    raise RuntimeError("local_ui_runtime_missing") from exc
                options = session_options(self._cpu_threads)
                available = set(ort.get_available_providers())
                if _PREFER_GPU and _GPU_PROVIDER in available:
                    try:
                        spec = None
                        if os.name == "nt":
                            try:
                                spec = find_spec("nvidia.cudnn")
                            except ModuleNotFoundError:
                                pass
                            if spec and spec.submodule_search_locations:
                                for directory in spec.submodule_search_locations:
                                    bin_dir = os.path.join(directory, "bin")
                                    if os.path.isdir(bin_dir):
                                        self._dll_directories.append(os.add_dll_directory(bin_dir))
                        preload = getattr(ort, "preload_dlls", None)
                        if preload is not None:
                            preload()
                        if os.name == "nt" and spec and spec.submodule_search_locations:
                            # cuDNN loads this component lazily with its own DLL search.
                            import ctypes

                            for directory in spec.submodule_search_locations:
                                engine = os.path.join(
                                    directory, "bin", "cudnn_engines_tensor_ir64_9.dll"
                                )
                                if os.path.isfile(engine):
                                    ctypes.WinDLL(engine)
                                    break
                        self._session = ort.InferenceSession(
                            str(self._model_path),
                            sess_options=options,
                            providers=[_GPU_PROVIDER, _CPU_PROVIDER],
                        )
                        self._session.disable_fallback()
                        configured_providers = set(self._session.get_providers())
                        self._execution_provider = (
                            _GPU_PROVIDER
                            if _GPU_PROVIDER in configured_providers
                            else _CPU_PROVIDER
                        )
                        if self._execution_provider == _CPU_PROVIDER:
                            self._provider_fallback_reason = "cuda_provider_not_active"
                            _LOGGER.warning(
                                "ONNX Runtime did not activate CUDA; using CPU provider."
                            )
                    except Exception as exc:
                        self._provider_fallback_reason = (
                            f"cuda_session_initialization_failed:{type(exc).__name__}"
                        )
                        _LOGGER.warning(
                            "Could not initialize the ONNX CUDA provider; falling back to CPU.",
                            exc_info=True,
                        )
                if self._session is None:
                    self._session = self._create_cpu_session(ort, options)
                    self._execution_provider = _CPU_PROVIDER
        return self._session

    def _create_cpu_session(self, ort, options):
        return ort.InferenceSession(
            str(self._model_path),
            sess_options=options,
            providers=[_CPU_PROVIDER],
        )

    def _fallback_to_cpu(self, failed_session, reason: str):
        """Replace a failed CUDA session with CPU and return the usable session."""
        with self._session_lock:
            if self._session is failed_session:
                import onnxruntime as ort

                options = session_options(self._cpu_threads)
                self._session = self._create_cpu_session(ort, options)
                self._execution_provider = _CPU_PROVIDER
                self._provider_fallback_reason = reason
            return self._session

    @property
    def execution_provider(self) -> str:
        """Return the primary execution provider selected for the current session."""
        return self._execution_provider or "unknown"

    @property
    def provider_fallback_reason(self) -> str | None:
        return self._provider_fallback_reason

    def _run_tiles(self, image: Image.Image, threshold: float, session):
        tiles = self._tiles(image.width, image.height)
        input_name = session.get_inputs()[0].name
        rows = []
        for tile_bounds in tiles:
            tile = image.crop(tile_bounds)
            try:
                tensor, scale, pad_x, pad_y = self._letterbox(tile)
                output = session.run(None, {input_name: tensor})[0]
                rows.extend(
                    self._decode(
                        output,
                        tile_bounds,
                        scale,
                        pad_x,
                        pad_y,
                        threshold,
                        image.size,
                    )
                )
            finally:
                tile.close()
        return self._nms(rows), len(tiles)

    def detect(
        self,
        image: Image.Image,
        bounds: tuple[int, int, int, int],
        threshold: float,
    ) -> tuple[list[UiElementBox], int]:
        session = self._get_session()
        try:
            detections, tile_count = self._run_tiles(image, threshold, session)
        except Exception as exc:
            if self.execution_provider != _GPU_PROVIDER:
                raise
            _LOGGER.warning(
                "ONNX CUDA inference failed; retrying UI detection on CPU.", exc_info=True
            )
            session = self._fallback_to_cpu(session, f"cuda_inference_failed:{type(exc).__name__}")
            detections, tile_count = self._run_tiles(image, threshold, session)
        screen_left, screen_top, _, _ = bounds
        return [
            UiElementBox(
                category=_CLASS_NAMES[class_id],
                confidence=round(confidence, 4),
                region_relative_bounds=(left, top, right, bottom),
                desktop_bounds=(
                    screen_left + left,
                    screen_top + top,
                    screen_left + right,
                    screen_top + bottom,
                ),
                desktop_point=(
                    screen_left + (left + right) // 2,
                    screen_top + (top + bottom) // 2,
                ),
            )
            for left, top, right, bottom, confidence, class_id in detections
        ], tile_count

    @staticmethod
    def _tiles(width: int, height: int) -> list[tuple[int, int, int, int]]:
        step = int(_TILE_SIZE * (1 - _TILE_OVERLAP))
        result = []
        y = 0
        while y < height:
            x = 0
            while x < width:
                right, bottom = min(x + _TILE_SIZE, width), min(y + _TILE_SIZE, height)
                left, top = max(0, right - _TILE_SIZE), max(0, bottom - _TILE_SIZE)
                result.append((left, top, right, bottom))
                if right >= width:
                    break
                x += step
            if bottom >= height:
                break
            y += step
        return result

    @staticmethod
    def _letterbox(
        image: Image.Image,
        edge: int | tuple[int, int] = _TILE_SIZE,
        resample=Image.Resampling.BILINEAR,
    ) -> tuple[np.ndarray, float, int, int]:
        width, height = image.size
        target_width, target_height = (edge, edge) if isinstance(edge, int) else edge
        scale = min(target_width / width, target_height / height)
        resized = image.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))), resample
        )
        pad_x = (target_width - resized.width) // 2
        pad_y = (target_height - resized.height) // 2
        canvas = Image.new("RGB", (target_width, target_height), (114, 114, 114))
        canvas.paste(resized, (pad_x, pad_y))
        tensor = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
        resized.close()
        canvas.close()
        return tensor, scale, pad_x, pad_y

    @staticmethod
    def _decode(
        output: np.ndarray,
        tile: tuple[int, int, int, int],
        scale: float,
        pad_x: int,
        pad_y: int,
        threshold: float,
        image_size: tuple[int, int],
    ) -> list[tuple[int, int, int, int, float, int]]:
        tile_left, tile_top, _, _ = tile
        image_width, image_height = image_size
        rows = output[0].T
        boxes, scores = rows[:, :4], rows[:, 4:]
        classes = scores.argmax(axis=1)
        confidences = scores[np.arange(len(scores)), classes]
        result = []
        for index in np.flatnonzero(confidences >= threshold):
            center_x, center_y, width, height = boxes[index]
            left = round((center_x - width / 2 - pad_x) / scale + tile_left)
            top = round((center_y - height / 2 - pad_y) / scale + tile_top)
            right = round((center_x + width / 2 - pad_x) / scale + tile_left)
            bottom = round((center_y + height / 2 - pad_y) / scale + tile_top)
            left, right = max(0, left), min(image_width, right)
            top, bottom = max(0, top), min(image_height, bottom)
            if left < right and top < bottom:
                result.append(
                    (left, top, right, bottom, float(confidences[index]), int(classes[index]))
                )
        return result

    @staticmethod
    def _nms(
        rows: list[tuple[int, int, int, int, float, int]],
        threshold: float = 0.5,
    ) -> list[tuple[int, int, int, int, float, int]]:
        if not rows:
            return []
        values = np.asarray(rows, dtype=np.float32)
        kept_indices = []
        for class_id in range(len(_CLASS_NAMES)):
            pending = np.flatnonzero(values[:, 5] == class_id)
            pending = pending[np.argsort(values[pending, 4])[::-1]]
            while pending.size:
                selected = int(pending[0])
                kept_indices.append(selected)
                pending = pending[1:]
                if not pending.size:
                    break
                selected_box = values[selected, :4]
                other_boxes = values[pending, :4]
                top_left = np.maximum(selected_box[:2], other_boxes[:, :2])
                bottom_right = np.minimum(selected_box[2:], other_boxes[:, 2:])
                overlap_size = np.maximum(0, bottom_right - top_left)
                intersection = overlap_size[:, 0] * overlap_size[:, 1]
                selected_size = np.maximum(0, selected_box[2:] - selected_box[:2])
                other_sizes = np.maximum(0, other_boxes[:, 2:] - other_boxes[:, :2])
                area_selected = selected_size[0] * selected_size[1]
                area_others = other_sizes[:, 0] * other_sizes[:, 1]
                union = area_selected + area_others - intersection
                overlaps = intersection / np.maximum(union, 1e-9)
                pending = pending[overlaps <= threshold]
        kept_indices.sort(key=lambda index: values[index, 4], reverse=True)
        return [
            (
                int(values[index, 0]),
                int(values[index, 1]),
                int(values[index, 2]),
                int(values[index, 3]),
                float(values[index, 4]),
                int(values[index, 5]),
            )
            for index in kept_indices
        ]


def detect_snapshot_region(store, snapshot, detector, region, threshold, *, max_edge=None):
    """Share detector boxes only when the source region and detector input agree."""
    x, y, right, bottom = region
    width, height = right - x, bottom - y
    size = (width, height)
    if max_edge is not None and max(size) > max_edge:
        scale = max_edge / max(size)
        size = (max(1, round(width * scale)), max(1, round(height * scale)))

    def infer():
        crop = store.copy_region(snapshot, region)
        try:
            if size == crop.size:
                boxes, tiles = detector.detect(crop, region, threshold)
            else:
                with crop.resize(size, Image.Resampling.LANCZOS) as preview:
                    boxes, tiles = detector.detect(preview, (0, 0, *size), threshold)
                sx, sy = width / size[0], height / size[1]
                remapped = []
                for box in boxes:
                    x1, y1, x2, y2 = box.region_relative_bounds
                    left, top = round(x1 * sx), round(y1 * sy)
                    right, bottom = round(x2 * sx), round(y2 * sy)
                    remapped.append(
                        box.model_copy(
                            update={
                                "region_relative_bounds": (left, top, right, bottom),
                                "desktop_bounds": (x + left, y + top, x + right, y + bottom),
                                "desktop_point": (x + (left + right) // 2, y + (top + bottom) // 2),
                            }
                        )
                    )
                boxes = remapped
            return (
                tuple(boxes),
                tiles,
                detector.execution_provider,
                detector.provider_fallback_reason,
            )
        finally:
            crop.close()

    return store.derive(snapshot, ("ui_elements", id(detector), region, size, threshold), infer)


def register_ui_element_detection(
    registry: ToolRegistry,
    detector: UiElementDetector,
    capture: object,
) -> None:
    """Expose local box detection over the request's existing native snapshots."""

    def detect(args: DetectUiElementsInput, _context=None):
        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        if not detector.available():
            raise RuntimeError("local_ui_model_missing")
        snapshot = session.snapshots.get(args.snapshot_id)
        started = perf_counter()
        validate_snapshot(session, capture, snapshot)
        region = args.region or snapshot.bounds
        left, top, right, bottom = region
        x1, y1, x2, y2 = snapshot.bounds
        if not (x1 <= left < right <= x2 and y1 <= top < bottom <= y2):
            raise ValueError("ui_detection_region_outside_snapshot")
        detections, tiles, provider, fallback = detect_snapshot_region(
            session.snapshots,
            snapshot,
            detector,
            region,
            args.confidence_threshold,
        )
        validate_snapshot(session, capture, snapshot)
        return DetectUiElementsResult(
            snapshot_id=args.snapshot_id,
            window_id=session.id_for_identity(snapshot.identity) if snapshot.identity else None,
            region=region,
            snapshot_bounds=snapshot.bounds,
            dpi=snapshot.dpi,
            tile_count=tiles,
            detections=[box.model_copy() for box in detections],
            elapsed_ms=round((perf_counter() - started) * 1000),
            model=getattr(type(detector), "model_name", UiElementDetector.model_name),
            execution_provider=provider,
            provider_fallback=fallback is not None,
            provider_fallback_reason=fallback,
        )

    def compare(args: CompareUiDetectionsInput, _context=None):
        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        before, after = args.before, args.after
        if before.window_id is None or before.window_id != after.window_id:
            raise ValueError("ui_detection_window_mismatch")
        if (
            before.region != after.region
            or before.snapshot_bounds != after.snapshot_bounds
            or before.dpi != after.dpi
            or before.snapshot_id == after.snapshot_id
        ):
            raise ValueError("ui_detection_comparison_geometry_mismatch")
        snapshot, image = session.snapshots.copy(after.snapshot_id)
        try:
            validate_snapshot(session, capture, snapshot)
            if session.id_for_identity(snapshot.identity) != after.window_id:
                raise ValueError("ui_detection_window_mismatch")
            if snapshot.bounds != after.snapshot_bounds or snapshot.dpi != after.dpi:
                raise ValueError("ui_detection_comparison_geometry_mismatch")
            new = []
            for item in after.detections:
                # A previously detected containing box is not evidence that a small
                # control appeared: only compare boxes of similar size and location.
                if not any(
                    _overlap_ratio(item.desktop_bounds, previous.desktop_bounds) >= 0.5
                    for previous in before.detections
                ):
                    new.append(item)
            validate_snapshot(session, capture, snapshot)
            return CompareUiDetectionsResult(
                snapshot_id=after.snapshot_id, new_detections=new, new_count=len(new)
            )
        finally:
            image.close()

    registry.register(
        ToolDefinition(
            "detect_ui_elements",
            "Run local UI box detection on a native snapshot, optionally limited to a screen "
            "region. Returns generic categories and fresh bounds, not semantic identity. Use a "
            "focused region for hover-revealed controls. A Button category alone does not prove it "
            "is the requested control; verify its location and purpose before acting. No image is "
            "vision model.",
            DetectUiElementsInput,
            DetectUiElementsResult,
            detect,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("local_ui_detection",),
        )
    )
    registry.register(
        ToolDefinition(
            "compare_ui_detections",
            "Compare before and after local UI detections for the same window and region. "
            "Returns newly detected boxes, which may include false positives and do not identify "
            "a control's purpose. Inspect the fresh target and use visual fallback if ambiguous.",
            CompareUiDetectionsInput,
            CompareUiDetectionsResult,
            compare,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("local_ui_detection",),
        )
    )
