"""Model-selector metadata from public pricing and provider performance data."""

import json
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median
from urllib.parse import quote
from urllib.request import Request, urlopen

from desktop_agent.domain.providers import (
    MODEL_CAPABILITIES,
    OPENAI_PRICE_CHECK_DATE,
    OPENAI_REFERENCE_PRICES,
    PER_SECOND_AUDIO_MODELS,
)



def model_capability(model_id):
    if not isinstance(model_id, str):
        return None
    return MODEL_CAPABILITIES.get(model_id.split(":", 1)[0])


def friendly_model_label(label):
    """Explain routing and thinking settings without internal model jargon."""
    replacements = {
        "Nitro, Fast, low": "Fast · Quick",
        "Nitro, medium": "Fast · Balanced",
        "Nitro, low": "Fast · Quick",
        "Nitro, high": "Fast · Deep",
        "default routing, medium": "Standard · Balanced",
        "default routing, low": "Standard · Quick",
        "Fast, low": "Fast · Quick",
    }
    for old, new in replacements.items():
        label = label.replace(old, new)
    return label


def _number(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number >= 0 else None
    except (ValueError, InvalidOperation, TypeError):
        return None


def _amount(value):
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def catalog_price(model_id, model):
    """Format catalog rates with explicit units, or decline unknown rates."""
    prices = model.get("pricing") if isinstance(model, dict) else None
    if not isinstance(prices, dict):
        return "Price unavailable"
    prompt, completion = _number(prices.get("prompt")), _number(prices.get("completion"))
    if prompt is None:
        return "Price unavailable"
    if model_id in PER_SECOND_AUDIO_MODELS:
        price = f"${_amount(prompt * 60)} per minute of audio"
        return price if completion == 0 else price + "  ·  Text price unavailable"
    if (model.get("architecture") or {}).get("output_modalities") == ["transcription"]:
        if model_id not in {"openai/gpt-4o-mini-transcribe", "openai/gpt-4o-transcribe"}:
            return "Price units unavailable"
    if completion is None:
        return "Price unavailable"
    return f"Input ${_amount(prompt * 1_000_000)} / million tokens  ·  Output ${_amount(completion * 1_000_000)} / million tokens"


def speed_summary(endpoints):
    """Describe the range of provider-reported 30 minute median throughputs."""
    values = []
    for endpoint in endpoints if isinstance(endpoints, list) else ():
        data = endpoint.get("throughput_last_30m") if isinstance(endpoint, dict) else None
        value = _number(data.get("p50")) if isinstance(data, dict) else None
        if value is not None and value > 0:
            values.append(value)
    if not values:
        return "Speed unavailable"
    low, high = min(values), max(values)
    speed = _amount(low) if low == high else f"{_amount(low)}-{_amount(high)}"
    return f"Writes {speed} tokens/sec (provider estimate)"


def _read_json(url):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "Munshi/1.0"})
    with urlopen(request, timeout=6) as response:
        return json.load(response)


def fetch_catalog():
    data = _read_json("https://openrouter.ai/api/v1/models?output_modalities=all")
    rows = data.get("data", []) if isinstance(data, dict) else []
    return {
        row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
    }


def fetch_speed(model_id):
    model_id = model_id.split(":", 1)[0]
    parts = model_id.split("/")
    if len(parts) != 2 or not all(parts):
        return "Speed unavailable"
    try:
        path = "/".join(quote(part, safe="") for part in parts)
        data = _read_json(f"https://openrouter.ai/api/v1/models/{path}/endpoints")
        return speed_summary(data.get("data", {}).get("endpoints", []))
    except (OSError, ValueError, TypeError, AttributeError):
        return "Speed unavailable"


def local_call_speeds(root, max_runs=80):
    """Summarize successful local diagnostic timings without exposing request content."""
    samples = defaultdict(list)
    try:
        runs = sorted(
            (p for p in Path(root).iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True
        )[:max_runs]
    except OSError:
        return {}
    for run in runs:
        provider = transcription = None
        try:
            with (run / "events.jsonl").open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    kind = event.get("event", "")
                    if kind == "voice_processing_started":
                        provider, transcription = (
                            event.get("provider"),
                            event.get("transcription_model"),
                        )
                        continue
                    if kind == "transcription_completed":
                        key_provider, model = provider, transcription
                    elif kind == "llm_call_completed":
                        key_provider, model = event.get("provider"), event.get("model_id")
                    elif (
                        isinstance(kind, str)
                        and kind.endswith("_request_finished")
                        and event.get("error") is None
                    ):
                        key_provider, model = "openrouter", event.get("model")
                    else:
                        continue
                    duration = event.get("api_latency_ms", event.get("duration_ms"))
                    if (
                        not isinstance(model, str)
                        or not isinstance(key_provider, str)
                        or type(duration) not in (int, float)
                        or duration <= 0
                    ):
                        continue
                    # Decision responses may contain a dated canonical model slug.
                    model = re.sub(r"-\d{8}(?=(:|$))", "", model)
                    key = f"{key_provider}|{model}"
                    if len(samples[key]) < 20:
                        samples[key].append(duration / 1000)
        except OSError:
            continue
    return {
        key: f"{median(values):.1f} sec/request ({len(values)} past {'call' if len(values) == 1 else 'calls'})"
        for key, values in samples.items()
        if values
    }


def model_metrics(details):
    """Compact the detail line while retaining the full wording for tooltips."""
    metrics = []
    for part in details.split("  ·  "):
        if part.startswith("Reference price checked "):
            continue
        if part.startswith("Input "):
            metrics.append(("arrow-up", part.replace(" / million tokens", "/1M")))
        elif part.startswith("Output "):
            metrics.append(("arrow-down", part.replace(" / million tokens", "/1M")))
        elif "per minute of audio" in part:
            metrics.append(("coins", part.replace(" per minute of audio", "/min")))
        elif part.startswith("Writes "):
            metrics.append(("clock", part[7:].replace("tokens/sec (provider estimate)", "tok/s")))
        elif "sec/request" in part:
            metrics.append(("clock", part.split(" sec/request", 1)[0] + "s"))
        elif "price" in part.lower():
            metrics.append(("coins", "--"))
    return metrics


def model_details(provider, model_id, catalog=None, speeds=None, local_speeds=None):
    if not isinstance(model_id, str) or not model_id or model_id in {"off", "__custom__"}:
        return ""
    actual_id = model_id
    model_id = model_id.split(":", 1)[0]
    observed = (local_speeds or {}).get(f"{provider}|{actual_id}")
    if provider == "openai":
        price = OPENAI_REFERENCE_PRICES.get(model_id, "Price unavailable")
        reference = (
            f"  ·  Reference price checked {OPENAI_PRICE_CHECK_DATE}; may be outdated"
            if price != "Price unavailable" else ""
        )
        return f"{price}{reference}  ·  {observed or 'Speed not available'}"
    model = (catalog or {}).get(model_id)
    price = catalog_price(model_id, model)
    speed = observed or (speeds or {}).get(model_id, "Speed not available")
    if speed == "Speed unavailable":
        speed = "Speed not available"
    return f"{price}  ·  {speed}"
