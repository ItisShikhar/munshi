"""Tests for Hugging Face icon model validation and selection."""
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from desktop_agent.application.mobileclip2_icon_classifier import configured_icon_classifier
from desktop_agent.domain.settings import AppSettings
from desktop_agent.infrastructure.icon_model_download import download_icon_model, icon_model_dir


class IconModelTests(unittest.TestCase):
    def test_invalid_repo_is_rejected(self):
        for repo in ("../bad/model", "https://example.com/a", "owner/../../x"):
            with self.assertRaises(ValueError):
                icon_model_dir(repo)

    def test_download_validates_and_selects_compatible_model(self):
        labels = ["one", "two"]
        raw = np.ones((2, 512), dtype="<f4").tobytes()
        header = json.dumps({"text_vectors": {"dtype": "F32", "shape": [2, 512], "data_offsets": [0, len(raw)]}}).encode()
        files = {"onnx/dekho-ui-clip.onnx": b"fake-onnx", "labels.json": json.dumps(labels).encode(), "dekho_ui_clip_text_vectors.safetensors": struct.pack("<Q", len(header)) + header + raw}
        class Session:
            def __init__(self, *_args, **_kwargs): pass
            def run(self, *_args): return [np.ones((1, 512), dtype=np.float32)]
        def fetch(url, **_kwargs):
            return io.BytesIO(next(value for name, value in files.items() if url.endswith(name)))
        with tempfile.TemporaryDirectory() as folder, patch("desktop_agent.infrastructure.icon_model_download.settings_file_path", return_value=Path(folder) / "settings.json"), patch("desktop_agent.infrastructure.icon_model_download.urlopen", side_effect=fetch), patch("onnxruntime.InferenceSession", Session):
            target = download_icon_model("author/model")
            self.assertTrue((target / "vision.onnx").is_file())
            self.assertTrue((target / "labels.npz").is_file())
            settings = AppSettings.from_persisted_payload({"icon_model_source": "custom", "icon_model_repository": "author/model"})
            classifier = configured_icon_classifier(settings)
            self.assertEqual(classifier.encoder.model_dir, str(target))

    def test_incompatible_download_does_not_install(self):
        with tempfile.TemporaryDirectory() as folder, patch("desktop_agent.infrastructure.icon_model_download.settings_file_path", return_value=Path(folder) / "settings.json"), patch("desktop_agent.infrastructure.icon_model_download.urlopen", return_value=io.BytesIO(b"invalid")):
            with self.assertRaises(Exception):
                download_icon_model("author/model")
            self.assertFalse(icon_model_dir("author/model").exists())


if __name__ == "__main__":
    unittest.main()
