"""OpenRouter speech-to-text adapter using the dedicated transcription API."""

import base64
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from desktop_agent.application.errors import VoiceRequestError
from desktop_agent.application.usage_context import request_id_context
from desktop_agent.infrastructure.providers.retry_policy import retry_request


class OpenRouterTranscriber:
    """Transcribe one in-memory WAV recording without saving or logging it."""

    _TRANSCRIPTIONS_URL = "https://openrouter.ai/api/v1/audio/transcriptions"
    _REQUEST_TIMEOUT_SECONDS = 35

    def __init__(self, diagnostics=None, retry_settings_provider=None) -> None:
        self._diagnostics = diagnostics
        self._retry_settings_provider = retry_settings_provider

    def _record_usage(self, model_id: str, usage: object) -> None:
        request_id = request_id_context.get()
        if request_id and self._diagnostics is not None:
            try:
                self._diagnostics.record_usage(
                    request_id,
                    "transcription",
                    model_id,
                    usage if isinstance(usage, dict) else {},
                    provider="openrouter",
                )
            except OSError:
                logging.getLogger(__name__).warning("Could not save transcription usage metadata")

    def transcribe(self, audio_wav: bytes, api_key: str, model_id: str) -> str:
        """Send a bounded WAV request and return only the transcript text."""
        payload = json.dumps(
            {
                "model": model_id,
                "input_audio": {
                    "data": base64.b64encode(audio_wav).decode("ascii"),
                    "format": "wav",
                },
            }
        ).encode("utf-8")
        request = Request(
            self._TRANSCRIPTIONS_URL,
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            retry_settings = (
                self._retry_settings_provider() if self._retry_settings_provider else None
            )
            result = retry_request(
                lambda: self._post_json(request),
                retry_count=getattr(retry_settings, "llm_retry_count", 6),
                delay_seconds=getattr(retry_settings, "llm_retry_delay_seconds", 1.0),
                on_retry=self._record_retry,
            )
        except HTTPError as exc:
            self._record_usage(model_id, None)
            if exc.code == 401:
                raise VoiceRequestError(
                    "OpenRouter rejected the saved key (HTTP 401). Re-enter it in Munshi Settings."
                ) from None
            if exc.code == 403:
                raise VoiceRequestError(
                    "OpenRouter denied this request (HTTP 403). Check the key's permissions "
                    "and any workspace restrictions."
                ) from None
            if exc.code == 402:
                raise VoiceRequestError(
                    "OpenRouter needs available credits or a higher key spend limit "
                    "(HTTP 402). Check your OpenRouter credits and key limits."
                ) from None
            if exc.code == 429:
                raise VoiceRequestError(
                    "OpenRouter is rate-limiting transcription requests (HTTP 429). "
                    "Wait briefly and try again."
                ) from None
            if exc.code in (400, 422):
                raise VoiceRequestError(
                    f"OpenRouter rejected the transcription request (HTTP {exc.code}). "
                    "Check the transcription model in Settings and try again."
                ) from None
            if exc.code == 404:
                raise VoiceRequestError(
                    "OpenRouter could not find the transcription model (HTTP 404). "
                    "Check the transcription model ID in Settings."
                ) from None
            if exc.code == 413:
                raise VoiceRequestError(
                    "OpenRouter rejected the audio payload as too large (HTTP 413)."
                ) from None
            raise VoiceRequestError(
                f"OpenRouter's transcription service failed (HTTP {exc.code}). "
                "Retry later or choose another transcription model."
            ) from None
        except (json.JSONDecodeError, OSError, TimeoutError, URLError, ValueError):
            self._record_usage(model_id, None)
            raise VoiceRequestError(
                "Munshi could not reach OpenRouter for transcription. Check the network and retry."
            ) from None

        self._record_usage(model_id, result.get("usage"))
        transcript = result.get("text", "").strip()
        if not transcript:
            raise VoiceRequestError("No words were transcribed. Try speaking again.")
        return transcript[:4_000]

    def _post_json(self, request: Request) -> dict:
        with urlopen(request, timeout=self._REQUEST_TIMEOUT_SECONDS) as response:
            return json.loads(response.read())

    def _record_retry(self, retry: int, error: Exception) -> None:
        request_id = request_id_context.get()
        if request_id and self._diagnostics is not None:
            self._diagnostics.record_event(
                request_id,
                "openrouter_retry_scheduled",
                stage="transcription",
                retry=retry,
                exception_type=type(error).__name__,
            )
