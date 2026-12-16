"""Download and validate Dekho-compatible icon models from Hugging Face."""

import hashlib
import json
import re
import shutil
import struct
import tempfile
from pathlib import Path
from urllib.request import urlopen

import numpy as np

from desktop_agent.infrastructure.paths import settings_file_path

DEFAULT_ICON_MODEL_REPO = "shikhar-cs-eng/dekho-ui-clip"
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")


def icon_model_dir(repo: str) -> Path:
    if not _REPO.fullmatch(repo):
        raise ValueError("Enter a Hugging Face model ID in the form owner/model.")
    digest = hashlib.sha256(repo.encode("utf-8")).hexdigest()[:24]
    return settings_file_path().parent / "icon-models" / digest


def download_icon_model(repo: str) -> Path:
    """Install a compatible public repo without changing the active model on failure."""
    target = icon_model_dir(repo)
    target.parent.mkdir(parents=True, exist_ok=True)
    if (target / "vision.onnx").is_file() and (target / "labels.npz").is_file():
        return target
    with tempfile.TemporaryDirectory(dir=target.parent, prefix="download-") as temporary:
        folder = Path(temporary)
        for remote, local, limit in (
            ("onnx/dekho-ui-clip.onnx", "vision.onnx", 800_000_000),
            ("labels.json", "labels.json", 2_000_000),
            ("dekho_ui_clip_text_vectors.safetensors", "vectors.bin", 100_000_000),
        ):
            url = f"https://huggingface.co/{repo}/resolve/main/{remote}"
            with urlopen(url, timeout=60) as response, (folder / local).open("wb") as output:
                size = 0
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("Model file exceeds the supported size.")
                    output.write(chunk)
        labels = json.loads((folder / "labels.json").read_text(encoding="utf-8"))
        if not isinstance(labels, list) or len(labels) < 2 or not all(isinstance(x, str) for x in labels):
            raise ValueError("The model label list is incompatible.")
        with (folder / "vectors.bin").open("rb") as stream:
            raw = stream.read(8)
            if len(raw) != 8:
                raise ValueError("The model label vectors are invalid.")
            length = struct.unpack("<Q", raw)[0]
            if length > 1_000_000:
                raise ValueError("The model label vectors are invalid.")
            header = json.loads(stream.read(length))["text_vectors"]
            if header["dtype"] != "F32" or header["shape"] != [len(labels), 512]:
                raise ValueError("The model label vectors are incompatible.")
            start, end = header["data_offsets"]
            if start < 0 or end - start != len(labels) * 512 * 4:
                raise ValueError("The model label vectors are invalid.")
            stream.seek(start, 1)
            vectors = np.frombuffer(stream.read(end - start), dtype="<f4").reshape(len(labels), 512)
            if not np.isfinite(vectors).all():
                raise ValueError("The model label vectors are invalid.")
        import onnxruntime as ort
        session = ort.InferenceSession(str(folder / "vision.onnx"), providers=["CPUExecutionProvider"])
        output = session.run(["features"], {"pixels": np.zeros((1, 3, 256, 256), dtype=np.float32)})[0]
        if output.shape != (1, 512) or not np.isfinite(output).all():
            raise ValueError("The model encoder is incompatible.")
        del session
        np.savez_compressed(folder / "labels.npz", labels=labels, vectors=vectors)
        (folder / "labels.json").unlink()
        (folder / "vectors.bin").unlink()
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(folder), str(target))
    return target
