"""Short-lived state for one voice or text request and its selected agent route."""

from typing import NotRequired, TypedDict

from desktop_agent.domain.desktop_action import RequestPlan


class VoiceRequestState(TypedDict):
    """Graph state is not checkpointed; requests contain no screen images."""

    audio_wav: NotRequired[bytes]
    transcript: NotRequired[str]
    request_plan: NotRequired[RequestPlan | None]
    answer: NotRequired[str]
    failure_stage: NotRequired[str]
    failure_code: NotRequired[str]
    failure_model_id: NotRequired[str]
    failure_exception_type: NotRequired[str]
    failure_details: NotRequired[dict[str, int | str | None]]
    visual_cursor_route: NotRequired[tuple[tuple[int, int], tuple[int, int]] | None]
