"""Versioned, independently installable model packs."""

from dataclasses import asdict, dataclass
import hashlib
import json
from functools import lru_cache
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from desktop_agent.infrastructure.paths import settings_file_path

# Each pack may only write its known, non-executable assets.
MODEL_FILES = {
    "local_intent": ("encoder.onnx", "tokenizer.json", "intent_head.npz", "benchmark.json"),
    "dekho": ("dekho_ui_clip_v1.onnx", "dekho_ui_clip_v1_labels.npz"),
    "ui_tag": ("uitag_yolo_ui.onnx", "uitag_yolo_ui_license.txt"),
    "mobilenet": ("mobilenet_v4_small.onnx", "mobilenet_v4_small_readiness.npz",
                  "mobilenet_v4_small_license.txt"),
}
REQUIRED = frozenset({"local_intent"})
PACKAGE = Path(__file__).resolve().parents[1]


def digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


@dataclass(frozen=True)
class ModelPack:
    model_id: str
    revision: str
    files: dict[str, str]
    size: int
    sha256: str

    @property
    def name(self):
        return f"munshi_model_{self.model_id}_{self.revision}.zip"

    @classmethod
    def parse(cls, value):
        pack = cls(**value)
        if (pack.model_id not in MODEL_FILES
                or not re.fullmatch(r"[0-9a-f]{16}", pack.revision)
                or set(pack.files) != set(MODEL_FILES[pack.model_id])
                or not all(re.fullmatch(r"[0-9a-f]{64}", h) for h in pack.files.values())
                or not re.fullmatch(r"[0-9a-f]{64}", pack.sha256)
                or type(pack.size) is not int or not 0 < pack.size <= 1024**3):
            raise ValueError("Invalid model pack metadata")
        return pack


@dataclass(frozen=True)
class ModelPlan:
    app_version: str
    sequence: int
    packs: tuple[ModelPack, ...]
    retired: tuple[str, ...] = ()

    @classmethod
    def parse(cls, value):
        from desktop_agent.infrastructure.update_download import version_key

        version_key(value["app_version"])
        sequence = value["sequence"]
        packs = tuple(ModelPack.parse(item) for item in value["packs"])
        retired = tuple(value.get("retired", []))
        ids = {pack.model_id for pack in packs}
        if (type(sequence) is not int or not 0 <= sequence <= 2**31 - 1
                or len(ids) != len(packs) or not REQUIRED <= ids
                or len(set(retired)) != len(retired) or ids | set(retired) != set(MODEL_FILES)
                or any(model not in MODEL_FILES or model in ids for model in retired)):
            raise ValueError("Invalid model plan")
        return cls(value["app_version"], sequence, packs, retired)

    def by_id(self, model_id):
        return next((pack for pack in self.packs if pack.model_id == model_id), None)


def read_plan(path):
    with Path(path).open("rb") as stream:
        return ModelPlan.parse(json.loads(stream.read(65536)))


class ModelStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else settings_file_path().parent / "models"

    def location(self, pack):
        return self.root / pack.model_id / pack.revision

    def valid(self, pack):
        try:
            directory = self.location(pack)
            return all(digest(directory / name) == sha for name, sha in pack.files.items())
        except OSError:
            return False

    def has_files(self, pack):
        return all((self.location(pack) / name).is_file() for name in pack.files)

    def has_model(self, model_id):
        return any(path.is_dir() and re.fullmatch(r"[0-9a-f]{16}", path.name)
                   for path in (self.root / model_id).glob("*"))

    def stage(self, archive, pack):
        if self.valid(pack):
            return
        archive = Path(archive)
        if archive.stat().st_size != pack.size or digest(archive) != pack.sha256:
            raise ValueError("Model pack failed integrity verification")
        target = self.location(pack)
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="staging-", dir=target.parent) as folder:
            staged = Path(folder) / "verified"
            staged.mkdir()
            with ZipFile(archive) as assets:
                members = assets.infolist()
                if (len(members) != len(pack.files)
                        or set(item.filename for item in members) != set(pack.files)
                        or sum(item.file_size for item in members) > 2 * 1024**3):
                    raise ValueError("Unexpected model pack files")
                for member in members:
                    path = staged / member.filename
                    with assets.open(member) as source, path.open("xb") as output:
                        shutil.copyfileobj(source, output)
                    if digest(path) != pack.files[member.filename]:
                        raise ValueError("Model file failed integrity verification")
            self._publish(staged, target)

    def reuse_files(self, directory, pack):
        """Import a matching revision from an older install with bundled models."""
        if self.valid(pack):
            return True
        if not all((directory / name).is_file() for name in pack.files):
            return False
        target = self.location(pack)
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="import-", dir=target.parent) as folder:
            staged = Path(folder) / "verified"
            staged.mkdir()
            try:
                for name, sha in pack.files.items():
                    dest = staged / name
                    shutil.copyfile(directory / name, dest)
                    if digest(dest) != sha:
                        return False
            except OSError:
                return False
            self._publish(staged, target)
        return True

    @staticmethod
    def _publish(staged, target):
        old = staged.with_name("previous")
        if target.exists():
            target.rename(old)
        try:
            staged.rename(target)
        except OSError:
            if old.exists():
                old.rename(target)
            raise

    def active_plan(self, installed):
        try:
            selected = read_plan(self.root / f"active-{installed.app_version}.json")
            if selected.app_version == installed.app_version and selected.sequence >= installed.sequence:
                return selected
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return installed

    def activate(self, plan, *, verify_required=True):
        for pack in plan.packs:
            if pack.model_id in REQUIRED and verify_required and not self.valid(pack):
                raise ValueError("A required model is missing or damaged")
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(asdict(plan), separators=(",", ":")).encode())
        try:
            temporary.replace(self.root / f"active-{plan.app_version}.json")
        finally:
            temporary.unlink(missing_ok=True)

    def remove(self, model_id):
        if model_id not in MODEL_FILES or model_id in REQUIRED:
            raise ValueError("Required models cannot be removed")
        directory = self.root / model_id
        if directory.exists():
            trash = self.root / f".removed-{model_id}-{uuid4().hex}"
            directory.rename(trash)
            shutil.rmtree(trash, ignore_errors=True)

    def retire(self, plan, *, legacy_root=None):
        for model_id in plan.retired:
            try:
                self.remove(model_id)
                if legacy_root is not None:
                    for name in MODEL_FILES[model_id]:
                        (legacy_root / name).unlink(missing_ok=True)
            except OSError:
                # Windows may still have a previous model mapped; retry next launch.
                continue
        for trash in self.root.glob(".removed-*"):
            if re.fullmatch(r"\.removed-[a-z_]+-[0-9a-f]{32}", trash.name):
                shutil.rmtree(trash, ignore_errors=True)


@lru_cache(maxsize=1)
def installed_plan():
    path = PACKAGE / "model_requirements.json"
    if not path.is_file():
        return None
    return ModelStore().active_plan(read_plan(path))


def bundled_model_directory(model_id):
    root = PACKAGE / "assets" / "models"
    return root / "local_intent" if model_id == "local_intent" else root


def model_directory(model_id):
    plan = installed_plan()
    if plan is None:
        return bundled_model_directory(model_id)
    store = ModelStore()
    pack = plan.by_id(model_id)
    return store.location(pack) if pack is not None else store.root / model_id / "unavailable"
