"""Route ordinary conversation without constructing desktop tool schemas."""

import logging
from uuid import uuid4

from desktop_agent.application.usage_context import check_request_cancelled, conversation_history_context
from desktop_agent.infrastructure.providers.openrouter_decisions import choice_result


class ConversationRouter:
    def __init__(self, decisions, settings_repository, planner):
        self._decisions = decisions
        self._settings_repository = settings_repository
        self._planner = planner

    def answer_if_conversational(self, text, api_key, model_id):
        settings = self._settings_repository.load()
        if not settings.decision_models_enabled or not self._decisions.is_available():
            return None
        check_request_cancelled()
        criteria = {
            "conversation": "A greeting, microphone test, or general conversation that can be answered without seeing or operating the user's computer.",
            "desktop": "The user requests any computer action, app or screen help, current-screen context, a specific file, an edit, or the intent is uncertain.",
        }
        questions = {
            "route": {
                "type": "choice",
                "instructions": "Choose conversation only when it is clearly independent of the user's desktop. Otherwise choose desktop.",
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

        check_request_cancelled()
        from langchain_openai import ChatOpenAI

        conversation_model_id = settings.conversation_model_for() or model_id
        model = self._planner._model(
            ChatOpenAI, conversation_model_id, api_key, reasoning_effort="low", conversation=True,
        )
        messages = [
            ("system", "You are Munshi, a helpful desktop assistant. Reply naturally and concisely in the user's language. The user is having a conversation. Do not claim to have inspected or operated their computer."),
            *[(role, content) for role, content in conversation_history_context.get() if role in {"user", "assistant"}],
            ("human", text),
        ]
        try:
            response = self._planner._invoke(model, messages, "conversation", conversation_model_id)
        except Exception:
            check_request_cancelled()
            if conversation_model_id == model_id:
                raise
            logging.getLogger(__name__).warning("Conversation model unavailable, using configured planner model")
            model = self._planner._model(ChatOpenAI, model_id, api_key, reasoning_effort="low", conversation=True)
            response = self._planner._invoke(model, messages, "conversation", model_id)
        check_request_cancelled()
        answer = getattr(response, "content", "")
        if not isinstance(answer, str) or not answer.strip():
            return None
        return answer.strip()
