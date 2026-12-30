"""Optional multilingual intent inference backed by one local text encoder."""

import hashlib
import json
import logging
import os
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np


INTENTS = ("conversation", "open_app", "desktop_plan", "read_screen", "identify_icon", "cancel", "other")
MODEL_VERSION = 1
EMBEDDING_SIZE = 384
MAX_TOKENS = 96
MIN_SCORE = 0.90
MIN_MARGIN = 0.40
MODEL_FILES = ("encoder.onnx", "tokenizer.json", "intent_head.npz")


@dataclass(frozen=True, slots=True)
class IntentPrediction:
    intent: str
    score: float
    margin: float
    routing_ready: bool = False

    @property
    def accepted(self) -> bool:
        return self.intent != "other" and self.score >= MIN_SCORE and self.margin >= MIN_MARGIN


    @property
    def can_route(self) -> bool:
        return self.accepted and self.intent in {"conversation", "read_screen", "identify_icon"}


local_intent_context: ContextVar[IntentPrediction | None] = ContextVar("local_intent", default=None)


class IntentEncoder:
    """Encode short Unicode requests using CPU ONNX Runtime."""

    def __init__(self, directory: Path) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        if self.tokenizer.truncation is not None or self.tokenizer.padding is not None:
            raise ValueError("intent_tokenizer_has_implicit_truncation_or_padding")
        self.pad_id = self.tokenizer.token_to_id("<pad>")
        if self.pad_id is None:
            raise ValueError("intent_tokenizer_missing_pad_token")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(directory / "encoder.onnx"), sess_options=opts, providers=["CPUExecutionProvider"],
        )
        self.input_names = {entry.name for entry in self.session.get_inputs()}

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.empty((0, EMBEDDING_SIZE), dtype=np.float32)
        tokens = self.tokenizer.encode_batch(
            ["query: " + unicodedata.normalize("NFKC", text) for text in texts]
        )
        width = max(len(token.ids) for token in tokens)
        if width > MAX_TOKENS:
            raise ValueError("intent_input_too_long")
        ids = np.full((len(texts), width), self.pad_id, dtype=np.int64)
        mask = np.zeros_like(ids)
        for row, token in enumerate(tokens):
            ids[row, :len(token.ids)] = token.ids
            mask[row, :len(token.ids)] = 1
        inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        hidden = self.session.run(None, {key: value for key, value in inputs.items() if key in self.input_names})[0]
        pooled = (hidden * mask[:, :, None]).sum(axis=1, dtype=np.float32) / mask.sum(axis=1)[:, None]
        return (pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-8)).astype(np.float32)


@dataclass(slots=True)
class IntentModel:
    encoder: IntentEncoder
    weights: np.ndarray
    bias: np.ndarray
    routing_ready: bool = False

    @classmethod
    def load(cls, directory: Path) -> "IntentModel":
        with np.load(directory / "intent_head.npz", allow_pickle=False) as artifact:
            if artifact["version"].item() != MODEL_VERSION or tuple(artifact["intents"]) != INTENTS:
                raise ValueError("intent_model_version_mismatch")
            weights = artifact["weights"].astype(np.float32)
            bias = artifact["bias"].astype(np.float32)
        if weights.shape != (EMBEDDING_SIZE, len(INTENTS)) or bias.shape != (len(INTENTS),):
            raise ValueError("intent_model_shape_mismatch")
        if not np.isfinite(weights).all() or not np.isfinite(bias).all():
            raise ValueError("intent_model_nonfinite")
        return cls(IntentEncoder(directory), weights, bias, benchmark_allows_routing(directory))

    def score(self, embeddings: np.ndarray) -> list[IntentPrediction]:
        logits = embeddings @ self.weights + self.bias
        exponentials = np.exp(logits - logits.max(axis=1, keepdims=True))
        scores = exponentials / exponentials.sum(axis=1, keepdims=True)
        predictions = []
        for row in scores:
            top, runner_up = np.argsort(row)[-2:][::-1]
            predictions.append(IntentPrediction(INTENTS[top], float(row[top]), float(row[top] - row[runner_up])))
        return predictions

    def predict(self, text: str) -> IntentPrediction:
        text = text.strip()
        if not text or len(text) > 240 or "\n" in text:
            return IntentPrediction("other", 0.0, 0.0)
        try:
            return replace(self.score(self.encoder.encode([text]))[0], routing_ready=self.routing_ready)
        except ValueError:
            return IntentPrediction("other", 0.0, 0.0)


def model_file_digests(directory: Path) -> dict[str, str]:
    digests = {}
    for name in MODEL_FILES:
        with (directory / name).open("rb") as asset:
            digests[name] = hashlib.file_digest(asset, "sha256").hexdigest()
    return digests


def benchmark_allows_routing(directory: Path) -> bool:
    """Keep evaluation in observation mode until this exact artifact passes."""
    try:
        report = json.loads((directory / "benchmark.json").read_text(encoding="utf-8"))
        return (
            report.get("release_gate", {}).get("passed") is True
            and report.get("score_threshold") == MIN_SCORE
            and report.get("margin_threshold") == MIN_MARGIN
            and report.get("asset_digests") == model_file_digests(directory)
        )
    except (OSError, ValueError, AttributeError, TypeError):
        return False


_model_load_lock = Lock()
_loaded_models: dict[str, IntentModel | None] = {}


def _load_model(directory: str) -> IntentModel | None:
    try:
        return IntentModel.load(Path(directory))
    except Exception:
        logging.getLogger(__name__).warning("Local intent evaluation model unavailable", exc_info=True)
        return None


@lru_cache(maxsize=32)
def _predict_loaded(model_directory: str, text: str) -> IntentPrediction | None:
    model = _loaded_models[model_directory]
    return model.predict(text) if model is not None else None


def predict_local_intent(text: str, *, warm_only: bool = False) -> IntentPrediction | None:
    """Use the bundled checkpoint, with an optional evaluation path override."""
    from desktop_agent.infrastructure.model_packs import model_directory

    directory = os.environ.get("MUNSHI_INTENT_MODEL_PATH") or str(model_directory("local_intent"))
    try:
        if directory not in _loaded_models:
            if warm_only:
                return None
            with _model_load_lock:
                if directory not in _loaded_models:
                    _loaded_models[directory] = _load_model(directory)
        return _predict_loaded(directory, text)
    except Exception:
        logging.getLogger(__name__).warning("Local intent inference failed", exc_info=True)
        return None
