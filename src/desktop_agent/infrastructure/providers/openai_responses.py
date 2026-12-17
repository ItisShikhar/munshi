"""Responses request loop with typed desktop observations and transport selection."""

from contextlib import closing, nullcontext
from copy import deepcopy
from functools import partial
from time import perf_counter

from langchain_core.messages.ai import add_usage
from langchain_openai.chat_models.base import (
    _construct_lc_result_from_responses_api,
    _create_usage_metadata_responses,
)

from desktop_agent.application.usage_context import cancel_requested_context, provider_resources
from desktop_agent.infrastructure.providers.model_adapters import ProgramScope
from desktop_agent.infrastructure.providers.openai_program_tools import (
    PROGRAM_GUIDANCE,
    ProgramObservations,
)
from desktop_agent.infrastructure.providers.openai_transport import (
    HTTPResponses,
    OpenAIResponseError,
    WebSocketResponses,
)


def _transport_context(transport):
    if transport == "http":
        return nullcontext(HTTPResponses())
    scope = provider_resources.get()
    if scope is None:
        return closing(WebSocketResponses())
    cleanup, cache = scope
    if "openai_websocket" not in cache:
        cache["openai_websocket"] = cleanup.enter_context(closing(WebSocketResponses()))
    return nullcontext(cache["openai_websocket"])


def _restore_program_history(messages, items):
    """Replace normalized assistant items with their raw program history on follow-ups."""
    history_by_id = {}
    replaced_ids = set()
    for message in messages:
        history = getattr(message, "additional_kwargs", {}).get("openai_program_history")
        if history:
            for item_id in history["final_ids"]:
                history_by_id[item_id] = history["items"]
    expanded = []
    for item in items:
        item_id = item.get("id") or item.get("call_id")
        if item_id in replaced_ids:
            continue
        history = history_by_id.get(item_id)
        if history:
            expanded.extend(history)
            replaced_ids.update(part.get("id") or part.get("call_id") for part in history)
            replaced_ids.discard(None)
        else:
            expanded.append(item)
    return expanded


def invoke_responses(model, messages, *, settings, registry, scope, retry, record):
    # Let ChatOpenAI translate Munshi's existing multimodal messages and bound tool
    # schemas. Transport and raw program items are handled here before normalization.
    client_model = getattr(model, "bound", model)
    options = getattr(model, "kwargs", {})
    payload = client_model._get_request_payload(messages, **options)
    payload.pop("stream", None)
    items = _restore_program_history(messages, payload["input"])
    payload["tools"] = deepcopy(payload.get("tools", []))
    for tool in payload["tools"]:
        if tool["type"] == "function":
            # Responses otherwise can normalize omitted strict to true.
            tool.setdefault("strict", False)
    observations = None
    if registry is not None and getattr(settings, "openai_programmatic_tools", False):
        scope = scope or ProgramScope()
        observations = ProgramObservations(
            registry,
            visual=scope.visual,
            window_id=scope.window_id,
            snapshot_id=scope.snapshot_id,
            record=record,
            tool_choice_explanations_enabled=getattr(
                settings,
                "tool_choice_explanations_enabled",
                True,
            ),
        )
        observations.configure(payload["tools"])
        if observations.eligible:
            items.insert(0, {"role": "developer", "content": PROGRAM_GUIDANCE})
    if not payload["tools"]:
        payload.pop("tools")

    transport_name = getattr(settings, "openai_transport", "http")
    max_rounds = getattr(settings, "openai_programmatic_max_rounds", 8)
    max_observations = getattr(settings, "local_plan_execution_limit", 128)
    usage = None
    parent = None
    new_items = []
    program_history = []
    requested_direct = False
    transport_options = {}
    if transport_name == "http" and cancel_requested_context.get() is not None:
        transport_options["async_client"] = getattr(client_model, "root_async_client", None)
    with _transport_context(transport_name) as transport:
        for round_number in range(1, max_rounds + 1):
            started = perf_counter()
            request = {**payload, "input": list(items)}
            response, incremental = retry(
                partial(
                    transport.complete,
                    client_model.root_client,
                    request,
                    parent=parent,
                    new_items=new_items,
                    **transport_options,
                )
            )
            response_usage = (
                _create_usage_metadata_responses(response.usage.model_dump(), response.service_tier)
                if response.usage
                else None
            )
            usage = add_usage(usage, response_usage) if response_usage else usage
            record(
                "openai_responses_round_completed",
                transport=transport_name,
                round=round_number,
                continuation=incremental,
                service_tier=response.service_tier,
                response_status=response.status,
                duration_ms=round((perf_counter() - started) * 1000),
                input_tokens=(response_usage or {}).get("input_tokens"),
                output_tokens=(response_usage or {}).get("output_tokens"),
                cached_input_tokens=getattr(
                    getattr(response.usage, "input_tokens_details", None),
                    "cached_tokens",
                    None,
                ),
            )
            output = [
                item.model_dump(mode="json", by_alias=True, exclude_none=True)
                for item in response.output
            ]
            calls = [item for item in output if item["type"] == "function_call"]
            nested = [item for item in calls if (item.get("caller") or {}).get("type") == "program"]
            program_active = bool(nested) or any(
                item["type"] in {"program", "program_output"} for item in output
            )
            if response.status != "completed":
                break
            if not nested and (calls or not (program_active or program_history)):
                break
            if observations is None or not observations.eligible:
                raise OpenAIResponseError("openai_program_not_enabled")
            if calls != nested:
                raise OpenAIResponseError("openai_program_mixed_with_direct_calls")
            if round_number == max_rounds:
                raise OpenAIResponseError("openai_program_round_limit_reached")
            call_ids = observations.outputs.keys() | {call["call_id"] for call in nested}
            if len(call_ids) > max_observations:
                raise OpenAIResponseError("openai_program_tool_limit_reached")
            new_items = [observations.execute(call) for call in nested]
            if not nested and any(item["type"] == "message" for item in output):
                if requested_direct or any(
                    part["type"] == "refusal"
                    for item in output
                    if item["type"] == "message"
                    for part in item.get("content", ())
                ):
                    break
                # A resumed program can produce text. The desktop planner still needs
                # its usual typed result, so finish with the direct tools available.
                requested_direct = True
                payload["tool_choice"] = {
                    "type": "allowed_tools",
                    "mode": "required",
                    "tools": [
                        {"type": "function", "name": tool["name"]}
                        for tool in payload["tools"]
                        if tool["type"] == "function"
                    ],
                }
                new_items.append(
                    {
                        "role": "developer",
                        "content": "Return the final decision through a direct planner function now.",
                    }
                )
            parent = response.id
            program_history.extend(output + new_items)
            items.extend(output + new_items)

    # A failed/incomplete hosted round may contain unhandled function proposals.
    # Keep those proposals out of the normal desktop action path.
    if response.status != "completed":
        message = (
            _construct_lc_result_from_responses_api(
                response.model_copy(update={"output": []}),
                output_version="responses/v1",
            )
            .generations[0]
            .message
        )
        reason = getattr(response.incomplete_details, "reason", None)
        message.response_metadata["finish_reason"] = (
            "length" if reason == "max_output_tokens" else "error"
        )
    else:
        message = (
            _construct_lc_result_from_responses_api(
                response,
                output_version="responses/v1",
            )
            .generations[0]
            .message
        )
    message.usage_metadata = usage
    if program_history and calls and response.status == "completed":
        message.additional_kwargs["openai_program_history"] = {
            "final_ids": [
                item.get("id") or item.get("call_id")
                for item in output
                if item.get("id") or item.get("call_id")
            ],
            "items": program_history + output,
        }
    if observations is not None and observations.ocr is not None:
        message.response_metadata["openai_program_ocr"] = observations.ocr
    return message
