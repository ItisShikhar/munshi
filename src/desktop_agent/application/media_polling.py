"""Shared bounded polling for media playback observations."""

import time
from concurrent.futures import ThreadPoolExecutor

MIN_PLAYBACK_POLL_SECONDS = 30.0
MAX_PLAYBACK_POLL_SECONDS = 60.0
PLAYBACK_POLL_INTERVAL_SECONDS = 0.25
TERMINAL_REASONS = {
    "windows_media_service_missing",
    "media_dependency_missing",
    "missing_app_or_title",
}


def poll_media_playback(
    verifier,
    application,
    query,
    timeout_seconds,
    *,
    min_seconds=MIN_PLAYBACK_POLL_SECONDS,
    max_seconds=MAX_PLAYBACK_POLL_SECONDS,
    interval_seconds=PLAYBACK_POLL_INTERVAL_SECONDS,
    check_interruption=None,
):
    if not (0 < min_seconds <= max_seconds and interval_seconds > 0):
        raise ValueError("Invalid media polling configuration")
    timeout = min(max_seconds, max(min_seconds, timeout_seconds))
    deadline = time.monotonic() + timeout
    attempts = 0
    result = {"status": "unavailable", "reason": "not_checked", "sessions": []}
    while True:
        if check_interruption is not None:
            check_interruption()
        remaining = deadline - time.monotonic()
        if attempts and remaining <= 0:
            return result | {"attempts": attempts, "poll_timeout_seconds": timeout}
        attempts += 1
        result = verifier.observe(
            application, query, timeout_seconds=min(1.0, max(0.01, remaining))
        )
        if result["status"] == "confirmed" or result.get("reason") in TERMINAL_REASONS:
            return result | {"attempts": attempts, "poll_timeout_seconds": timeout}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return result | {"attempts": attempts, "poll_timeout_seconds": timeout}
        time.sleep(min(interval_seconds, remaining))


def observe_media_with_audio(
    verifier,
    application,
    query,
    timeout_seconds,
    *,
    audio_observer=None,
    process_id=None,
    **poll_options,
):
    """Collect independent metadata and audio evidence; only metadata can confirm a track."""
    if audio_observer is None or process_id is None:
        return poll_media_playback(
            verifier, application, query, timeout_seconds, **poll_options
        ) | {
            "audio": {
                "status": "unavailable",
                "reason": "target_process_not_available",
                "sessions": [],
            }
        }
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="media-evidence") as pool:
        audio = pool.submit(audio_observer, process_id, 1.0)
        result = poll_media_playback(verifier, application, query, timeout_seconds, **poll_options)
        try:
            audio_result = audio.result()
        except Exception as exc:
            audio_result = {"status": "unavailable", "reason": type(exc).__name__, "sessions": []}
    return result | {"audio": audio_result}
