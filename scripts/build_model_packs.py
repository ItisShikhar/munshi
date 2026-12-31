"""Build Windows release model packs and the data-only Authenticode manifest."""

import argparse
import base64
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZIP_STORED, ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desktop_agent.infrastructure.model_packs import MODEL_FILES, REQUIRED, ModelPack, ModelPlan, digest
from desktop_agent.infrastructure.release_signing import MANIFEST_NAME, SIGNING_CONTEXT


def build_packs(output, version, sequence, retired):
    if set(retired) & REQUIRED or any(model not in MODEL_FILES for model in retired):
        raise ValueError("Cannot retire a required or unknown model")
    sources = Path("src/desktop_agent/assets/models")
    pack_dir = output / "model_packs"
    pack_dir.mkdir(parents=True, exist_ok=True)
    packs = []
    for model_id, names in MODEL_FILES.items():
        if model_id in retired:
            continue
        root = sources / model_id if model_id == "local_intent" else sources
        hashes = {name: digest(root / name) for name in names}
        revision = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()[:16]
        target = pack_dir / f"munshi_model_{model_id}_{revision}.zip"
        # ONNX and NPZ already compress imperfectly. Deterministic bytes allow object reuse.
        with ZipFile(target, "w", compression=ZIP_STORED) as archive:
            for name in names:
                info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                with (root / name).open("rb") as source, archive.open(info, "w") as dest:
                    while chunk := source.read(1024 * 1024):
                        dest.write(chunk)
        packs.append(ModelPack(model_id, revision, hashes, target.stat().st_size, digest(target)))
    plan = ModelPlan.parse(asdict(ModelPlan(version, sequence, tuple(packs), tuple(retired))))
    (output / "model_requirements.json").write_text(json.dumps(asdict(plan)), encoding="utf-8")


def write_manifest(work, output, tag, model_only, release_key=None):
    plan = json.loads((work / "model_requirements.json").read_text(encoding="utf-8"))
    version = plan["app_version"]
    installers = []
    if not model_only:
        for suffix in ("", "-slim"):
            name = f"Munshi-Setup-{version}-win-x64{suffix}.exe"
            path = output / name
            installers.append({"name": name, "size": path.stat().st_size, "sha256": digest(path)})
    manifest = {"schema": 1, "tag": tag, "models": plan, "installers": installers}
    payload = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    encoded = base64.b64encode(payload).decode("ascii")
    if release_key is not None:
        from release_key import load_private_key

        signature = load_private_key(release_key).sign(SIGNING_CONTEXT + payload)
        envelope = {"payload": encoded, "signature": base64.b64encode(signature).decode("ascii")}
        (output / MANIFEST_NAME).write_text(json.dumps(envelope, separators=(",", ":")), encoding="ascii")
        return

    # Legacy Authenticode manifest. Munshi reads the signed comment as data.
    (output / "munshi_release_manifest.ps1").write_bytes(
        ("# MUNSHI-RELEASE " + encoded + "\r\n").encode("ascii")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("packs", "manifest"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--sequence", type=int, default=0)
    parser.add_argument("--tag")
    parser.add_argument("--model-only", action="store_true")
    parser.add_argument("--release-key", type=Path)
    parser.add_argument("--retire", nargs="*", default=[])
    args = parser.parse_args()
    if args.phase == "packs":
        build_packs(args.work, args.version, args.sequence, args.retire)
    else:
        write_manifest(args.work, args.output, args.tag, args.model_only, args.release_key)
