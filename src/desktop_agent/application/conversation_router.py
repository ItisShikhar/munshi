"""Route ordinary conversation without constructing desktop tool schemas."""

import logging
from collections.abc import Mapping
from enum import Enum
from uuid import uuid4

from desktop_agent.application.local_intent import local_intent_context
from desktop_agent.application.usage_context import check_request_cancelled, conversation_history_context
from desktop_agent.domain.screen_answer import DRAW_SCREEN_ANSWER_TOOL, read_draw_screen_answer
from desktop_agent.infrastructure.providers.openrouter_decisions import choice_result


class ConversationRoute(Enum):
    DESKTOP_HANDOFF = "desktop_handoff"


_DESKTOP_HANDOFF_TOOL = {
    "type": "function",
    "function": {
        "name": ConversationRoute.DESKTOP_HANDOFF.value,
        "description": (
            "Send the original request to Munshi's desktop planner when the user wants "
            "an operation on their computer or needs an answer based on its current state. "
            "For example, hand off a request to draw something when a drawing app is open. "
            "The planner selects the target and asks for approvals as needed."
        ),
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}


class ConversationRouter:
    def __init__(self, decisions, settings_repository, planner, running_windows=None):
        self._decisions = decisions
        self._settings_repository = settings_repository
        self._planner = planner
        self._running_windows = running_windows

    def answer_if_conversational(self, text, api_key, model_id):
        settings = self._settings_repository.load()
        local = local_intent_context.get()
        if local is not None and local.accepted:
            if local.intent == "conversation":
                return self._answer(text, api_key, model_id, settings)
            if local.intent in {"open_app", "desktop_plan", "read_screen", "identify_icon"}:
                return None
        if not settings.decision_models_enabled or not self._decisions.is_available():
            return None
        check_request_cancelled()
        criteria = {
            "conversation": "A greeting, microphone test, or answer that does not require inspecting or operating the desktop. This includes requests for a styled on-screen answer card.",
            "desktop": "The user requests any computer action, app or screen help, current-screen context, a specific file, an edit, or the intent is uncertain.",
        }
        questions = {
            "route": {
                "type": "choice",
                "instructions": "Choose conversation when answering does not require inspecting or operating the desktop. A request to show the answer on screen is presentation only and still counts as conversation unless the user names a destination app or asks to interact with it. Otherwise choose desktop.",
                "criteria": criteria,
            }
        }
        try:
            answers = self._decisions(
                state={"user_request": text, "conversation_history": list(conversation_history_context.get())},
                questions=questions,
                model_id=settings.decision_model,
                job_id=uuid4().hex[:12],
                prefetch=False,
                stage="request_route",
            )
            check_request_cancelled()
            choice, probability = choice_result(answers.get("route"), criteria)
            if choice != "conversation" or probability < settings.conversation_min_probability:
                return None
        except Exception:
            check_request_cancelled()
            logging.getLogger(__name__).warning("Conversation routing unavailable")
            return None

        return self._answer(text, api_key, model_id, settings)

    def _answer(self, text, api_key, model_id, settings):
        check_request_cancelled()
        from langchain_openai import ChatOpenAI

        conversation_model_id = settings.conversation_model_for() or model_id
        model = self._planner._model(
            ChatOpenAI, conversation_model_id, api_key, reasoning_effort="low", conversation=True,
        )
        tools = [DRAW_SCREEN_ANSWER_TOOL, _DESKTOP_HANDOFF_TOOL]
        messages = [
            (
                "system",
                "You are Munshi, a desktop assistant. Reply naturally and concisely in the "
                "user's language. An initial routing guess is not a decision about what the "
                "user wants. Choose a tool when the user asks for its effect. Ordinary "
                "conversation belongs in chat. For 'draw a dog' or another drawing request, "
                "use the desktop handoff when a relevant drawing app is open. Only respond "
                "with ASCII art when the user requests ASCII or text art. If no destination "
                "is clear and the medium matters, ask one short clarification. An on-screen "
                "answer card is separate from changing another app. Do not claim you have "
                "inspected or operated the desktop.",
            ),
            *self._app_context(),
            *[(role, content) for role, content in conversation_history_context.get() if role in {"user", "assistant"}],
            ("human", text),
        ]
        try:
            response = self._planner._invoke(
                model.bind_tools(tools),
                messages, "conversation", conversation_model_id,
            )
        except Exception:
            check_request_cancelled()
            if conversation_model_id == model_id:
                raise
            logging.getLogger(__name__).warning("Conversation model unavailable, using configured planner model")
            model = self._planner._model(ChatOpenAI, model_id, api_key, reasoning_effort="low", conversation=True)
            response = self._planner._invoke(
                model.bind_tools(tools),
                messages, "conversation", model_id,
            )
        check_request_cancelled()
        calls = getattr(response, "tool_calls", None)
        if isinstance(calls, (list, tuple)) and any(
            isinstance(call, dict) and call.get("name") == ConversationRoute.DESKTOP_HANDOFF.value
            and call.get("args") == {}
            for call in calls
        ):
            return ConversationRoute.DESKTOP_HANDOFF
        drawing = read_draw_screen_answer(response)
        if drawing is not None:
            return drawing
        answer = getattr(response, "content", "")
        if not isinstance(answer, str) or not answer.strip():
            return None
        return answer.strip()

    def _app_context(self) -> list[tuple[str, str]]:
        if self._running_windows is None:
            return []
        try:
            windows = self._running_windows()
        except (OSError, RuntimeError, ValueError):
            return []
        names = []
        for window in windows or ():
            if not isinstance(window, Mapping) or window.get("state") not in {
                "foreground", "background", "minimized",
            }:
                continue
            name = window.get("process_name")
            if isinstance(name, str):
                cleaned = "".join(c for c in name if c.isalnum() or c in "_-")[:48]
                if cleaned and cleaned not in names:
                    names.append(cleaned)
            if len(names) >= 20:
                break
        return [("system", "Open application process names (context only): " + ", ".join(names))] if names else []
