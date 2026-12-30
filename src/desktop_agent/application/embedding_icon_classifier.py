"""Match icon crops against local text embeddings."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import as_file
from pathlib import Path
from threading import Lock

import numpy as np
from PIL import Image, ImageOps

from desktop_agent.application.icon_classifier import IconMatch
from desktop_agent.application.onnx_sessions import session_options
from desktop_agent.infrastructure.model_packs import model_directory


@dataclass(frozen=True, slots=True)
class IconEncoder:
    vision_file: str
    labels_file: str
    output: str
    dimensions: int
    mean: tuple[float, float, float]
    std: tuple[float, float, float]
    min_similarity: float | None
    min_margin: float | None
    image_size: int = 224
    resample: int = Image.Resampling.BICUBIC
    input_name: str = "pixel_values"
    model_dir: str | None = None


def _unit_vectors(values: np.ndarray) -> np.ndarray:
    return values / np.maximum(np.linalg.norm(values, axis=1, keepdims=True), 1e-12)


_load_lock = Lock()


def _load(encoder: IconEncoder, cpu_threads: int):
    # A startup warmup and a first request may arrive together. Keep a single
    # session instead of letting lru_cache initialize the same model twice.
    with _load_lock:
        return _load_cached(encoder, cpu_threads)


@lru_cache(maxsize=2)
def _load_cached(encoder: IconEncoder, cpu_threads: int):
    import onnxruntime as ort

    root = Path(encoder.model_dir) if encoder.model_dir else model_directory("dekho")
    with as_file(root.joinpath(encoder.vision_file)) as model:
        session = ort.InferenceSession(
            str(model),
            session_options(cpu_threads),
            providers=["CPUExecutionProvider"],
        )
    with root.joinpath(encoder.labels_file).open("rb") as source:
        with np.load(source, allow_pickle=False) as archive:
            labels = tuple(str(label) for label in archive["labels"])
            vectors = archive["vectors"].astype(np.float32)
    if (
        len(labels) < 2
        or vectors.shape != (len(labels), encoder.dimensions)
        or not np.isfinite(vectors).all()
    ):
        raise ValueError("icon_reference_vectors_invalid")
    return session, labels, _unit_vectors(vectors)


def _pixels(
    image: Image.Image,
    mean: np.ndarray,
    std: np.ndarray,
    image_size: int = 224,
    resample: int = Image.Resampling.BICUBIC,
) -> np.ndarray:
    with image.convert("RGBA") as rgba, Image.new("RGBA", rgba.size, "white") as background:
        rgb = Image.alpha_composite(background, rgba).convert("RGB")
    with rgb:
        corners = [(0, 0), (0, rgb.height - 1), (rgb.width - 1, 0), (rgb.width - 1, rgb.height - 1)]
        color = tuple(int(value) for value in np.median([rgb.getpixel(p) for p in corners], axis=0))
        with ImageOps.pad(
            rgb,
            (image_size, image_size),
            resample,
            color=color,
        ) as fitted:
            values = np.asarray(fitted, dtype=np.float32).transpose(2, 0, 1) / 255.0
            return (values - mean) / std


class EmbeddingIconClassifier:
    """Match icon crops and apply the encoder's optional confidence rules."""

    backend: str
    encoder: IconEncoder

    def __init__(
        self, *, cpu_threads: int = 4, batch_size: int | None = 8, inference_workers: int = 1
    ) -> None:
        if batch_size is not None and batch_size < 1:
            raise ValueError("batch_size must be positive")
        if inference_workers < 1:
            raise ValueError("inference_workers must be positive")
        self._cpu_threads = cpu_threads
        self._batch_size = batch_size
        self._inference_workers = inference_workers
        self._mean = np.asarray(self.encoder.mean, dtype=np.float32)[:, None, None]
        self._std = np.asarray(self.encoder.std, dtype=np.float32)[:, None, None]

    @classmethod
    def available(cls) -> bool:
        return all(
            model_directory("dekho").joinpath(name).is_file()
            for name in (
                cls.encoder.vision_file,
                cls.encoder.labels_file,
            )
        )

    def classify(self, image: Image.Image) -> IconMatch | None:
        return self.classify_many((image,))[0]

    def classify_many(self, images: tuple[Image.Image, ...]) -> list[IconMatch | None]:
        if not images:
            return []
        encoder = self.encoder
        session, labels, references = _load(encoder, self._cpu_threads)
        matches = []
        batch_size = self._batch_size or len(images)
        batches = [
            images[start : start + batch_size] for start in range(0, len(images), batch_size)
        ]

        def infer(batch):
            pixels = np.stack(
                [
                    _pixels(image, self._mean, self._std, encoder.image_size, encoder.resample)
                    for image in batch
                ]
            )
            return session.run([encoder.output], {encoder.input_name: pixels})[0]

        workers = min(self._inference_workers, len(batches))
        pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
        with pool if pool is not None else nullcontext():
            results = pool.map(infer, batches) if pool is not None else map(infer, batches)
            for batch, embeddings in zip(batches, results, strict=True):
                for image, scores in zip(
                    batch, _unit_vectors(embeddings) @ references.T, strict=True
                ):
                    winner, runner_up = np.argsort(scores)[-2:][::-1]
                    score = float(scores[winner])
                    label = labels[winner]
                    if (
                        label
                        and (encoder.min_similarity is None or score >= encoder.min_similarity)
                        and (
                            encoder.min_margin is None
                            or score - scores[runner_up] >= encoder.min_margin
                        )
                    ):
                        ranked = np.argsort(scores)[::-1][:3]
                        alternatives = tuple(
                            (labels[index], round(float(scores[index]), 3))
                            for index in ranked[1:]
                            if labels[index]
                        )
                        matches.append(
                            IconMatch(
                                label,
                                round(score, 3),
                                (0, 0, *image.size),
                                alternatives,
                            )
                        )
                    else:
                        matches.append(None)
        return matches
