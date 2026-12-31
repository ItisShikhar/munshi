"""Local voice-request screenshots and redacted stage logs for development."""

import json
import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import Condition, Lock, RLock
from time import perf_counter
from uuid import uuid4

from desktop_agent.domain.sensitive_text import redact_payload, redact_secrets
from desktop_agent.infrastructure.paths import diagnostics_root_path


class LocalVoiceRequestDiagnostics:
    """Write request images, transcript, answer, and event logs under the repo temp folder."""

    _REQUEST_ID_PATTERN = re.compile(r"\A\d{8}T\d{6}_\d{6}_[0-9a-f]{10}\Z")
    _IMAGE_MIME_TYPES = {".webp": "image/webp", ".jpg": "image/jpeg", ".png": "image/png"}
    _TERMINAL_EVENTS = frozenset(
        {
            "request_completed",
            "request_failed",
            "request_cancelled",
            "no_speech_detected",
        }
    )
    _MAX_PENDING_IMAGE_WRITES = 8

    def __init__(self, root: Path | None = None, *, enabled: bool = True) -> None:
        self._root = root or diagnostics_root_path()
        self._enabled = bool(enabled)
        self._storage_lock = RLock()
        self._file_requests: set[str] = set()
        self._memory_usage: dict[str, list[dict]] = {}
        self._unrecorded_usage: list[dict] = []
        self._lock = Lock()
        self._writer_idle = Condition(self._lock)
        self._request_started_at: dict[str, float] = {}
        self._decision_exchange_counts: dict[str, int] = {}
        self._model_exchange_counts: dict[str, int] = {}
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="request-diagnostics")
        self._pending: dict[str, int] = {}
        self._finalizing: set[str] = set()
        self._pending_images = 0
        self._closed = False
        self._activity_listener = None

    def set_enabled(self, enabled: bool) -> None:
        """Stop or permit disk recording without interrupting live activity."""
        with self._storage_lock:
            self._enabled = bool(enabled)

    def _recording(self, request_id: str) -> bool:
        return self._enabled and request_id in self._file_requests

    def set_activity_listener(self, listener: Callable[[str, dict], None] | None) -> None:
        """Publish user-visible progress without affecting diagnostic writes."""
        self._activity_listener = listener

    def _publish_activity(self, request_id: str, payload: dict) -> None:
        if self._activity_listener is not None:
            try:
                self._activity_listener(request_id, redact_payload(payload))
            except Exception:
                logging.getLogger(__name__).exception("Could not publish request activity")

    def begin_request(self) -> str:
        """Create a request ID and, when enabled, a diagnostic folder."""
        created_at = datetime.now()
        request_id = f"{created_at:%Y%m%dT%H%M%S}_{created_at:%f}_{uuid4().hex[:10]}"
        with self._storage_lock:
            if self._enabled:
                self._request_directory(request_id).mkdir(parents=True, exist_ok=False)
                (self._request_directory(request_id) / "usage.jsonl").touch(exist_ok=False)
                self._file_requests.add(request_id)
        with self._lock:
            self._request_started_at[request_id] = perf_counter()
        self.record_event(request_id, "request_started")
        return request_id

    def record_event(self, request_id: str, event: str, **details: object) -> None:
        """Append a JSON event; tool-choice explanations may contain screen observations."""
        entry = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "request_id": request_id,
            "event": event,
            "elapsed_ms": round(
                max(0.0, perf_counter() - self._request_started_at.get(request_id, perf_counter()))
                * 1000
            ),
            **details,
        }
        encoded = json.dumps(redact_payload(entry), ensure_ascii=True, default=lambda value: redact_secrets(str(value))) + "\n"
        path = self._request_directory(request_id) / "events.jsonl"
        if not self._recording(request_id):
            if event in self._TERMINAL_EVENTS:
                with self._lock:
                    self._request_started_at.pop(request_id, None)
                    self._decision_exchange_counts.pop(request_id, None)
                    self._model_exchange_counts.pop(request_id, None)
                    self._finalizing.discard(request_id)
        elif event in self._TERMINAL_EVENTS:
            with self._lock:
                if request_id in self._finalizing or request_id not in self._request_started_at:
                    return
                self._finalizing.add(request_id)
                if self._pending.get(request_id) and not self._closed:
                    self._writer.submit(self._finalize, request_id, path, encoded)
                    return
                self._writer_idle.wait_for(lambda: request_id not in self._pending)
            self._finalize(request_id, path, encoded)
        else:
            self._append_event(path, encoded)
        if event in {
            "llm_call_started",
            "decision_call_started",
            "llm_retry_scheduled",
            "llm_call_failed",
            "planner_tool_choice_explained",
            "request_planning_failed",
            "request_plan_unavailable",
            "conditional_plan_repair_requested",
            "screenshot_target_planning_failed",
            "approval_requested",
            "pointer_interrupted",
            "pointer_resumed",
            "request_planner_tool_completed",
            "visual_ocr_observation_completed",
        }:
            self._publish_activity(request_id, {"type": "event", "event": event, **details})

    def _append_event(self, path: Path, encoded: str) -> None:
        with self._storage_lock:
            if not self._recording(path.parent.name):
                return
            with self._lock, path.open("a", encoding="utf-8") as log_file:
                log_file.write(encoded)

    def _finalize(self, request_id: str, path: Path, terminal_event: str) -> None:
        try:
            with self._storage_lock:
                if self._recording(request_id):
                    self._append_event(path, terminal_event)
                    self._write_timeline(request_id)
        except OSError:
            logging.getLogger(__name__).warning("Could not finalize request diagnostics")
        finally:
            with self._lock:
                self._request_started_at.pop(request_id, None)
                self._decision_exchange_counts.pop(request_id, None)
                self._model_exchange_counts.pop(request_id, None)
                self._finalizing.discard(request_id)

    def queue_artifact(
        self,
        request_id: str,
        write: Callable[[], object],
        *,
        optional_image: bool = False,
        prepare: Callable[[], None] | None = None,
    ) -> bool:
        """Queue an artifact, preparing it outside the storage lock if needed."""

        def perform() -> None:
            try:
                if prepare is not None:
                    prepare()
                with self._storage_lock:
                    write()
            except Exception as exc:
                try:
                    self.record_event(
                        request_id, "diagnostic_write_failed", error_type=type(exc).__name__
                    )
                except OSError:
                    pass
                logging.getLogger(__name__).warning("Could not write a request diagnostic artifact")
            finally:
                with self._lock:
                    remaining = self._pending[request_id] - 1
                    if remaining:
                        self._pending[request_id] = remaining
                    else:
                        self._pending.pop(request_id)
                        self._writer_idle.notify_all()
                    if optional_image:
                        self._pending_images -= 1

        with self._lock:
            if (
                self._closed
                or request_id not in self._request_started_at
                or request_id in self._finalizing
                or (optional_image and self._pending_images >= self._MAX_PENDING_IMAGE_WRITES)
            ):
                return False
            self._pending[request_id] = self._pending.get(request_id, 0) + 1
            if optional_image:
                self._pending_images += 1
            self._writer.submit(perform)
            return True

    def close(self) -> None:
        """Drain accepted diagnostic jobs on app shutdown."""
        with self._lock:
            self._closed = True
        self._writer.shutdown(wait=True)

    def _write_timeline(self, request_id: str) -> None:
        """Render a readable timing summary while keeping request content private."""
        event_path = self._request_directory(request_id) / "events.jsonl"
        safe_fields = (
            "stage",
            "duration_ms",
            "intent",
            "attempt",
            "max_attempts",
            "attempt_count",
            "retry_count",
            "step_number",
            "step_limit",
            "origin_x",
            "origin_y",
            "target_x",
            "target_y",
            "cursor_mode",
            "input_mode",
            "model",
            "model_id",
            "width",
            "height",
            "application_reference",
            "launched",
            "activated",
            "includes_click",
            "character_count",
            "target_field",
            "os_error_code",
            "characters_sent",
            "candidate_count",
            "final_candidate_count",
            "shortlisted_count",
            "selection_status",
            "selected_probability",
            "confidence",
            "round_number",
            "batch_number",
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "api_latency_ms",
            "output_tokens_per_second",
            "node_index",
            "phase",
            "cursor_x",
            "cursor_y",
            "foreground_window_handle",
            "foreground_process_id",
            "foreground_title",
            "expected_window_handle",
            "expected_process_id",
            "expected_window_title",
            "windows_under_pointer",
            "requested_input_count",
            "inserted_input_count",
            "button",
            "files",
            "sent_to_model",
            "view",
            "failure_code",
            "exception_type",
            "finish_reason",
            "tool_call_count",
            "invalid_tool_call_count",
            "output_tokens",
            "reasoning_tokens",
            "status_code",
            "probe_id",
            "capture_ms",
            "inference_ms",
            "detection_count",
            "provider",
            "error_type",
            "error_message",
            "image",
            "artifacts_queued",
            "capture_id",
            "queue_delay_ms",
            "job_id",
            "prefetch",
            "question_count",
            "accepted_questions",
            "wait_ms",
            "timed_out",
            "unused",
            "ocr_decision_step_count",
            "ocr_decision_candidate",
            "ocr_decision_job_id",
            "ocr_decision_action_succeeded",
            "validation_issues",
            "mode",
            "probability",
            "capture_ms",
            "preprocess_ms",
            "convert_resize_ms",
            "encode_ms",
            "encoded_bytes",
            "encoded_width",
            "encoded_height",
            "ocr_ms",
            "ui_tag_ms",
            "api_ms",
            "text_bytes",
            "local_check_ms",
            "local_blocker",
            "readiness_source",
            "local_model",
            "local_status",
            "local_margin",
            "tile_count",
            "cycle",
            "cycle_attempt",
            "cycles",
            "fallback_check_ms",
            "launch_method",
            "launch_methods",
            "window_handle",
            "process_id",
            "found",
            "bounds",
        )
        lines = [
            "# Munshi request timeline",
            "",
            "Times are measured from the request start (double Ctrl or text submit).",
            "",
        ]
        entries: list[dict[str, object]] = []
        for raw_line in event_path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(raw_line)
            except (ValueError, TypeError):
                continue
            if not isinstance(entry, dict):
                continue
            entries.append(entry)
            elapsed = entry.get("elapsed_ms")
            event_name = str(entry.get("event", "event")).replace("_", " ")
            details = [f"{key}={entry[key]}" for key in safe_fields if key in entry]
            suffix = f" ({', '.join(details)})" if details else ""
            timestamp = entry.get("timestamp", "")
            lines.append(f"- **+{elapsed} ms** `{timestamp}` - {event_name}{suffix}")

        (self._request_directory(request_id) / "timeline.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    def save_image(
        self,
        request_id: str,
        image_bytes: bytes,
        mime_type: str,
        file_name: str,
        width: int,
        height: int,
        *,
        local_diagnostic: bool = False,
        activity_label: str | None = None,
        activity_process_id: int | None = None,
    ) -> Path | None:
        """Publish a screenshot, saving it only when recording is enabled."""
        suffix = Path(file_name).suffix.lower()
        if (
            Path(file_name).name != file_name
            or suffix not in self._IMAGE_MIME_TYPES
            or self._IMAGE_MIME_TYPES[suffix] != mime_type
        ):
            raise ValueError("Invalid screenshot filename.")
        request_directory = self._request_directory(request_id)
        path = None
        with self._storage_lock:
            if self._recording(request_id):
                directory = (
                    request_directory / "local-diagnostics" if local_diagnostic else request_directory
                )
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / file_name
                path.write_bytes(image_bytes)
                self.record_event(
                    request_id,
                    "screenshot_saved",
                    filename=path.relative_to(request_directory).as_posix(),
                    mime_type=mime_type,
                    byte_count=len(image_bytes),
                    width=width,
                    height=height,
                )
        if not file_name.startswith(("icon-check-", "launch-probe-")):
            self._publish_activity(
                request_id,
                {
                    "type": "screenshot",
                    "path": str(path) if path is not None else None,
                    "image_bytes": image_bytes if path is None else None,
                    "filename": file_name,
                    "label": activity_label,
                    "process_id": activity_process_id,
                },
            )
        return path

    def save_transcript(self, request_id: str, transcript: str) -> Path | None:
        """Save the user's transcribed request as a UTF-8 local diagnostic artifact."""
        if transcript.strip():
            self._publish_activity(request_id, {"type": "transcript", "text": transcript})
        return self._save_text_artifact(request_id, "transcript.txt", transcript)

    def queue_audio_recording(self, request_id: str, audio_wav: bytes) -> bool:
        """Queue the captured WAV only for a request with local diagnostics enabled."""
        with self._storage_lock:
            if not self._recording(request_id):
                return False
            recording = bytes(audio_wav)

            def write() -> None:
                if not self._recording(request_id):
                    return
                (self._request_directory(request_id) / "audio.wav").write_bytes(recording)
                self.record_event(request_id, "audio_recording_saved", byte_count=len(recording))

            return self.queue_artifact(request_id, write)

    def save_answer(self, request_id: str, answer: str) -> Path | None:
        """Save the model's answer as a UTF-8 local diagnostic artifact."""
        return self._save_text_artifact(request_id, "answer.txt", answer)

    def save_decision_exchange(
        self,
        request_id: str,
        stage: str,
        request_payload: dict[str, object],
        response_payload: object | None,
        *,
        error: dict[str, object] | None = None,
    ) -> Path | None:
        """Save one credential-free Decisions API request and response for inspection."""
        if response_payload is not None:
            self._publish_activity(
                request_id,
                {
                    "type": "decision_response",
                    "stage": stage,
                    "response": response_payload,
                    "success": error is None
                    and not (isinstance(response_payload, dict) and response_payload.get("error")),
                },
            )
        if not self._recording(request_id):
            return None
        with self._storage_lock:
            if not self._recording(request_id):
                return None
            request_directory = self._request_directory(request_id)
            exchange_directory = request_directory / "decision-exchanges"
            exchange_directory.mkdir(parents=True, exist_ok=True)
            safe_stage = re.sub(r"[^a-zA-Z0-9_-]", "_", stage)
            with self._lock:
                exchange_number = self._decision_exchange_counts.get(request_id, 0) + 1
                self._decision_exchange_counts[request_id] = exchange_number
                path = exchange_directory / f"{exchange_number:03d}-{safe_stage}.json"
                request_copy = json.loads(json.dumps(request_payload, ensure_ascii=False, default=str))
                self._save_inline_images(
                    request_copy, exchange_directory / f"{exchange_number:03d}-{safe_stage}-attachments"
                )
                exchange = {
                    "stage": stage,
                    "request": request_copy,
                    "response": response_payload,
                    "error": error,
                }
                path.write_text(
                    json.dumps(redact_payload(exchange), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            return path

    def save_model_exchange(
        self,
        request_id: str,
        stage: str,
        request_payload: dict[str, object],
        response_payload: object | None,
        *,
        error: dict[str, object] | None = None,
    ) -> Path | None:
        """Save a credential-free LangChain request and response with exact image inputs."""
        with self._storage_lock:
            if not self._recording(request_id):
                return None
            request_directory = self._request_directory(request_id)
            exchange_directory = request_directory / "model-exchanges"
            exchange_directory.mkdir(parents=True, exist_ok=True)
            safe_stage = re.sub(r"[^a-zA-Z0-9_-]", "_", stage)
            with self._lock:
                exchange_number = self._model_exchange_counts.get(request_id, 0) + 1
                self._model_exchange_counts[request_id] = exchange_number
            prefix = f"{exchange_number:03d}-{safe_stage}"
            request_copy = json.loads(json.dumps(request_payload, ensure_ascii=False, default=str))
            self._save_inline_images(request_copy, exchange_directory / f"{prefix}-attachments")
            path = exchange_directory / f"{prefix}.json"
            exchange = {
                "stage": stage,
                "request": request_copy,
                "response": response_payload,
                "error": error,
            }
            path.write_text(
                json.dumps(redact_payload(exchange), ensure_ascii=False, indent=2, default=lambda value: redact_secrets(str(value))) + "\n",
                encoding="utf-8",
            )
            return path

    def queue_model_exchange(
        self,
        request_id: str,
        stage: str,
        request_payload: dict[str, object],
        response_payload: object | None,
        *,
        error: dict[str, object] | None = None,
    ) -> bool:
        if response_payload is not None:
            response = response_payload if isinstance(response_payload, dict) else {}
            self._publish_activity(
                request_id,
                {
                    "type": "model_response",
                    "stage": stage,
                    "content": response.get("content"),
                    "tool_calls": response.get("tool_calls", []),
                    "success": error is None and not response.get("error"),
                },
            )
        if not self._recording(request_id):
            return False
        request, response, failure = deepcopy((request_payload, response_payload, error))
        return self.queue_artifact(
            request_id,
            lambda: self.save_model_exchange(
                request_id,
                stage,
                request,
                response,
                error=failure,
            ),
        )

    @staticmethod
    def _save_inline_images(value: object, attachments_directory: Path) -> None:
        """Replace embedded data URLs with files so the saved prompt remains inspectable."""
        if isinstance(value, dict):
            image_url = value.get("url")
            if (
                isinstance(image_url, str)
                and image_url.startswith("data:")
                and ";base64," in image_url
            ):
                import base64

                header, encoded = image_url.split(",", 1)
                mime_type = header[5:].split(";", 1)[0]
                suffix = {"image/webp": ".webp", "image/png": ".png", "image/jpeg": ".jpg"}.get(
                    mime_type, ".bin"
                )
                attachments_directory.mkdir(parents=True, exist_ok=True)
                filename = f"image-{len(list(attachments_directory.iterdir())) + 1:02d}{suffix}"
                (attachments_directory / filename).write_bytes(base64.b64decode(encoded))
                value.clear()
                value.update(
                    {
                        "attachment": f"{attachments_directory.name}/{filename}",
                        "mime_type": mime_type,
                    }
                )
                return
            for child in value.values():
                LocalVoiceRequestDiagnostics._save_inline_images(child, attachments_directory)
        elif isinstance(value, list):
            for child in value:
                LocalVoiceRequestDiagnostics._save_inline_images(child, attachments_directory)

    def request_directory(self, request_id: str) -> Path | None:
        """Return the diagnostic folder only while recording is enabled."""
        with self._storage_lock:
            return self._request_directory(request_id) if self._recording(request_id) else None

    def record_usage(
        self,
        request_id: str,
        stage: str,
        model_id: str,
        usage: dict,
        provider: str = "openrouter",
    ) -> None:
        """Append provider-reported token counts without storing request content."""

        def count(value: object) -> int | None:
            return value if type(value) is int and value >= 0 else None

        input_tokens = count(usage.get("input_tokens", usage.get("prompt_tokens")))
        output_tokens = count(usage.get("output_tokens", usage.get("completion_tokens")))
        total_tokens = count(usage.get("total_tokens"))
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
        cost_value = next(
            (
                usage[key]
                for key in ("cost", "total_cost", "cost_usd")
                if type(usage.get(key)) in (int, float) and usage[key] >= 0
            ),
            None,
        )
        cost_usd = (
            float(cost_value) if type(cost_value) in (int, float) and cost_value >= 0 else None
        )
        output_details = (
            usage.get("output_token_details") or usage.get("completion_tokens_details") or {}
        )
        reasoning_tokens = (
            count(output_details.get("reasoning", output_details.get("reasoning_tokens")))
            if isinstance(output_details, dict)
            else None
        )
        normalized_input_details = usage.get("input_token_details") or {}
        provider_input_details = usage.get("prompt_tokens_details") or {}

        def cache_count(normalized_key: str, provider_key: str) -> int | None:
            for details, key in (
                (normalized_input_details, normalized_key),
                (provider_input_details, provider_key),
            ):
                if isinstance(details, dict):
                    value = count(details.get(key))
                    if value is not None:
                        return value
            return None

        entry = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "stage": stage,
            "provider": provider,
            "model": model_id,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "cache_read_tokens": cache_count("cache_read", "cached_tokens"),
            "cache_write_tokens": cache_count("cache_creation", "cache_write_tokens"),
            "total_tokens": total_tokens,
            "cost_usd": cost_usd,
        }
        with self._storage_lock:
            self._memory_usage.setdefault(request_id, []).append(entry)
            if self._recording(request_id):
                path = self._request_directory(request_id) / "usage.jsonl"
                with self._lock, path.open("a", encoding="utf-8") as usage_file:
                    usage_file.write(json.dumps(entry, ensure_ascii=True) + "\n")
            else:
                self._unrecorded_usage.append(entry)

    def request_usage(self, request_id: str) -> dict[str, int | bool] | None:
        """Return only provider-reported counts for one request, if available."""
        path = self._request_directory(request_id) / "usage.jsonl"
        with self._storage_lock:
            cached = self._memory_usage.get(request_id)
            if cached is not None:
                lines = [json.dumps(entry) for entry in cached]
            else:
                with self._lock:
                    try:
                        lines = path.read_text(encoding="utf-8").splitlines()
                    except OSError:
                        return None
        totals = {"input_tokens": 0, "output_tokens": 0}
        seen = set()
        incomplete = False
        for line in lines:
            try:
                entry = json.loads(line)
            except (ValueError, TypeError):
                incomplete = True
                continue
            if not isinstance(entry, dict):
                incomplete = True
                continue
            for key in totals:
                value = entry.get(key)
                if type(value) is int and value >= 0:
                    totals[key] += value
                    seen.add(key)
                else:
                    incomplete = True
        if not seen:
            return None
        return {**{key: totals[key] for key in seen}, "incomplete": incomplete}

    def usage_totals(self) -> dict[str, int | float]:
        """Sum available local records. Missing counts remain explicitly incomplete."""
        totals = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "reasoning_tokens": 0,
            "calls": 0,
            "calls_without_total": 0,
            "calls_without_cost": 0,
            "cost_usd": 0.0,
        }
        with self._storage_lock:
            unrecorded = list(self._unrecorded_usage)
        for entry in unrecorded:
            totals["calls"] += 1
            if type(entry.get("total_tokens")) is not int:
                totals["calls_without_total"] += 1
            if type(entry.get("cost_usd")) not in (int, float):
                totals["calls_without_cost"] += 1
            else:
                totals["cost_usd"] += float(entry["cost_usd"])
            for field in ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens"):
                if type(entry.get(field)) is int and entry[field] >= 0:
                    totals[field] += entry[field]
        if not self._root.exists():
            return totals
        with self._lock:
            for path in self._root.glob("*/usage.jsonl"):
                try:
                    lines = path.read_text(encoding="utf-8").splitlines()
                except OSError:
                    continue
                for line in lines:
                    try:
                        entry = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(entry, dict):
                        continue
                    totals["calls"] += 1
                    if type(entry.get("total_tokens")) is not int:
                        totals["calls_without_total"] += 1
                    recorded_cost = entry.get("cost_usd")
                    if type(recorded_cost) not in (int, float):
                        totals["calls_without_cost"] += 1
                    else:
                        totals["cost_usd"] += float(recorded_cost)
                    for field in (
                        "input_tokens",
                        "output_tokens",
                        "total_tokens",
                        "reasoning_tokens",
                    ):
                        value = entry.get(field)
                        if type(value) is int and value >= 0:
                            totals[field] += value
        return totals

    def _request_directory(self, request_id: str) -> Path:
        if not self._REQUEST_ID_PATTERN.fullmatch(request_id):
            raise ValueError("Invalid diagnostic request identifier.")
        return self._root / request_id

    def _save_text_artifact(self, request_id: str, file_name: str, content: str) -> Path | None:
        with self._storage_lock:
            if not self._recording(request_id):
                return None
            path = self._request_directory(request_id) / file_name
            with self._lock:
                path.write_text(redact_secrets(content), encoding="utf-8")
            return path
