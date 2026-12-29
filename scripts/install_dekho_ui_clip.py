"""Install the released Dekho UI CLIP ONNX model and its label vectors."""

import argparse
import hashlib
import json
import shutil
import struct
from pathlib import Path

import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("release_dir", type=Path)
    source = parser.parse_args().release_dir
    expected = {
        "onnx/dekho-ui-clip.onnx": (
            "035ea9c8c647057fba53263edb9d740fa0b9f2459730ed436160825538ad423d"
        ),
        "labels.json": "64c4df614362f081b61c58042b69a31b69ee52a68ded670a1546e7123f19991e",
        "dekho_ui_clip_text_vectors.safetensors": (
            "1837c6d1e5fab42a1ed85c6694fda135acb5ae8010ee7422e67e91747890eb15"
        ),
    }
    for name, digest in expected.items():
        with (source / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Checksum mismatch: {name}")
    labels = json.loads((source / "labels.json").read_text(encoding="utf-8"))
    with (source / "dekho_ui_clip_text_vectors.safetensors").open("rb") as stream:
        header_size = struct.unpack("<Q", stream.read(8))[0]
        header = json.loads(stream.read(header_size))["text_vectors"]
        if header["dtype"] != "F32" or header["shape"] != [len(labels), 512]:
            raise ValueError("Unexpected text vector format")
        start, end = header["data_offsets"]
        stream.seek(start, 1)
        vectors = np.frombuffer(stream.read(end - start), dtype="<f4").reshape(len(labels), 512)
    target = Path(__file__).resolve().parents[1] / "src/desktop_agent/assets/models"
    shutil.copyfile(source / "onnx/dekho-ui-clip.onnx", target / "dekho_ui_clip_v1.onnx")
    np.savez_compressed(target / "dekho_ui_clip_v1_labels.npz", labels=labels, vectors=vectors)
    print(f"Installed Dekho UI CLIP to {target}")


if __name__ == "__main__":
    main()
