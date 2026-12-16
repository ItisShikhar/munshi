"""Direct OpenAI speech-to-text adapter."""

import logging

from desktop_agent.application.errors import VoiceRequestError
from desktop_agent.application.usage_context import request_id_context
from desktop_agent.infrastructure.providers.retry_policy import retry_request


class OpenAITranscriber:
    """Transcribe an in-memory WAV recording through OpenAI's audio API."""

    _REQUEST_TIMEOUT_SECONDS = 35

    def __init__(self, diagnostics=None, retry_settings_provider=None) -> None:
        self._diagnostics = diagnostics
        self._retry_settings_provider = retry_settings_provider

    def transcribe(self, audio_wav: bytes, api_key: str, model_id: str) -> str:
        """Return a bounded transcript without saving or logging the audio."""
        try:
            from io import BytesIO

            from openai import OpenAI

            client = OpenAI(
                api_key=api_key,
                timeout=self._REQUEST_TIMEOUT_SECONDS,
                max_retries=0,
            )
            settings = self._retry_settings_provider() if self._retry_settings_provider else None
            response = retry_request(
                lambda: client.audio.transcriptions.create(
                    model=model_id,
                    file=("request.wav", BytesIO(audio_wav), "audio/wav"),
                ),
                retry_count=getattr(settings, "llm_retry_count", 6),
                delay_seconds=getattr(settings, "llm_retry_delay_seconds", 1.0),
                on_retry=self._record_retry,
            )
        except Exception as exc:
            self._record_usage(model_id, None)
            self._record_failure(type(exc).__name__)
            status_code = getattr(exc, "status_code", None)
            if status_code == 401:
                raise VoiceRequestError(
                    "OpenAI rejected the saved key (HTTP 401). Re-enter it in Settings."
                ) from None
            if status_code == 403:
                raise VoiceRequestError(
                    "OpenAI denied this transcription request (HTTP 403). Check the key's permissions."
                ) from None
            if status_code == 429:
                raise VoiceRequestError(
                    "OpenAI is rate-limiting transcription requests (HTTP 429). Wait briefly and retry."
                ) from None
            if status_code in {400, 404, 413, 422}:
                raise VoiceRequestError(
                    f"OpenAI rejected the transcription request (HTTP {status_code}). "
                    "Check the transcription model and audio, then retry."
                ) from None
            raise VoiceRequestError(
                "Munshi could not complete direct OpenAI transcription. Check the model, network, "
                "and key, then retry."
            ) from None

        self._record_usage(model_id, self._usage_payload(response))
        raw_transcript = getattr(response, "text", None)
        transcript = raw_transcript.strip() if isinstance(raw_transcript, str) else ""
        if not transcript:
            raise VoiceRequestError("No words were transcribed. Try speaking again.")
        return transcript[:4_000]

    @staticmethod
    def _usage_payload(response: object) -> dict:
        usage = getattr(response, "usage", None)
        if usage is None:
            return {}
        dump = getattr(usage, "model_dump", None)
        if callable(dump):
            value = dump()
            return value if isinstance(value, dict) else {}
        return usage if isinstance(usage, dict) else {}

    def _record_usage(self, model_id: str, usage: dict | None) -> None:
        request_id = request_id_context.get()
        if request_id and self._diagnostics is not None:
            try:
                self._diagnostics.record_usage(
                    request_id, "transcription", model_id, usage or {}, provider="openai"
                )
            except OSError:
                logging.getLogger(__name__).warning("Could not save transcription usage metadata")

    def _record_retry(self, retry: int, error: Exception) -> None:
        request_id = request_id_context.get()
        if request_id and self._diagnostics is not None:
            self._diagnostics.record_event(
                request_id,
                "openai_retry_scheduled",
                stage="transcription",
                provider="openai",
                retry=retry,
                exception_type=type(error).__name__,
            )

    def _record_failure(self, exception_type: str) -> None:
        request_id = request_id_context.get()
        if request_id and self._diagnostics is not None:
            self._diagnostics.record_event(
                request_id,
                "transcription_failed",
                provider="openai",
                exception_type=exception_type,
            )
