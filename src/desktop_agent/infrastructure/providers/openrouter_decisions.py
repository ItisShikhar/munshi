"""Send typed questions to OpenRouter Decisions."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import monotonic, perf_counter
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from desktop_agent.application.errors import SecureStorageUnavailable
from desktop_agent.application.prompt_csv import CSV_EVIDENCE_POLICY, prompt_csv
from desktop_agent.application.usage_context import (
    check_request_cancelled,
    model_overrides_context,
    provider_resources,
    request_id_context,
)
from desktop_agent.domain.providers import DECISION_MODELS, Provider

_UNAVAILABLE_SECONDS = 300


def is_probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def choice_result(answer, criteria):
    """Return a validated choice and its probability."""
    choice = answer.get("choice") if isinstance(answer, dict) else None
    scores = answer.get("probabilities") if isinstance(answer, dict) else None
    if (
        not isinstance(choice, str)
        or choice not in criteria
        or not isinstance(scores, dict)
        or scores.keys() != criteria.keys()
        or not all(is_probability(value) for value in scores.values())
        or abs(sum(scores.values()) - 1) > 0.02
        or scores[choice] != max(scores.values())
    ):
        return None, 0.0
    return choice, scores[choice]


class OpenRouterDecisions:
    def __init__(self, secret_store, diagnostics, *, status_callback=None):
        self._secret_store = secret_store
        self._diagnostics = diagnostics
        self._status_callback = status_callback
        self._unavailable = {}
        self._lock = Lock()

    def _notify(self, event, model, replacement=""):
        if self._status_callback:
            try:
                self._status_callback(event, model, replacement)
            except Exception:
                logging.getLogger(__name__).exception("Could not report decision model status")

    def _key(self):
        resources = provider_resources.get()
        cache = resources[1] if resources else None
        if cache is not None and self in cache:
            return cache[self]
        try:
            key = self._secret_store.get(Provider.OPENROUTER)
        except SecureStorageUnavailable:
            key = None
        if cache is not None:
            cache[self] = key
        return key

    def is_available(self):
        return bool(self._key())

    def refresh_availability(self, selected_models=()):
        """Check provider listings without sending inference requests or screen data."""
        key = self._key()
        if not key:
            self._notify("check_failed", "", "")
            return
        models = DECISION_MODELS

        def check(model):
            url = "https://openrouter.ai/api/v1/models/" + quote(model, safe="/") + "/endpoints"
            request = Request(url, headers={"Authorization": f"Bearer {key}"})
            try:
                with urlopen(request, timeout=5) as stream:
                    data = json.load(stream).get("data")
                if not isinstance(data, dict) or not isinstance(data.get("endpoints"), list):
                    return model, None
                return model, bool(data["endpoints"])
            except HTTPError as exc:
                return model, "not_found" if exc.code == 404 else None
            except (OSError, ValueError, AttributeError):
                return model, None

        with ThreadPoolExecutor(max_workers=min(6, len(models))) as pool:
            results = dict(pool.map(check, models))
        # An isolated 404 can be a removed model. If every endpoint request failed,
        # do not mistake a broken API route or network issue for model removal.
        any_listing = any(value is True or value is False for value in results.values())
        results = {
            model: (False if any_listing else None) if value == "not_found" else value
            for model, value in results.items()
        }
        for model, available in results.items():
            if available is None:
                continue
            with self._lock:
                if available:
                    self._unavailable.pop(model, None)
                else:
                    self._unavailable[model] = monotonic() + _UNAVAILABLE_SECONDS
            self._notify("available" if available else "unavailable", model)
        for selected in dict.fromkeys(selected_models):
            if results.get(selected) is not False:
                continue
            index = models.index(selected) if selected in models else -1
            ordered = models[index + 1 :] + models[: index + 1]
            replacement = next((model for model in ordered if results.get(model) is True), None)
            if replacement:
                self._notify("fallback", selected, replacement)
            elif all(value is False for value in results.values()):
                self._notify("exhausted", selected)
        if any(value is None for value in results.values()):
            self._notify("check_failed", "", "")

    def __call__(self, *, state, questions, model_id, job_id, prefetch, stage="ocr_decision"):
        key = self._key()
        if not key:
            raise ValueError("openrouter_decision_key_missing")
        explicit_model = (model_overrides_context.get() or {}).get("decision")
        if explicit_model:
            models = [explicit_model]
        else:
            models = list(DECISION_MODELS)
            if model_id in models:
                index = models.index(model_id)
                models = models[index:] + models[:index]
            else:
                models.insert(0, model_id)
        for index, candidate in enumerate(models):
            check_request_cancelled()
            with self._lock:
                until = self._unavailable.get(candidate, 0)
                if until and until <= monotonic():
                    self._unavailable.pop(candidate, None)
                    until = 0
            if until:
                continue
            answers, unavailable = self._request(
                key,
                state,
                questions,
                candidate,
                f"{job_id}-{index}",
                prefetch,
                stage,
            )
            check_request_cancelled()
            if unavailable:
                with self._lock:
                    self._unavailable[candidate] = monotonic() + _UNAVAILABLE_SECONDS
                self._notify("unavailable", candidate)
                continue
            if answers is not None:
                self._notify("available", candidate)
                if not explicit_model and candidate != model_id:
                    self._notify("fallback", model_id, candidate)
                return answers
            return {}
        if not explicit_model:
            self._notify("exhausted", model_id)
        return {}

    def _request(self, key, state, questions, model_id, job_id, prefetch, stage):
        if isinstance(state, list) and any(
            isinstance(part, dict) and part.get("type") in {"image_url", "input_image", "file"}
            for part in state
        ):
            csv_state = []
            for part in state:
                if isinstance(part, dict) and part.get("type") in {
                    "image_url",
                    "input_image",
                    "file",
                }:
                    csv_state.append(part)
                    continue
                if isinstance(part, str):
                    try:
                        part = json.loads(part)
                    except ValueError:
                        pass
                csv_state.append(CSV_EVIDENCE_POLICY + "\n" + prompt_csv(part))
        else:
            csv_state = CSV_EVIDENCE_POLICY + "\n" + prompt_csv(state)
        body = {"model": model_id, "state": csv_state, "questions": questions}
        request = Request(
            "https://openrouter.ai/api/alpha/decisions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        started = perf_counter()
        response = {}
        error = None
        request_id = request_id_context.get()
        if request_id:
            try:
                self._diagnostics.record_event(
                    request_id,
                    "decision_call_started",
                    stage=stage,
                    job_id=job_id,
                    prefetch=prefetch,
                    model=model_id,
                    question_count=len(questions),
                )
            except Exception:
                logging.getLogger(__name__).warning("Could not record decision request start")
        try:
            with urlopen(request, timeout=5) as stream:
                response = json.load(stream)
            if not isinstance(response, dict) or not isinstance(response.get("answers"), dict):
                raise ValueError("decision_response_invalid")
            return response["answers"], False
        except HTTPError as exc:
            try:
                payload = json.loads(exc.read(16384).decode("utf-8", "replace"))
                message = str(payload.get("error", {}).get("message", ""))
            except (ValueError, AttributeError, OSError):
                message = ""
            unavailable = (
                exc.code == 404
                and "no endpoints found" in message.casefold()
                and model_id.casefold() in message.casefold()
            )
            error = {
                "code": exc.code,
                "reason": (
                    "decision_model_no_endpoints" if unavailable else "decision_provider_http_error"
                ),
            }
            return None, unavailable
        except (OSError, ValueError) as exc:
            error = {"reason": type(exc).__name__}
            return None, False
        finally:
            self._record(
                body,
                response,
                error,
                job_id,
                prefetch,
                stage,
                round((perf_counter() - started) * 1000),
            )

    def _record(self, body, response, error, job_id, prefetch, stage, duration_ms):
        request_id = request_id_context.get()
        if not request_id:
            return
        payload = response if isinstance(response, dict) else {}
        usage = payload.get("usage")
        try:
            if isinstance(usage, dict):
                self._diagnostics.record_usage(
                    request_id,
                    stage,
                    payload.get("model") or body["model"],
                    usage,
                )
            self._diagnostics.record_event(
                request_id,
                f"{stage}_request_finished",
                job_id=job_id,
                prefetch=prefetch,
                model=payload.get("model") or body["model"],
                provider=payload.get("provider"),
                question_count=len(body["questions"]),
                duration_ms=duration_ms,
                error=error,
                cost_usd=usage.get("cost") if isinstance(usage, dict) else None,
            )
            self._diagnostics.save_decision_exchange(
                request_id,
                f"{stage}_{job_id}",
                body,
                response,
                error=error,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "Could not record OCR decision usage",
                exc_info=True,
            )
