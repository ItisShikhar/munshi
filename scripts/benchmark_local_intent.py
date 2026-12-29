"""Fit and measure Munshi's local E5 intent head on separate multilingual sets."""

import argparse
import json
import unicodedata
from collections import Counter
from pathlib import Path
from time import perf_counter

import numpy as np

from desktop_agent.application.local_intent import (
    INTENTS, MIN_MARGIN, MIN_SCORE, MODEL_FILES, MODEL_VERSION, IntentEncoder, IntentModel, model_file_digests,
)
from intent_examples import HOLDOUT, TRAINING


def examples(groups: dict[str, tuple[str, ...]]) -> list[tuple[str, str, str]]:
    return [
        (locale, intent, text.strip())
        for locale, examples_by_intent in groups.items()
        for intent, texts in zip(INTENTS, examples_by_intent, strict=True)
        for text in texts.split("|")
    ]


def encode_rows(encoder: IntentEncoder, rows: list[tuple[str, str, str]]) -> np.ndarray:
    return np.concatenate([
        encoder.encode([text for _, _, text in rows[offset:offset + 24]])
        for offset in range(0, len(rows), 24)
    ])


def fit_head(vectors: np.ndarray, labels: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    mean = vectors.mean(axis=0)
    centered = vectors - mean
    codes = np.eye(len(INTENTS), dtype=np.float32)[labels]
    prior = codes.mean(axis=0)
    covariance = centered.T @ centered
    covariance.flat[::covariance.shape[0] + 1] += 0.35
    weights = np.linalg.solve(covariance, centered.T @ (codes - prior))
    return weights, prior - mean @ weights


def calibrated_head(vectors: np.ndarray, rows: list[tuple[str, str, str]]) -> tuple[np.ndarray, np.ndarray, float]:
    labels = np.array([INTENTS.index(label) for _, label, _ in rows])
    seen: set[tuple[str, str]] = set()
    calibration = []
    for locale, label, _ in rows:
        key = (locale, label)
        calibration.append(key not in seen)
        seen.add(key)
    calibration = np.array(calibration, dtype=bool)
    weights, bias = fit_head(vectors[~calibration], labels[~calibration])
    scores = vectors[calibration] @ weights + bias

    def log_loss(multiplier: float) -> float:
        logits = scores * multiplier
        logits -= logits.max(axis=1, keepdims=True)
        return float(np.mean(np.log(np.exp(logits).sum(axis=1)) - logits[np.arange(len(logits)), labels[calibration]]))

    multiplier = min((4.0, 6.0, 8.0, 10.0, 12.0, 16.0, 20.0), key=log_loss)
    # Keep the calibration partition out of the fitted head too.
    return weights * multiplier, bias * multiplier, multiplier


def summarize(rows, predictions) -> dict[str, int | float]:
    total = len(rows)
    correct = sum(label == prediction.intent for (_, label, _), prediction in zip(rows, predictions, strict=True))
    accepted = [
        (label, prediction.intent)
        for (_, label, _), prediction in zip(rows, predictions, strict=True)
        if prediction.accepted
    ]
    accepted_correct = sum(expected == predicted for expected, predicted in accepted)
    return {
        "total": total,
        "top1_correct": correct,
        "accepted": len(accepted),
        "accepted_correct": accepted_correct,
        "wrong_accepted": len(accepted) - accepted_correct,
        "wrong_cancel_accepted": sum(e != "cancel" and p == "cancel" for e, p in accepted),
        "wrong_open_accepted": sum(e != "open_app" and p == "open_app" for e, p in accepted),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_directory", type=Path)
    args = parser.parse_args()
    directory = args.model_directory.resolve()
    train_rows, test_rows = examples(TRAINING), examples(HOLDOUT)

    def normalize(text):
        return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

    assert not {normalize(row[2]) for row in train_rows} & {normalize(row[2]) for row in test_rows}
    started = perf_counter()
    encoder = IntentEncoder(directory)
    load_ms = (perf_counter() - started) * 1000
    train_vectors = encode_rows(encoder, train_rows)
    weights, bias, temperature_scale = calibrated_head(train_vectors, train_rows)
    np.savez_compressed(
        directory / "intent_head.npz", version=MODEL_VERSION, intents=np.array(INTENTS),
        weights=weights, bias=bias,
    )
    model = IntentModel(encoder, weights, bias)
    predictions = []
    latency = []
    model.predict("query warmup")
    for _, _, text in test_rows:
        started = perf_counter()
        predictions.append(model.predict(text))
        latency.append((perf_counter() - started) * 1000)

    by_locale = {}
    for locale in HOLDOUT:
        indices = [index for index, row in enumerate(test_rows) if row[0] == locale]
        by_locale[locale] = summarize([test_rows[index] for index in indices], [predictions[index] for index in indices])

    overall = summarize(test_rows, predictions)
    reasons = []
    if overall["wrong_accepted"]:
        reasons.append("confident_wrong_intent")
    for locale, metrics in by_locale.items():
        if metrics["accepted_correct"] < metrics["total"] * 0.50:
            reasons.append(f"low_correct_coverage:{locale}")
    report = {
        "release_gate": {"passed": not reasons, "reasons": reasons},
        "asset_digests": model_file_digests(directory),
        "model_assets_bytes": sum((directory / name).stat().st_size for name in MODEL_FILES),
        "model_load_ms": round(load_ms, 2),
        "warm_cpu_p50_ms": round(float(np.percentile(latency, 50)), 2),
        "warm_cpu_p95_ms": round(float(np.percentile(latency, 95)), 2),
        "fit_examples": len(train_rows) - len(TRAINING) * len(INTENTS),
        "calibration_examples": len(TRAINING) * len(INTENTS),
        "score_threshold": MIN_SCORE,
        "margin_threshold": MIN_MARGIN,
        "calibration_scale": temperature_scale,
        "overall": overall,
        "locales": by_locale,
        "confusions": {
            f"{expected}->{actual}": count for (expected, actual), count in
            Counter((row[1], prediction.intent) for row, prediction in zip(test_rows, predictions, strict=True) if row[1] != prediction.intent).items()
        },
        "errors": [
            {"locale": locale, "expected": expected, "text": text,
             "predicted": prediction.intent, "score": round(prediction.score, 3), "accepted": prediction.accepted}
            for (locale, expected, text), prediction in zip(test_rows, predictions, strict=True)
            if prediction.intent != expected
        ],
    }
    (directory / "benchmark.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "errors"}, indent=2))


if __name__ == "__main__":
    main()
