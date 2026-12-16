"""OpenRouter model metadata lookup for image-input preflight."""

from __future__ import annotations

import time
from json import JSONDecodeError, loads
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from desktop_agent.application.errors import VoiceRequestError


class OpenRouterImageCapabilityChecker:
    """Require image support before Munshi records a request or captures the screen."""

    _MODELS_URL = "https://openrouter.ai/api/v1/models"
    _CACHE_SECONDS = 600
    _REQUEST_TIMEOUT_SECONDS = 8

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, bool]] = {}
        self._cache_lock = Lock()

    def supports_image(self, model_id: str, api_key: str) -> bool:
        """Return the catalog capability for an exact model ID, using a short cache."""
        now = time.monotonic()
        with self._cache_lock:
            cached = self._cache.get(model_id)
            if cached is not None and now - cached[0] < self._CACHE_SECONDS:
                return cached[1]

        query = urlencode({"input_modalities": "image", "q": model_id, "limit": 20})
        request = Request(
            f"{self._MODELS_URL}?{query}",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        try:
            with urlopen(request, timeout=self._REQUEST_TIMEOUT_SECONDS) as response:
                payload = loads(response.read())
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise VoiceRequestError(
                    "OpenRouter rejected the saved key. Re-enter it in Munshi Settings."
                ) from None
            if exc.code == 429:
                raise VoiceRequestError(
                    "OpenRouter is rate-limiting requests. Wait briefly and try again."
                ) from None
            raise VoiceRequestError(
                "Munshi could not verify image support. Check the network and try again."
            ) from None
        except (JSONDecodeError, OSError, TimeoutError, URLError, ValueError):
            raise VoiceRequestError(
                "Munshi could not verify image support. Check the network and try again."
            ) from None

        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise VoiceRequestError("OpenRouter returned invalid model capability data.")
        exact_model = next(
            (
                model
                for model in payload["data"]
                if isinstance(model, dict) and model.get("id") == model_id
            ),
            None,
        )
        architecture: dict[str, object] = {}
        if exact_model is not None:
            candidate = exact_model.get("architecture")
            if isinstance(candidate, dict):
                architecture = candidate
        modalities = architecture.get("input_modalities")
        supported = isinstance(modalities, list) and "image" in modalities
        with self._cache_lock:
            self._cache[model_id] = (time.monotonic(), supported)
        return supported
