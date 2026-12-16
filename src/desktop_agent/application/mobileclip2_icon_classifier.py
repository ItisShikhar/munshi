"""Classify icon crops with the released Dekho UI CLIP model."""

from dataclasses import replace
from pathlib import Path

from PIL import Image

from desktop_agent.application.embedding_icon_classifier import EmbeddingIconClassifier, IconEncoder


class MobileClip2IconClassifier(EmbeddingIconClassifier):
    backend = "dekho-ui-clip-v1.0.0"
    encoder = IconEncoder(
        vision_file="dekho-ui-clip-v1.onnx",
        labels_file="dekho-ui-clip-v1-labels.npz",
        output="features",
        dimensions=512,
        mean=(0.0, 0.0, 0.0),
        std=(1.0, 1.0, 1.0),
        min_similarity=None,
        min_margin=None,
        image_size=256,
        resample=Image.Resampling.LANCZOS,
        input_name="pixels",
    )

    def __init__(self, *, cpu_threads: int = 1, inference_workers: int = 4, model_dir: Path | None = None) -> None:
        if model_dir is not None:
            self.encoder = replace(self.encoder, vision_file="vision.onnx", labels_file="labels.npz", model_dir=str(model_dir))
        super().__init__(cpu_threads=cpu_threads, batch_size=1, inference_workers=inference_workers)


def configured_icon_classifier(settings):
    """Select the installed classifier, falling back to templates if unavailable."""
    if settings.icon_model_source == "custom":
        from desktop_agent.infrastructure.icon_model_download import icon_model_dir
        try:
            folder = icon_model_dir(settings.icon_model_repository)
        except ValueError:
            return None
        if (folder / "vision.onnx").is_file() and (folder / "labels.npz").is_file():
            return MobileClip2IconClassifier(model_dir=folder)
        return None
    return MobileClip2IconClassifier() if MobileClip2IconClassifier.available() else None
