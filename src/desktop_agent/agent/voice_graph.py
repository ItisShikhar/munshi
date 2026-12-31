"""LangGraph workflow for audio or text input, request routing, and desktop assistance."""

import time
from typing import Any

from desktop_agent.agent.voice_state import VoiceRequestState
from desktop_agent.application.conversation_router import ConversationRoute
from desktop_agent.application.local_intent import local_intent_context, predict_local_intent
from desktop_agent.application.ports import (
    DesktopActionHandler,
    SpeechTranscriber,
    VoiceRequestDiagnostics,
)
from desktop_agent.application.request_steering import (
    SteeringPending,
    check_for_steering,
    steering_context,
)
from desktop_agent.application.usage_context import conversation_history_context, request_id_context
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.screen_answer import DrawScreenAnswer
from desktop_agent.domain.streaming_voice import is_pointer_question
from desktop_agent.domain.transcript_quality import unusable_transcript_reason
from desktop_agent.domain.voice_request import LocalDesktopCommand, PointerWindowContext
from desktop_agent.i18n import translate
from desktop_agent.infrastructure.audio_preprocessing import boost_quiet_wav


def build_voice_request_graph(
    *,
    diagnostics: VoiceRequestDiagnostics,
    request_id: str,
    transcriber: SpeechTranscriber | None,
    api_key: str,
    model_id: str,
    transcription_model: str,
    transcription_api_key: str | None = None,
    desktop_action_handler: DesktopActionHandler,
    expected_foreground_identity: tuple[int, int] | None,
    pointer_animation_enabled: bool,
    use_native_cursor: bool,
    pointer_window: PointerWindowContext | None = None,
    selected_region: tuple[int, int, int, int] | None = None,
    selected_evidence=None,
    screenshot_foreground_retry_count: int = 9,
    cancel_requested=None,
    conversation_router=None,
    conversation_history=(),
    steering_inbox=None,
    local_command: LocalDesktopCommand | None = None,
) -> Any:
    """Build an in-memory graph for action-only voice and text requests.

    The API key is closed over by node functions. It is not part of graph state.
    Audio requests pass through transcription. Complete local commands can bypass model routing.
    The graph has no checkpointer.
    """
    from langgraph.graph import END, START, StateGraph

    def check_cancelled():
        if cancel_requested is not None and cancel_requested():
            from desktop_agent.application.errors import UserInterruptedPointerMove

            raise UserInterruptedPointerMove("The user cancelled the request.")

    def transcribe_audio(state: VoiceRequestState) -> dict[str, object]:
        check_cancelled()
        started_at = time.perf_counter()
        diagnostics.record_event(request_id, "transcription_started")
        if transcriber is None:
            raise RuntimeError("Audio requests require a configured transcriber.")
        transcript = transcriber.transcribe(
            boost_quiet_wav(state["audio_wav"]),
            transcription_api_key or api_key,
            transcription_model,
        )
        check_cancelled()
        diagnostics.save_transcript(request_id, transcript)
        diagnostics.record_event(
            request_id,
            "transcription_completed",
            character_count=len(transcript),
            duration_ms=round((time.perf_counter() - started_at) * 1000),
        )
        reason = unusable_transcript_reason(transcript)
        if reason:
            diagnostics.record_event(request_id, "transcript_needs_retry", reason=reason)
            return {
                "transcript": transcript,
                "request_plan": RequestPlan(
                    intent=RequestIntent.CLARIFY,
                    message=translate("voice.transcription_unclear_retry"),
                ),
            }
        return {"transcript": transcript}

    def handle_desktop_action(state: VoiceRequestState) -> dict[str, object]:
        """Run the client-side planner, configured grounding, policy, and pointer action."""
        check_cancelled()
        plan = state.get("request_plan")
        if plan is None:
            return {"answer": "Munshi could not choose an action plan. No desktop action was used."}
        transcript = state["transcript"]
        target_identity = (
            pointer_window.identity
            if selected_region is not None and pointer_window is not None
            else expected_foreground_identity
        )
        while True:
            try:
                check_for_steering()
                result = desktop_action_handler.handle_desktop_request(
                    transcript=plan.effective_request or transcript,
                    plan=plan,
                    api_key=api_key,
                    model_id=model_id,
                    request_id=request_id,
                    expected_foreground_identity=target_identity,
                    pointer_animation_enabled=pointer_animation_enabled,
                    use_native_cursor=use_native_cursor,
                    screenshot_foreground_retry_count=screenshot_foreground_retry_count,
                )
                check_cancelled()
                break
            except SteeringPending as exc:
                check_cancelled()
                updates = steering_inbox.take_all() if steering_inbox else ()
                if not updates:
                    continue
                transcript += "\n" + "\n".join(f"User update: {text}" for text in updates)
                if exc.history:
                    prior = conversation_history_context.get()
                    summary = "\n".join(str(entry)[:500] for entry in exc.history[-8:])
                    conversation_history_context.set(
                        (*prior, ("assistant", f"Already attempted: {summary}"))
                    )
                diagnostics.record_event(
                    request_id, "user_steering_applied", update_count=len(updates)
                )
                replanned = plan_request({**state, "transcript": transcript})
                transcript = replanned.get("transcript", transcript)
                plan = replanned.get("request_plan")
                if plan is None:
                    return {
                        "answer": _planning_failure_message(replanned),
                        "transcript": transcript,
                    }
                if plan.intent is RequestIntent.CLARIFY:
                    return {**clarify_request({"request_plan": plan}), "transcript": transcript}
                if plan.application_reference is not None:
                    resolved = resolve_application({"request_plan": plan, "transcript": transcript})
                    plan = resolved.get("request_plan")
                    if plan is None:
                        return {
                            "answer": translate("error.application_selection_failed"),
                            "transcript": transcript,
                        }
                    if plan.intent is RequestIntent.CLARIFY:
                        return {**clarify_request({"request_plan": plan}), "transcript": transcript}
        answer, visual_cursor_route = result
        try:
            diagnostics.save_answer(request_id, answer)
            diagnostics.record_event(
                request_id,
                "desktop_action_response_ready",
                answer_character_count=len(answer),
            )
        except OSError:
            pass
        return {
            "answer": answer,
            "visual_cursor_route": visual_cursor_route,
            "transcript": transcript,
        }

    def plan_request(state: VoiceRequestState) -> dict[str, object]:
        """Ask the LLM for one typed route; the graph owns the following branch."""
        check_cancelled()
        started_at = time.perf_counter()
        diagnostics.record_event(request_id, "request_planning_started")
        transcript = state["transcript"]
        command = local_command
        predicted = None
        if command is None and selected_region is None and selected_evidence is None:
            intent_started = time.perf_counter()
            predicted = predict_local_intent(transcript)
            check_cancelled()
            semantic = getattr(type(desktop_action_handler), "resolve_predicted_launch", None)
            if callable(semantic):
                command = semantic(desktop_action_handler, transcript, predicted)
            if predicted is not None:
                diagnostics.record_event(
                    request_id, "local_intent_classified", intent=predicted.intent,
                    score=round(predicted.score, 4), accepted=predicted.accepted,
                    used_for_routing=command is not None or predicted.can_route,
                    duration_ms=round((time.perf_counter() - intent_started) * 1000),
                )
            if command is None:
                resolve = getattr(type(desktop_action_handler), "resolve_explicit_local_command", None)
                if callable(resolve):
                    command = resolve(desktop_action_handler, transcript)
        if command is not None:
            check_for_steering()
            if command.action == "choose_app":
                return {
                    "transcript": transcript,
                    "request_plan": RequestPlan(
                        intent=RequestIntent.CLARIFY,
                        message=translate("Which app should I open?"),
                        clarification_options=tuple(f"Open {name}" for name in command.choices),
                    ),
                }
            reply = desktop_action_handler.execute_explicit_local_command(command, pointer_window)
            check_cancelled()
            diagnostics.record_event(
                request_id, "local_command_completed", command=command.action,
                duration_ms=round((time.perf_counter() - started_at) * 1000),
            )
            diagnostics.save_answer(request_id, reply)
            return {"answer": reply, "transcript": transcript}
        if selected_region is None and selected_evidence is None:
            accessible_click = getattr(type(desktop_action_handler), "try_accessible_click", None)
            if callable(accessible_click):
                reply = accessible_click(
                    desktop_action_handler, transcript, expected_foreground_identity, request_id,
                )
                check_cancelled()
                if reply is not None:
                    diagnostics.save_answer(request_id, reply)
                    return {"answer": reply, "transcript": transcript}
        if predicted is not None and predicted.can_route:
            local_intent_context.set(predicted)
        if (
            conversation_router is not None and selected_region is None and selected_evidence is None
            and not (pointer_window is not None and is_pointer_question(transcript))
        ):
            answer = conversation_router.answer_if_conversational(transcript, api_key, model_id)
            check_cancelled()
            if answer is ConversationRoute.DESKTOP_HANDOFF:
                diagnostics.record_event(request_id, "conversation_desktop_handoff")
            elif answer is not None:
                diagnostics.record_event(request_id, "conversation_route_selected")
                drawing = answer if isinstance(answer, DrawScreenAnswer) else None
                reply = drawing.text if drawing else answer
                diagnostics.save_answer(request_id, reply)
                return {
                    "answer": reply, "transcript": transcript,
                    "screen_answer_style": drawing.style if drawing else None,
                }
        try:
            while True:
                updates = steering_inbox.take_all() if steering_inbox else ()
                if updates:
                    local_intent_context.set(None)
                    transcript += "\n" + "\n".join(f"User update: {text}" for text in updates)
                    diagnostics.record_event(
                        request_id, "user_steering_applied", update_count=len(updates)
                    )
                plan = desktop_action_handler.plan_request(
                    transcript,
                    api_key,
                    model_id,
                    **({"pointer_window": pointer_window} if pointer_window is not None else {}),
                    **({"selected_region": selected_region} if selected_region is not None else {}),
                    **({"selected_evidence": selected_evidence} if selected_evidence is not None else {}),
                )
                check_cancelled()
                if steering_inbox is None or not steering_inbox.pending():
                    break
        except Exception as exc:
            raw_details = getattr(exc, "details", {})
            if not isinstance(raw_details, dict):
                raw_details = {}
            details: dict[str, int | str | None] = {}
            for field in (
                "model_id",
                "finish_reason",
                "output_tokens",
                "reasoning_tokens",
                "tool_call_count",
                "invalid_tool_call_count",
                "status_code",
            ):
                value = raw_details.get(field)
                if field in {"model_id", "finish_reason"} and isinstance(value, str):
                    details[field] = value[: 160 if field == "model_id" else 40]
                elif type(value) is int:
                    details[field] = value
            failure_code = getattr(exc, "failure_code", "unexpected_error")
            diagnostics.record_event(
                request_id,
                "request_planning_failed",
                exception_type=getattr(exc, "exception_type", None) or type(exc).__name__,
                failure_code=failure_code,
                duration_ms=round((time.perf_counter() - started_at) * 1000),
                **details,
            )
            return {
                "request_plan": None,
                "failure_stage": "request_planning",
                "failure_code": failure_code,
                "failure_model_id": str(details.get("model_id") or ""),
                "failure_exception_type": str(
                    getattr(exc, "exception_type", None) or type(exc).__name__
                ),
                "failure_details": details,
            }
        check_cancelled()
        if plan is None:
            diagnostics.record_event(request_id, "request_plan_unavailable")
            return {
                "request_plan": None,
                "failure_stage": "request_planning",
                "failure_code": "no_plan_returned",
            }
        diagnostics.record_event(
            request_id,
            "request_route_selected",
            intent=plan.intent.value,
            duration_ms=round((time.perf_counter() - started_at) * 1000),
        )
        if plan.effective_request and plan.effective_request != state["transcript"]:
            diagnostics.record_event(
                request_id,
                "request_spelling_corrected",
                original_request=state["transcript"],
                corrected_request=plan.effective_request,
            )
        return {"request_plan": plan, "transcript": transcript}

    def request_route(state: VoiceRequestState) -> str:
        """Select the next graph node from the validated route enum."""
        if state.get("answer"):
            return "conversation"
        plan = state.get("request_plan")
        if plan is None:
            return "planning_failed"
        if plan.intent is RequestIntent.CLARIFY:
            return "clarify"
        if plan.intent in {RequestIntent.GUIDE, RequestIntent.CLICK}:
            return "desktop_action"
        return "planning_failed"

    def planning_route(state: VoiceRequestState) -> str:
        """Resolve a named app only after the planner says one is needed."""
        if state.get("answer"):
            return "conversation"
        plan = state.get("request_plan")
        if plan is None:
            return "planning_failed"
        if plan.intent is RequestIntent.CLARIFY:
            return "clarify"
        if plan.application_reference is not None:
            return "resolve_application"
        if plan.intent in {RequestIntent.GUIDE, RequestIntent.CLICK}:
            return "desktop_action"
        return "planning_failed"

    def resolve_application(state: VoiceRequestState) -> dict[str, object]:
        """Resolve planner-named applications against the local catalog."""
        check_cancelled()
        plan = state.get("request_plan")
        if plan is None:
            return {"request_plan": None}
        started_at = time.perf_counter()
        diagnostics.record_event(
            request_id,
            "application_selection_started",
            requested_application=plan.application_reference,
        )
        try:
            resolved_plan = desktop_action_handler.resolve_application(
                plan.effective_request or state["transcript"],
                plan,
                api_key,
                model_id,
            )
        except Exception as exc:
            diagnostics.record_event(
                request_id,
                "application_selection_failed",
                requested_application=plan.application_reference,
                exception_type=getattr(exc, "exception_type", None) or type(exc).__name__,
                failure_code=getattr(exc, "failure_code", "unexpected_error"),
                duration_ms=round((time.perf_counter() - started_at) * 1000),
                **getattr(exc, "details", {}),
            )
            return {"request_plan": None, "failure_stage": "application_selection"}
        check_cancelled()
        diagnostics.record_event(
            request_id,
            "application_selection_routed",
            requested_application=plan.application_reference,
            selected_application=resolved_plan.application_reference,
            intent=resolved_plan.intent.value,
            duration_ms=round((time.perf_counter() - started_at) * 1000),
        )
        return {"request_plan": resolved_plan}

    def clarify_request(state: VoiceRequestState) -> dict[str, str]:
        """Ask a brief same-language question when the requested action is ambiguous."""
        plan = state.get("request_plan")
        message = (
            plan.message
            if plan is not None and plan.message
            else "I need you to clarify what you want me to do."
        )
        diagnostics.record_event(request_id, "request_clarification_requested")
        diagnostics.save_answer(request_id, message)
        return {"answer": message}

    def planning_failed(state: VoiceRequestState) -> dict[str, str]:
        """Stop safely without an action when planning fails or no action fits."""
        if state.get("failure_stage") == "application_selection":
            message = translate("error.application_selection_failed")
        else:
            message = _planning_failure_message(state)
        diagnostics.save_answer(request_id, message)
        return {"answer": message}

    def _planning_failure_message(state: VoiceRequestState) -> str:
        """Explain safe, structured planner failures without exposing provider payloads."""
        failure_code = state.get("failure_code", "request_planning_failed")
        details = state.get("failure_details", {})
        model_id = state.get("failure_model_id", "") or "unknown model"
        exception_type = state.get("failure_exception_type", "provider error")
        if failure_code == "output_token_limit_reached":
            return translate(
                "error.planner_output_limit",
                model_id=model_id,
                output_tokens=details.get("output_tokens") or "unknown",
                finish_reason=details.get("finish_reason") or "unknown",
                tool_call_count=details.get("tool_call_count", 0),
            )
        if failure_code == "provider_request_failed":
            status_code = details.get("status_code")
            if type(status_code) is int:
                return translate(
                    "error.planner_provider_http_error",
                    model_id=model_id,
                    status_code=status_code,
                    exception_type=exception_type,
                )
            return translate(
                "error.planner_provider_error",
                model_id=model_id,
                exception_type=exception_type,
            )
        if failure_code == "strict_schema_endpoint_unavailable":
            return translate("error.planner_strict_schema_unavailable", model_id=model_id)
        if failure_code == "strict_tool_schema_invalid":
            return translate("error.planner_strict_schema_invalid", model_id=model_id)
        if failure_code == "provider_response_incomplete":
            return translate(
                "error.planner_incomplete_response",
                model_id=model_id,
                finish_reason=details.get("finish_reason") or "unknown",
            )
        if failure_code == "tool_call_parse_failed":
            return translate("error.planner_tool_parse_failed", model_id=model_id)
        if failure_code == "tool_call_count_invalid":
            return translate(
                "error.planner_tool_call_missing",
                model_id=model_id,
                finish_reason=details.get("finish_reason") or "unknown",
                tool_call_count=details.get("tool_call_count", 0),
            )
        return translate(
            "error.planner_unusable_response",
            model_id=model_id,
            failure_code=failure_code,
        )

    def with_request_context(node):
        def run(state):
            token = request_id_context.set(request_id)
            history_token = conversation_history_context.set(conversation_history)
            steering_token = steering_context.set(steering_inbox)
            intent_token = local_intent_context.set(None)
            try:
                return node(state)
            finally:
                local_intent_context.reset(intent_token)
                steering_context.reset(steering_token)
                conversation_history_context.reset(history_token)
                request_id_context.reset(token)

        return run

    builder = StateGraph(VoiceRequestState)
    builder.add_node("transcribe_audio", with_request_context(transcribe_audio))
    builder.add_node("plan_request", with_request_context(plan_request))
    builder.add_node("resolve_application", with_request_context(resolve_application))
    builder.add_node("handle_desktop_action", with_request_context(handle_desktop_action))
    builder.add_node("clarify_request", clarify_request)
    builder.add_node("planning_failed", planning_failed)
    builder.add_conditional_edges(
        START,
        lambda state: "text" if state.get("transcript") else "audio",
        {"text": "plan_request", "audio": "transcribe_audio"},
    )
    builder.add_conditional_edges(
        "transcribe_audio",
        lambda state: "clarify" if state.get("request_plan") is not None else "plan",
        {"clarify": "clarify_request", "plan": "plan_request"},
    )
    builder.add_conditional_edges(
        "plan_request",
        planning_route,
        {
            "resolve_application": "resolve_application",
            "desktop_action": "handle_desktop_action",
            "clarify": "clarify_request",
            "planning_failed": "planning_failed",
            "conversation": END,
        },
    )
    builder.add_conditional_edges(
        "resolve_application",
        request_route,
        {
            "desktop_action": "handle_desktop_action",
            "clarify": "clarify_request",
            "planning_failed": "planning_failed",
        },
    )
    builder.add_edge("handle_desktop_action", END)
    builder.add_edge("clarify_request", END)
    builder.add_edge("planning_failed", END)
    return builder.compile(checkpointer=None, name="desktop_agent_voice_request")
