"""Estimate app readiness from tiled MobileNet image features."""

from functools import lru_cache
from importlib.resources import as_file
from logging import getLogger
from threading import Lock

import numpy as np
from PIL import Image, ImageOps

from desktop_agent.application.readiness_classifier import (
    ReadinessClassification,
    ReadinessClassifierUnavailable,
)
from desktop_agent.application.ui_element_detection import UiElementDetector

MODEL_NAMES = ("mobilenet-v4-small",)
MINIMUM_READY_MARGIN = 0.10
_LOGGER = getLogger(__name__)


def classifier_features(session, image: Image.Image, tiles) -> np.ndarray:
    model_input = session.get_inputs()[0]
    _, _, height, width = model_input.shape
    features = []
    for bounds in tiles:
        with image.crop(bounds) as patch, ImageOps.pad(patch, (width, height)) as fitted:
            pixels = np.asarray(fitted, dtype=np.float32) / 255.0
        logits = session.run(None, {model_input.name: pixels.transpose(2, 0, 1)[None]})[0][0]
        if logits.shape != (1000,) or not np.isfinite(logits).all():
            raise ValueError("Expected 1000 finite ImageNet logits")
        features.append(logits / max(np.linalg.norm(logits), 1e-12))
    return np.mean(features, axis=0)


_load_lock = Lock()


def _load_model(model):
    with _load_lock:
        return _load_model_cached(model)


@lru_cache(maxsize=len(MODEL_NAMES))
def _load_model_cached(model):
    import onnxruntime as ort

    if model not in MODEL_NAMES:
        raise ValueError("Unsupported MobileNet model")
    from desktop_agent.infrastructure.model_packs import model_directory

    assets = model_directory("mobilenet")
    asset_name = model.replace("-", "_")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    with as_file(assets.joinpath(f"{asset_name}.onnx")) as path:
        session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    with assets.joinpath(f"{asset_name}_readiness.npz").open("rb") as handle:
        with np.load(handle, allow_pickle=False) as archive:
            references = archive["centroids"]
    if references.shape != (2, 1000) or not np.isfinite(references).all():
        raise ValueError("Invalid MobileNet readiness references")
    return session, references


class MobileNetReadinessClassifier:
    def classify(self, model: str, image: Image.Image) -> ReadinessClassification:
        try:
            session, references = _load_model(model)
            tiles = UiElementDetector._tiles(*image.size)
            with image.convert("RGB") as rgb:
                features = classifier_features(session, rgb, tiles)
            not_ready, ready = np.linalg.norm(references - features, axis=1)
            margin = float((not_ready - ready) / max(not_ready, ready, 1e-12))
        except Exception as exc:
            _LOGGER.warning("Could not classify app readiness with %s", model, exc_info=True)
            raise ReadinessClassifierUnavailable(model) from exc

        ready = margin > 0 if abs(margin) >= MINIMUM_READY_MARGIN else None
        return ReadinessClassification(ready, margin, len(tiles))
