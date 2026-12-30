"""Typed registry for client-side agent tools."""

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
from io import BytesIO
from typing import TYPE_CHECKING, Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from desktop_agent.domain.desktop_action import LaunchReadinessQuestion
from desktop_agent.domain.platform_capabilities import PlatformCapabilityReport
from desktop_agent.domain.screen_capture import CapturedScreen, OcrLine
from desktop_agent.domain.text_limits import MAX_DESKTOP_TEXT_CHARACTERS

if TYPE_CHECKING:
    from desktop_agent.application.ocr_decisions import OcrDecisionResolver

_UNSCOPED_CAPTURE_TOOLS = frozenset({
    "find_accessible_control",
    "capture_displays", "capture_display_snapshots", "inspect_display", "inspect_region",
})
_WINDOW_CAPTURE_TOOLS = frozenset({
    "capture_window", "capture_window_snapshot", "inspect_window", "recognize_window_text",
})

KEY_NAME_PATTERN = (
    r"^(?:CTRL|ALT|SHIFT|WIN|ENTER|ESC|ESCAPE|TAB|BACKSPACE|DELETE|INSERT|HOME|END|"
    r"PAGEUP|PAGEDOWN|SPACE|UP|DOWN|LEFT|RIGHT|[A-Z]|[0-9]|F(?:[1-9]|1[0-2]))$"
)

InputT = TypeVar("InputT", bound=BaseModel)
OutputT = TypeVar("OutputT", bound=BaseModel)


class ToolModel(BaseModel):
    """Reject unexpected tool arguments and results."""

    model_config = ConfigDict(extra="forbid", strict=True)


def recognized_tool_arguments(
    arguments: dict[str, object],
    schema: dict,
    *,
    preserve_result_references: bool = False,
) -> dict[str, object]:
    """Drop unknown keys in typed argument objects and preserve free-form maps."""
    definitions = schema.get("$defs", {})

    def strip(value, node):
        if preserve_result_references and isinstance(value, dict) and "$result" in value:
            return value
        reference = node.get("$ref", "")
        if reference.startswith("#/$defs/"):
            node = definitions.get(reference.removeprefix("#/$defs/"), node)
        alternatives = node.get("anyOf", node.get("oneOf", ()))
        if alternatives and isinstance(value, (dict, list)):
            container = "object" if isinstance(value, dict) else "array"
            matches = [
                option
                for option in alternatives
                if option.get("type") == container or "$ref" in option
            ]
            if len(matches) == 1:
                return strip(value, matches[0])
        properties = node.get("properties")
        if isinstance(value, dict) and isinstance(properties, dict):
            additional = node.get("additionalProperties", False)
            return {
                key: strip(item, properties[key]) if key in properties else item
                for key, item in value.items()
                if key in properties or additional
            }
        if isinstance(value, list):
            prefix = node.get("prefixItems", ())
            items = node.get("items", {})
            return (
                [
                    strip(item, prefix[index] if index < len(prefix) else items)
                    for index, item in enumerate(value)
                ]
                if isinstance(items, dict)
                else value
            )
        return value

    return strip(arguments, schema)


@lru_cache(maxsize=128)
def _tool_input_schema(model: type[BaseModel]) -> dict:
    return model.model_json_schema()


class ToolCapabilityUnavailable(RuntimeError):
    """A registered tool cannot run because its platform capability is unavailable."""

    failure_code = "platform_capability_unavailable"

    def __init__(self, capability: str, reason_code: str | None = None) -> None:
        super().__init__(self.failure_code)
        self.capability = capability
        self.reason_code = reason_code or "capability_unavailable"


class MediaPlaybackInput(ToolModel):
    application: Annotated[str, Field(min_length=1, max_length=200)]
    query: Annotated[str, Field(min_length=1, max_length=200)]
    timeout_seconds: Annotated[float, Field(ge=0, le=600)] = 30.0
    window_id: str | None = None


class MediaPlaybackResult(ToolModel):
    status: str
    reason: str
    sessions: list[dict[str, object]]
    attempts: int
    poll_timeout_seconds: float
    audio: dict[str, object]


class MediaControlInput(ToolModel):
    app_id: Annotated[str, Field(min_length=1, max_length=512)]
    action: Literal["play", "pause", "next", "previous", "seek"]
    position_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None


class MediaControlResult(ToolModel):
    status: str
    reason: str
    accepted: bool | None
    observed: dict[str, object] | None


class ListMediaSessionsInput(ToolModel):
    pass


class ListMediaSessionsResult(ToolModel):
    status: str
    reason: str
    sessions: list[dict[str, object]]


def register_media_playback(registry, verifier, settings_provider=None, audio_observer=None):
    def observe(args, _context=None):
        from desktop_agent.application.media_polling import observe_media_with_audio
        from desktop_agent.application.window_tool_session import window_tool_session

        settings = settings_provider() if settings_provider else None
        options = (
            {
                "min_seconds": settings.media_poll_min_seconds,
                "max_seconds": settings.media_poll_max_seconds,
                "interval_seconds": settings.media_poll_interval_seconds,
            }
            if settings
            else {}
        )
        process_id = None
        if args.window_id is not None:
            session = window_tool_session.get()
            if session is None:
                raise ValueError("window_session_unavailable")
            process_id = session.resolve(args.window_id)[1]
        return MediaPlaybackResult(
            **observe_media_with_audio(
                verifier,
                args.application,
                args.query,
                args.timeout_seconds,
                audio_observer=audio_observer,
                process_id=process_id,
                **options,
            )
        )

    registry.register(
        ToolDefinition(
            "observe_media_playback",
            "Poll app media sessions for a requested track within the configured time limits. "
            "Optionally provide window_id for parallel process audio evidence, which cannot identify a track. "
            "Ambiguous or unavailable is not failure.",
            MediaPlaybackInput,
            MediaPlaybackResult,
            observe,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("media_session_verification",),
        )
    )

    def list_sessions(_args, _context=None):
        return ListMediaSessionsResult(**verifier.list_sessions())

    registry.register(
        ToolDefinition(
            "list_media_sessions",
            "List media session app IDs, metadata and playback state.",
            ListMediaSessionsInput,
            ListMediaSessionsResult,
            list_sessions,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("media_session_verification",),
        )
    )

    def control(args, _context=None):
        return MediaControlResult(
            **verifier.control(args.app_id, args.action, args.position_seconds)
        )

    registry.register(
        ToolDefinition(
            "control_media_session",
            "Send play, pause, next, previous or seek to one exact observed app_id. "
            "Command acceptance and the subsequent observation are separate; no automatic retry.",
            MediaControlInput,
            MediaControlResult,
            control,
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("media_session_verification",),
        )
    )


class ProcessAudioInput(ToolModel):
    window_id: str
    duration_seconds: Annotated[float, Field(ge=0.1, le=5)] = 1.0


class ProcessAudioResult(ToolModel):
    status: str
    reason: str
    sessions: list[dict[str, object]]


def register_process_audio(registry, observe):
    def execute(args, _context=None):
        from desktop_agent.application.window_tool_session import window_tool_session

        current = window_tool_session.get()
        if current is None:
            raise ValueError("window_session_unavailable")
        _handle, process_id = current.resolve(args.window_id)
        return ProcessAudioResult(**observe(process_id, args.duration_seconds))

    registry.register(
        ToolDefinition(
            "observe_process_audio",
            "Sample the selected window process audio session peak. Audio signal does not identify media; silence is inconclusive.",
            ProcessAudioInput,
            ProcessAudioResult,
            execute,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("process_audio_metering",),
        )
    )


class FindDesktopItemInput(ToolModel):
    name: str


class DesktopItemResult(ToolModel):
    name: str
    screen_position: tuple[int, int]
    monitor: str
    process_id: int


class PointDesktopItemInput(ToolModel):
    item: DesktopItemResult


class PointDesktopItemResult(ToolModel):
    completed: bool
    origin: tuple[int, int]
    final_position: tuple[int, int]
    minimized_window_count: int


class InspectPointInput(ToolModel):
    x: int
    y: int


class InspectPointResult(ToolModel):
    element: dict[str, object]


class CaptureWindowInput(ToolModel):
    handle: int


class CaptureWindowResult(ToolModel):
    screen: CapturedScreen


class CaptureDisplaysInput(ToolModel):
    pass


class InspectRegionInput(ToolModel):
    x: int
    y: int
    width: Annotated[int, Field(ge=1)]
    height: Annotated[int, Field(ge=1)]


class InspectRegionResult(ToolModel):
    screen: CapturedScreen


class InspectWindowInput(ToolModel):
    window_id: str


class InspectWindowResult(ToolModel):
    screen: CapturedScreen
    window_id: str
    snapshot_id: str | None = None


class RecognizeWindowTextInput(ToolModel):
    window_id: str
    query: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    queries: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=20
    )
    languages: list[str] = Field(default_factory=list)
    snapshot_id: str | None = None


class NearbyRecognizedText(ToolModel):
    text: str
    language: str
    image_bounds: tuple[int, int, int, int]
    desktop_bounds: tuple[int, int, int, int]
    desktop_point: tuple[int, int]


class RecognizedTextMatch(NearbyRecognizedText):
    nearby_text: list[NearbyRecognizedText] = Field(default_factory=list)


class OcrCandidateGroup(ToolModel):
    query: str
    matches: list[RecognizedTextMatch]


class RecognizeWindowTextResult(ToolModel):
    window_id: str
    query: str | None
    matches: list[RecognizedTextMatch]
    groups: list[OcrCandidateGroup] = Field(default_factory=list)
    view_fingerprint: str = ""
    available_languages: tuple[str, ...]
    used_languages: tuple[str, ...]
    unavailable_languages: tuple[str, ...]
    capture_bounds: tuple[int, int, int, int]
    image_size: tuple[int, int]
    elapsed_ms: int
    snapshot_id: str | None = None
    _ocr_lines: tuple[OcrLine, ...] = PrivateAttr(default=())

    @property
    def ocr_lines(self) -> tuple[OcrLine, ...]:
        return self._ocr_lines


class ListDisplaysInput(ToolModel):
    pass


class ListDisplaysResult(ToolModel):
    displays: list[dict[str, object]]


class InspectDisplayInput(ToolModel):
    display_index: Annotated[int, Field(ge=0)]


class FindAccessibleControlInput(ToolModel):
    window_id: str
    name: Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
    editable: bool = Field(default=False, description="Require an Edit or ComboBox that can be focused for typing.")


class FindAccessibleControlResult(ToolModel):
    window_id: str
    found: bool
    name: str | None = None
    role: str | None = None
    point: tuple[int, int] | None = None


def register_accessible_control_lookup(registry: "ToolRegistry", observer: object) -> None:
    lookup = getattr(type(observer), "find_named_control", None)
    if not callable(lookup):
        return

    def find(args: FindAccessibleControlInput, _context=None) -> FindAccessibleControlResult:
        from desktop_agent.application.usage_context import check_request_cancelled
        from desktop_agent.application.window_tool_session import window_tool_session

        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        # A window-wide tree query cannot be limited to the selected rectangle.
        if session.selected_capture_window is not None:
            raise ValueError("accessible_lookup_unavailable_for_selected_area")
        identity = session.resolve(args.window_id)
        check_request_cancelled()
        target = lookup(observer, identity, args.name, editable=True) if args.editable else lookup(observer, identity, args.name)
        session.uia_lookup_windows.add(identity)
        if target is None and session.select_accessible_control is not None:
            observe = getattr(type(observer), "observe_control_tree", None)
            validate = getattr(type(observer), "validate_cached_target", None)
            attempt = (identity, " ".join(args.name.casefold().split()))
            attempts = session.accessible_selection_attempts
            if callable(observe) and callable(validate) and attempt not in attempts and len(attempts) < 4:
                attempts.add(attempt)
                try:
                    tree = observe(observer, identity, args.name)
                    candidates = {
                        f"c{index}": (control, group)
                        for index, (control, group) in enumerate(tree, start=1)
                        if (control.name or control.automation_id)
                        and (not args.editable or control.control_type in {"Edit", "ComboBox"})
                    }
                    if candidates:
                        selected = session.select_accessible_control(args.name, [
                            {"id": key, "name": control.name, "role": control.control_type,
                             "automation_id": control.automation_id, "group": group}
                            for key, (control, group) in candidates.items()
                        ])
                        match = candidates.get(selected)
                        if match is not None and validate(observer, match[0].target_id, identity) is None:
                            target = match[0]
                except Exception as exc:
                    from desktop_agent.application.errors import UserInterruptedPointerMove
                    from desktop_agent.application.request_steering import SteeringPending

                    if isinstance(exc, (UserInterruptedPointerMove, SteeringPending)):
                        raise
                check_request_cancelled()
        if target is None:
            return FindAccessibleControlResult(window_id=args.window_id, found=False)
        left, top, right, bottom = target.rectangle
        return FindAccessibleControlResult(
            window_id=args.window_id, found=True, name=target.name,
            role=target.control_type, point=((left + right) // 2, (top + bottom) // 2),
        )

    registry.register(ToolDefinition(
        "find_accessible_control",
        "Resolve one enabled visible control in a listed window from its label or automation ID. "
        "If local matching fails, use the window's accessibility controls before visual fallback. "
        "Hit-test the returned point before pointer input.",
        FindAccessibleControlInput, FindAccessibleControlResult, find,
        planning_safe=True, conditional_plan_safe=True,
        requires_capabilities=("ui_automation", "window_management"),
    ))


class WaitForControlInput(ToolModel):
    window_id: str
    name: Annotated[str, Field(min_length=1, max_length=160, pattern=r"\S")]
    present: bool = True
    timeout_seconds: Annotated[float, Field(ge=0.1, le=30)] = 5.0


class WaitForControlResult(ToolModel):
    satisfied: bool
    window_id: str


def register_control_wait(registry: "ToolRegistry", observer: object) -> None:
    watcher = getattr(type(observer), "wait_for_control", None)
    if not callable(watcher):
        return

    def wait(args: WaitForControlInput, context=None) -> WaitForControlResult:
        from desktop_agent.application.request_steering import check_for_steering
        from desktop_agent.application.usage_context import check_request_cancelled
        from desktop_agent.application.window_tool_session import window_tool_session

        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        identity = session.resolve(args.window_id)
        if session.selected_capture_window is not None and identity != session.selected_capture_window:
            raise ValueError("window_outside_selected_capture_scope")

        def check():
            interrupt = getattr(context, "check_interruption", None)
            if callable(interrupt):
                interrupt()
            check_request_cancelled()
            check_for_steering()

        satisfied = watcher(
            observer, identity, args.name, present=args.present,
            timeout=args.timeout_seconds, check=check,
        )
        session.resolve(args.window_id)
        return WaitForControlResult(satisfied=satisfied, window_id=args.window_id)

    registry.register(ToolDefinition(
        "wait_for_control",
        "Wait locally for an enabled control with this exact accessible label to appear or disappear "
        "in a listed window. Branch on satisfied before continuing the action batch.",
        WaitForControlInput, WaitForControlResult, wait,
        conditional_plan_safe=True,
        requires_capabilities=("ui_automation", "window_management"),
    ))


class WaitForChangeInput(ToolModel):
    scope: Literal["window", "region"]
    window_id: str | None = None
    x: int | None = None
    y: int | None = None
    width: int | None = None
    height: int | None = None
    timeout_seconds: Annotated[float, Field(ge=1, le=60)] = 10.0
    settle_seconds: Annotated[float, Field(ge=0, le=3)] = 0.0


class WaitForChangeResult(ToolModel):
    changed: bool
    settled: bool = False
    elapsed_seconds: float
    difference: float
    screen: CapturedScreen
    window_id: str | None = None


class CaptureDisplaysResult(ToolModel):
    screens: list[CapturedScreen]


class ListWindowsInput(ToolModel):
    include_titles: bool = False


class ListWindowsResult(ToolModel):
    windows: list[dict[str, object]]


class GetWindowInput(ToolModel):
    window_id: str
    include_title: bool = False


class GetWindowResult(ToolModel):
    window: dict[str, object]


class WindowStateInput(ToolModel):
    window_id: str


class WindowStateResult(ToolModel):
    window: dict[str, object]


class MoveWindowInput(WindowStateInput):
    x: int
    y: int


class ResizeWindowInput(WindowStateInput):
    width: int
    height: int


class WaitInput(ToolModel):
    seconds: Annotated[float, Field(ge=0, le=8)]


class WaitResult(ToolModel):
    elapsed_seconds: float


class TypeTextInput(ToolModel):
    text: str = Field(min_length=1, max_length=MAX_DESKTOP_TEXT_CHARACTERS)
    mode: Literal["update", "append", "prepend"]


class TypeTextResult(ToolModel):
    characters_sent: int


class PressKeysInput(ToolModel):
    keys: list[Annotated[str, Field(pattern=KEY_NAME_PATTERN)]] = Field(
        min_length=1,
        max_length=4,
    )
    allow_plain_key: bool = False


class PressKeysResult(ToolModel):
    keys_sent: list[str]


class LaunchApplicationInput(ToolModel):
    application_name: str = Field(min_length=1, max_length=120)
    readiness_question: LaunchReadinessQuestion | None = None


class LaunchApplicationResult(ToolModel):
    application_name: str
    window_id: str
    launched: bool
    activated: bool
    launch_ui_observation: dict[str, object] | None = None


class PointerActionInput(ToolModel):
    action: Literal[
        "move_pointer", "click", "double_click", "right_click", "middle_click", "scroll", "drag"
    ]
    rectangle: tuple[int, int, int, int]
    point: tuple[int, int]
    animate: bool
    restore_after_action: bool
    wheel_delta: int = 0
    drag_rectangle: tuple[int, int, int, int] | None = None
    drag_point: tuple[int, int] | None = None


class PointerActionResult(ToolModel):
    origin: tuple[int, int]
    final_position: tuple[int, int]


@dataclass(frozen=True, slots=True)
class ToolDefinition(Generic[InputT, OutputT]):
    name: str
    description: str
    input_model: type[InputT]
    output_model: type[OutputT]
    execute: Callable[..., OutputT]
    planning_safe: bool = False
    conditional_plan_safe: bool = False
    completes_task: bool = False
    invalidates_snapshots: bool = False
    platform: str = "depends_on_configured_platform_adapter"
    requires_capabilities: tuple[str, ...] = ()
    invalidates_snapshots_before: bool = False

    def planner_result_description(self) -> dict[str, object]:
        """Describe result paths and effects when argument schemas are already bound."""

        def compact(value: object, *, property_names: bool = False) -> object:
            if isinstance(value, dict):
                return {
                    key: compact(item, property_names=key in {"properties", "$defs", "definitions"})
                    for key, item in value.items()
                    if property_names or key != "title"
                }
            if isinstance(value, list):
                return [compact(item) for item in value]
            return value

        result: dict[str, object] = {
            "name": self.name,
            "description": self.description,
            "result": compact(self.output_model.model_json_schema()),
            "invalidates_snapshots": self.invalidates_snapshots,
        }
        if self.completes_task:
            result["may_complete_task"] = True
        return result

    def planner_description(self) -> dict[str, object]:
        """Describe one shared tool consistently to either planner."""
        return {
            "name": self.name,
            "description": self.description,
            "arguments": self.input_model.model_json_schema(),
            "result": self.output_model.model_json_schema(),
            "may_complete_task": self.completes_task,
            "effect": "may_change_screen_or_input"
            if self.invalidates_snapshots
            else "observation_or_wait",
            "platform": self.platform,
            "requires_capabilities": self.requires_capabilities,
            "prerequisites": (
                "typed arguments; request context and locally verified target when required"
            ),
        }


class ToolRegistry:
    """Validate inputs and outputs at the boundary of each registered operation."""

    def __init__(
        self,
        capability_report: PlatformCapabilityReport | None = None,
        *,
        ocr_decisions: "OcrDecisionResolver | None" = None,
        launch_readiness=None,
    ) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._capability_report = capability_report
        self.ocr_decisions = ocr_decisions
        self.launch_readiness = launch_readiness

    def ocr_decisions_available(self) -> bool:
        return self.ocr_decisions is not None and self.ocr_decisions.is_available()

    @property
    def capability_report(self) -> PlatformCapabilityReport | None:
        return self._capability_report

    def capability_available(self, capability: str) -> bool:
        """Treat an absent report as a test or embedding context with no gating."""
        if self._capability_report is None:
            return True
        return self._capability_report.is_available(capability)

    def capability_context(self) -> dict[str, object] | None:
        return self._capability_report.as_context() if self._capability_report else None

    def unavailable_capabilities(self, definition: ToolDefinition) -> tuple[str, ...]:
        return tuple(
            capability
            for capability in definition.requires_capabilities
            if not self.capability_available(capability)
        )

    def is_available(self, name: str) -> bool:
        if name in _UNSCOPED_CAPTURE_TOOLS:
            from desktop_agent.application.window_tool_session import window_tool_session

            session = window_tool_session.get()
            if session is not None and session.selected_capture_window is not None:
                return False
        definition = self._tools.get(name)
        return definition is not None and not self.unavailable_capabilities(definition)

    def register(self, definition: ToolDefinition) -> None:
        if definition.name in self._tools:
            raise ValueError(f"Duplicate tool: {definition.name}")
        self._tools[definition.name] = definition

    def schemas(self) -> list[dict[str, object]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_model.model_json_schema(),
            }
            for tool in self._tools.values()
            if self.is_available(tool.name)
        ]

    def planning_tools(self) -> tuple[ToolDefinition, ...]:
        """Return tools marked safe for observations before an action plan exists."""
        return tuple(
            tool
            for tool in self._tools.values()
            if tool.planning_safe and self.is_available(tool.name)
        )

    def conditional_plan_tools(self) -> tuple[ToolDefinition, ...]:
        """Return typed tools explicitly approved for result-branch execution."""
        return tuple(
            tool
            for tool in self._tools.values()
            if tool.conditional_plan_safe and self.is_available(tool.name)
        )

    def get_definition(self, name: str) -> ToolDefinition | None:
        """Return tool metadata for local policy validation."""
        return self._tools.get(name)

    def recognized_arguments(
        self,
        name: str,
        arguments: dict[str, object],
        *,
        preserve_result_references: bool = False,
    ) -> dict[str, object]:
        tool = self._tools.get(name)
        if tool is None:
            return arguments
        return recognized_tool_arguments(
            arguments,
            _tool_input_schema(tool.input_model),
            preserve_result_references=preserve_result_references,
        )

    def call(
        self, name: str, arguments: dict[str, object], *, execution_context: object | None = None
    ) -> ToolModel:
        tool = self._tools.get(name)
        if tool is None:
            raise ValueError(f"Unknown tool: {name}")
        unavailable = self.unavailable_capabilities(tool)
        if unavailable:
            capability = unavailable[0]
            state = self._capability_report.capabilities.get(capability)
            raise ToolCapabilityUnavailable(
                capability,
                state.reason_code if state is not None else "capability_not_reported",
            )
        inputs = tool.input_model.model_validate(self.recognized_arguments(name, arguments))
        if name in _UNSCOPED_CAPTURE_TOOLS or name in _WINDOW_CAPTURE_TOOLS:
            from desktop_agent.application.window_tool_session import window_tool_session

            capture_session = window_tool_session.get()
            if capture_session is not None and capture_session.selected_capture_window is not None:
                selected_window = capture_session.selected_capture_window
                if name in _UNSCOPED_CAPTURE_TOOLS:
                    raise ValueError("capture_outside_selected_window")
                if name == "capture_window":
                    if inputs.handle != selected_window[0]:
                        raise ValueError("capture_outside_selected_window")
                    capture_session.manager.agent_window_info(selected_window)
                elif capture_session.resolve(inputs.window_id) != selected_window:
                    raise ValueError("capture_outside_selected_window")
        session = None
        if tool.invalidates_snapshots:
            from desktop_agent.application.window_tool_session import window_tool_session

            session = window_tool_session.get()
        if session is not None and tool.invalidates_snapshots_before:
            session.snapshots.clear()
        try:
            return tool.output_model.model_validate(tool.execute(inputs, execution_context))
        except BaseException:
            if session is not None and tool.invalidates_snapshots_before:
                session.snapshots.clear()
            raise
        finally:
            if session is not None and not tool.invalidates_snapshots_before:
                session.snapshots.clear()


def register_point_inspection(registry: ToolRegistry, observer: object) -> None:
    """Register the same point inspection for local and visual execution."""

    def inspect(args: InspectPointInput, _context=None) -> InspectPointResult:
        element = dict(observer.element_at_point((args.x, args.y)))
        element["observed_point"] = (args.x, args.y)
        return InspectPointResult(element=element)

    registry.register(
        ToolDefinition(
            "inspect_point",
            "Inspect the element at a screen point.",
            InspectPointInput,
            InspectPointResult,
            inspect,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("ui_automation",),
        )
    )


def register_desktop_item_pointer(
    registry: ToolRegistry,
    point_handler: Callable[[DesktopItemResult, object | None], PointDesktopItemResult],
) -> None:
    """Register a locally checked pointer move for an item found on the desktop."""
    registry.register(
        ToolDefinition(
            "point_desktop_item",
            "Move the pointer onto a desktop item returned by find_desktop_item. "
            "The client rechecks the item and any windows covering it before moving.",
            PointDesktopItemInput,
            PointDesktopItemResult,
            lambda args, context=None: point_handler(args.item, context),
            conditional_plan_safe=True,
            completes_task=True,
            invalidates_snapshots=True,
            requires_capabilities=(
                "desktop_item_lookup",
                "pointer_input",
                "ui_automation",
                "window_management",
            ),
        )
    )


def register_window_capture(registry: ToolRegistry, screen_capture: object) -> None:
    """Register a window capture with its image and desktop geometry together."""

    def capture(args: CaptureWindowInput, _context=None) -> CaptureWindowResult:
        return CaptureWindowResult(screen=screen_capture.capture_window(args.handle))

    registry.register(
        ToolDefinition(
            "capture_window",
            "Capture a window with its desktop bounds.",
            CaptureWindowInput,
            CaptureWindowResult,
            capture,
            requires_capabilities=("screen_capture", "image_processing", "window_management"),
        )
    )

    def capture_displays(_args: CaptureDisplaysInput, context=None) -> CaptureDisplaysResult:
        return CaptureDisplaysResult(
            screens=list(
                screen_capture.capture_displays(
                    timing_callback=context if callable(context) else None,
                )
            )
        )

    registry.register(
        ToolDefinition(
            "capture_displays",
            "Capture current display images with desktop geometry.",
            CaptureDisplaysInput,
            CaptureDisplaysResult,
            capture_displays,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("screen_capture", "image_processing"),
        )
    )


def register_region_inspection(registry: ToolRegistry, screen_capture: object) -> None:
    """Capture a caller-selected desktop region with its original screen geometry."""

    def inspect(args: InspectRegionInput, _context=None) -> InspectRegionResult:
        if (
            type(args.width) is not int
            or type(args.height) is not int
            or args.width <= 0
            or args.height <= 0
        ):
            raise ValueError("inspection_region_geometry_invalid")
        bounds = (args.x, args.y, args.x + args.width, args.y + args.height)
        displays = screen_capture.display_bounds()
        if not displays:
            raise ValueError("inspection_displays_unavailable")
        desktop = (
            min(display[0] for display in displays),
            min(display[1] for display in displays),
            max(display[2] for display in displays),
            max(display[3] for display in displays),
        )
        bounds = (
            max(bounds[0], desktop[0]),
            max(bounds[1], desktop[1]),
            min(bounds[2], desktop[2]),
            min(bounds[3], desktop[3]),
        )
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            raise ValueError("inspection_region_outside_displays")
        screen = screen_capture.capture_window_region(bounds)
        return InspectRegionResult(screen=screen)

    registry.register(
        ToolDefinition(
            "inspect_region",
            "Capture a specified desktop rectangle for visual inspection. Coordinates use desktop pixels.",
            InspectRegionInput,
            InspectRegionResult,
            inspect,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("screen_capture", "image_processing"),
        )
    )


def register_window_inspection(registry: ToolRegistry, screen_capture: object) -> None:
    """Capture a request-scoped window without requiring it to be foreground."""
    from desktop_agent.application.window_tool_session import window_tool_session

    def inspect(args: InspectWindowInput, _context=None) -> InspectWindowResult:
        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        if (
            callable(getattr(type(screen_capture), "capture_native_window", None))
            and registry.is_available("capture_window_snapshot")
            and registry.is_available("render_snapshot")
        ):
            snapshot = registry.call("capture_window_snapshot", {"window_id": args.window_id})
            snapshot_id = snapshot.snapshot["snapshot_id"]
            screen = registry.call("render_snapshot", {"snapshot_id": snapshot_id}).screen
            return InspectWindowResult(
                screen=screen, window_id=args.window_id, snapshot_id=snapshot_id
            )
        identity = session.resolve(args.window_id)
        before = session.get_window(args.window_id)
        screen = screen_capture.capture_window(identity[0])
        after = session.get_window(args.window_id)
        if before.get("bounds") != after.get("bounds"):
            raise RuntimeError("window_moved_during_inspection")
        return InspectWindowResult(screen=screen, window_id=args.window_id)

    registry.register(
        ToolDefinition(
            "inspect_window",
            "Capture a listed window for visual layout or appearance with desktop bounds. If the next decision only needs legible text, use recognize_window_text instead to avoid sending an image to a vision model.",
            InspectWindowInput,
            InspectWindowResult,
            inspect,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("screen_capture", "image_processing", "window_management"),
        )
    )


def register_display_inspection(registry: ToolRegistry, screen_capture: object) -> None:
    """List display bounds and capture one selected display."""

    def list_displays(_args: ListDisplaysInput, _context=None) -> ListDisplaysResult:
        return ListDisplaysResult(
            displays=[
                {"display_index": index, "desktop_bounds": bounds}
                for index, bounds in enumerate(screen_capture.display_bounds())
            ]
        )

    def inspect(args: InspectDisplayInput, _context=None) -> InspectRegionResult:
        bounds = screen_capture.display_bounds()
        if args.display_index >= len(bounds):
            raise ValueError("display_index_unavailable")
        screen = screen_capture.capture_window_region(bounds[args.display_index])
        return InspectRegionResult(screen=replace(screen, label=f"Display {args.display_index}"))

    registry.register(
        ToolDefinition(
            "list_displays",
            "List current displays with zero-based indices and desktop bounds.",
            ListDisplaysInput,
            ListDisplaysResult,
            list_displays,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("screen_capture",),
        )
    )
    registry.register(
        ToolDefinition(
            "inspect_display",
            "Capture one display by index.",
            InspectDisplayInput,
            InspectRegionResult,
            inspect,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("screen_capture", "image_processing"),
        )
    )


def wait_with_interruption(seconds: float, context: object | None) -> None:
    """Check for user interruption while waiting without polling captures rapidly."""
    deadline = time.monotonic() + seconds
    check = getattr(context, "check_interruption", None)
    while True:
        if callable(check):
            check()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))


def register_change_wait(registry: ToolRegistry, screen_capture=None) -> None:
    """Poll a window or desktop region for a visible change, without claiming task success."""

    def wait(args: WaitForChangeInput, _context=None) -> WaitForChangeResult:
        from PIL import Image, ImageChops, ImageStat

        if args.scope == "window":
            if not args.window_id or any(
                v is not None for v in (args.x, args.y, args.width, args.height)
            ):
                raise ValueError("invalid_window_scope")
            def capture():
                return registry.call("inspect_window", {"window_id": args.window_id}).screen
        else:
            if args.window_id is not None or any(
                type(v) is not int for v in (args.x, args.y, args.width, args.height)
            ):
                raise ValueError("invalid_region_scope")
            region = {"x": args.x, "y": args.y, "width": args.width, "height": args.height}
            def capture():
                return registry.call("inspect_region", region).screen

        from desktop_agent.application.request_steering import check_for_steering
        from desktop_agent.application.usage_context import check_request_cancelled
        from desktop_agent.application.window_tool_session import window_tool_session

        session = window_tool_session.get()
        native = getattr(type(screen_capture), "capture_native_window", None)
        identity = session.resolve(args.window_id) if args.scope == "window" and session and callable(native) else None
        if session and session.selected_capture_window is not None:
            if args.scope != "window" or session.resolve(args.window_id) != session.selected_capture_window:
                raise ValueError("window_outside_selected_capture_scope")

        screen = None

        def sample():
            nonlocal screen
            if identity is not None:
                session.resolve(args.window_id)
                image, bounds = native(screen_capture, identity[0])
                with image:
                    return image.resize((96, 54)).convert("RGB"), bounds
            screen = capture()
            with Image.open(BytesIO(screen.image_bytes)) as image:
                return image.resize((96, 54)).convert("RGB"), screen.screen_bounds

        def pixel_difference(first, second):
            with ImageChops.difference(first, second) as diff:
                return sum(ImageStat.Stat(diff).mean) / (3 * 255)

        started = time.monotonic()
        deadline = started + args.timeout_seconds
        interrupt = getattr(_context, "check_interruption", None)

        def check():
            if callable(interrupt):
                interrupt()
            check_request_cancelled()
            check_for_steering()

        check()
        baseline, initial_bounds = sample()
        previous = baseline
        stable_since = time.monotonic()
        difference = 0.0
        changed = settled = False
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                wait_with_interruption(min(0.15 if identity else 0.5, remaining), _context)
                check()
                if time.monotonic() >= deadline:
                    break
                current, bounds = sample()
                try:
                    if bounds != initial_bounds:
                        raise RuntimeError("capture_bounds_changed_during_wait")
                    difference = pixel_difference(baseline, current)
                    changed = changed or difference >= 0.02
                    now = time.monotonic()
                    if pixel_difference(previous, current) >= 0.003:
                        stable_since = now
                    settled = args.settle_seconds > 0 and now - stable_since >= args.settle_seconds
                    if settled or (changed and not args.settle_seconds):
                        break
                    if previous is not baseline:
                        previous.close()
                    previous, current = current, None
                finally:
                    if current is not None:
                        current.close()
        finally:
            if previous is not baseline:
                previous.close()
            baseline.close()
        if identity is not None:
            check()
            screen = capture()
            if screen.screen_bounds != initial_bounds:
                raise RuntimeError("capture_bounds_changed_during_wait")
        return WaitForChangeResult(
            changed=changed, settled=settled,
            elapsed_seconds=round(time.monotonic() - started, 3),
            difference=round(difference, 4), screen=screen, window_id=args.window_id,
        )

    registry.register(
        ToolDefinition(
            "wait_for_change",
            "Wait for visible pixel change or for the surface to settle for settle_seconds; neither proves success.",
            WaitForChangeInput,
            WaitForChangeResult,
            wait,
            conditional_plan_safe=True,
            requires_capabilities=("screen_capture", "image_processing"),
        )
    )


def register_bounded_wait(registry: ToolRegistry) -> None:
    """Wait between local steps without treating elapsed time as confirmation."""

    def wait(args: WaitInput, _context=None) -> WaitResult:
        started = time.monotonic()
        wait_with_interruption(args.seconds, _context)
        return WaitResult(elapsed_seconds=time.monotonic() - started)

    registry.register(
        ToolDefinition(
            "wait",
            "Wait briefly before the next local action; a delay does not verify an outcome.",
            WaitInput,
            WaitResult,
            wait,
            conditional_plan_safe=True,
            platform="any",
        )
    )


def register_text_input(registry: ToolRegistry, text_input: object) -> None:
    from desktop_agent.domain.desktop_action import TextEditMode

    def type_text(args: TypeTextInput, _context=None) -> TypeTextResult:
        return TypeTextResult(
            characters_sent=text_input.type_text(args.text, mode=TextEditMode(args.mode))
        )

    registry.register(
        ToolDefinition(
            "type_text",
            "Type into the checked focused field.",
            TypeTextInput,
            TypeTextResult,
            type_text,
            invalidates_snapshots=True,
            requires_capabilities=("text_input",),
        )
    )


def register_keyboard_actions(registry: ToolRegistry, text_input: object) -> None:
    """Register typed key-chord input through the Windows keyboard adapter."""

    def press_keys(args: PressKeysInput, _context=None) -> PressKeysResult:
        sent = (
            text_input.press_keys(args.keys, allow_plain_key=True)
            if args.allow_plain_key
            else text_input.press_keys(args.keys)
        )
        return PressKeysResult(keys_sent=sent)

    registry.register(
        ToolDefinition(
            "press_keys",
            "Press an allowlisted key chord in the verified foreground app.",
            PressKeysInput,
            PressKeysResult,
            press_keys,
            invalidates_snapshots=True,
            requires_capabilities=("keyboard_input",),
        )
    )


@dataclass(frozen=True, slots=True)
class PointerExecutionContext:
    description: str
    validate: Callable[[], None]
    validate_destination: Callable[[], None]
    timing_callback: Callable[[str, int, bool], None] | None = None
    dispatch_snapshot_callback: Callable[[str, tuple[int, int], int | None], None] | None = None
    validate_hovered_target: Callable[[], None] | None = None
    highlight_rectangle: tuple[int, int, int, int] | None = None
    fast_drag: bool = False


def register_pointer_actions(registry: ToolRegistry, pointer: object) -> None:
    """Register pointer actions behind caller supplied screen and target validation."""
    from desktop_agent.domain.desktop_action import ControlTarget

    actions = (
        "move_pointer",
        "click",
        "double_click",
        "right_click",
        "middle_click",
        "scroll",
        "drag",
    )

    def execute(
        args: PointerActionInput, context: PointerExecutionContext | None = None
    ) -> PointerActionResult:
        if context is None:
            raise ValueError("pointer_action_requires_target_validation")
        left, top, right, bottom = args.rectangle
        x, y = args.point
        if right <= left or bottom <= top or not (left <= x < right and top <= y < bottom):
            raise ValueError("pointer_target_geometry_invalid")
        target = ControlTarget(
            "shared-pointer-target", context.description, "Button", "", True, args.rectangle
        )
        if args.action == "move_pointer":
            highlight = (
                {"highlight_rectangle": context.highlight_rectangle}
                if context.highlight_rectangle is not None
                else {}
            )
            origin = pointer.move_to(
                target, animate=args.animate, validate_after_move=context.validate, **highlight
            )
        elif args.action == "scroll":
            if args.wheel_delta == 0:
                raise ValueError("scroll_delta_invalid")
            origin = pointer.move_to_and_scroll(
                target,
                wheel_delta=args.wheel_delta,
                animate=args.animate,
                validate_before_action=context.validate,
                restore_after_action=args.restore_after_action,
                timing_callback=context.timing_callback,
            )
        elif args.action == "drag":
            if args.drag_rectangle is None or args.drag_point is None:
                raise ValueError("drag_destination_missing")
            dl, dt, dr, db = args.drag_rectangle
            dx, dy = args.drag_point
            if dr <= dl or db <= dt or not (dl <= dx < dr and dt <= dy < db):
                raise ValueError("drag_destination_geometry_invalid")
            destination = ControlTarget(
                "shared-pointer-destination",
                "Drag destination",
                "Button",
                "",
                True,
                args.drag_rectangle,
            )
            origin = pointer.move_to_and_drag(
                target,
                destination,
                animate=args.animate,
                validate_before_action=context.validate,
                validate_before_release=context.validate_destination,
                restore_after_action=args.restore_after_action,
                timing_callback=context.timing_callback,
                **({"fast": True} if context.fast_drag else {}),
            )
        else:
            origin = pointer.move_to_and_click(
                target,
                animate=args.animate,
                validate_before_click=context.validate,
                click_count=2 if args.action == "double_click" else 1,
                button={"right_click": "right", "middle_click": "middle"}.get(args.action, "left"),
                restore_after_action=args.restore_after_action,
                timing_callback=context.timing_callback,
                dispatch_snapshot_callback=context.dispatch_snapshot_callback,
                **(
                    {"highlight_rectangle": context.highlight_rectangle}
                    if context.highlight_rectangle is not None
                    else {}
                ),
                **(
                    {"on_hover": context.validate_hovered_target}
                    if context.validate_hovered_target
                    else {}
                ),
            )
        return PointerActionResult(
            origin=origin, final_position=args.drag_point if args.action == "drag" else args.point
        )

    for action in actions:
        registry.register(
            ToolDefinition(
                action,
                f"Perform a locally validated {action}.",
                PointerActionInput,
                PointerActionResult,
                execute,
                invalidates_snapshots=True,
                requires_capabilities=("pointer_input",),
            )
        )


def register_window_ocr(registry: ToolRegistry, screen_capture: object) -> None:
    """Expose native-resolution local OCR without treating text as a control."""
    from desktop_agent.application.window_tool_session import window_tool_session

    def recognize(args: RecognizeWindowTextInput, _context=None) -> RecognizeWindowTextResult:
        from desktop_agent.application.ocr_context import candidate_queries, match_candidate_lines

        started = time.perf_counter()
        queries = candidate_queries(args.query, args.queries)
        session = window_tool_session.get()
        if session is None:
            raise ValueError("window_session_unavailable")
        identity = session.resolve(args.window_id)
        snapshot_id = args.snapshot_id
        if (
            snapshot_id is None
            and callable(getattr(type(screen_capture), "capture_native_window", None))
            and callable(getattr(screen_capture, "recognize_native_image", None))
            and registry.is_available("capture_window_snapshot")
            and registry.is_available("recognize_snapshot_text")
        ):
            captured = registry.call("capture_window_snapshot", {"window_id": args.window_id})
            snapshot_id = captured.snapshot["snapshot_id"]
        if snapshot_id is not None:
            snapshot = session.snapshots.get(snapshot_id)
            if snapshot.identity != identity:
                raise ValueError("snapshot_window_mismatch")
            result = registry.call(
                "recognize_snapshot_text",
                {
                    "snapshot_id": snapshot_id,
                    "query": args.query,
                    "queries": args.queries,
                    "languages": args.languages,
                },
            )
            bounds = snapshot.bounds
            response = RecognizeWindowTextResult(
                window_id=args.window_id,
                query=args.query,
                matches=[RecognizedTextMatch(**match) for match in result.matches],
                groups=result.groups,
                view_fingerprint=result.view_fingerprint,
                available_languages=result.available_languages,
                used_languages=result.used_languages,
                unavailable_languages=result.unavailable_languages,
                capture_bounds=bounds,
                image_size=(bounds[2] - bounds[0], bounds[3] - bounds[1]),
                elapsed_ms=round((time.perf_counter() - started) * 1000),
                snapshot_id=snapshot_id,
            )
            response._ocr_lines = result._ocr_lines
            return response
        capture = getattr(screen_capture, "recognize_window_text", None)
        if not callable(capture):
            raise ValueError("local_ocr_unavailable")
        observation = capture(identity[0], tuple(args.languages))
        session.resolve(args.window_id)
        left, top, right, bottom = observation.desktop_bounds
        if observation.image_size != (right - left, bottom - top):
            raise ValueError("ocr_capture_geometry_mismatch")
        groups, found = match_candidate_lines(
            observation.lines, queries, observation.desktop_bounds
        )
        matches = [RecognizedTextMatch(**item) for item in found]
        view_fingerprint = hashlib.sha256(
            json.dumps(
                [(line.text, line.language, line.bounds) for line in observation.lines],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        response = RecognizeWindowTextResult(
            window_id=args.window_id,
            query=args.query,
            matches=matches,
            groups=groups,
            view_fingerprint=view_fingerprint,
            available_languages=observation.available_languages,
            used_languages=observation.used_languages,
            unavailable_languages=observation.unavailable_languages,
            capture_bounds=observation.desktop_bounds,
            image_size=observation.image_size,
            elapsed_ms=observation.elapsed_ms,
        )
        response._ocr_lines = observation.lines
        return response

    registry.register(
        ToolDefinition(
            "recognize_window_text",
            "Search a native window capture with OCR. Provide query or a nonempty queries array of candidate labels. Return groups in query order, aggregate matches, nearby lines and a view fingerprint. Nearby text is spatial context, not a verified value association. "
            "Use this before inspect_window when a text label, result, or value must be found or read. Matches are not verified controls; inspect a point before acting. "
            "Pass a fresh snapshot_id to reuse its OCR, or omit it for a fresh capture. "
            "The result includes its snapshot_id when available. "
            "An OCR miss is not proof of absence. Request only installed UI languages.",
            RecognizeWindowTextInput,
            RecognizeWindowTextResult,
            recognize,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("local_ocr", "window_capture", "window_management"),
        )
    )


def register_window_observation(
    registry: ToolRegistry,
    *,
    window_manager: object | None = None,
    screen_capture: object | None = None,
    diagnostics: object | None = None,
    automation_limits_provider=None,
) -> None:
    from desktop_agent.application.window_tool_session import window_tool_session

    def session():
        current = window_tool_session.get()
        if current is None:
            raise ValueError("window_session_unavailable")
        return current

    def list_windows(args: ListWindowsInput, _context=None) -> ListWindowsResult:
        return ListWindowsResult(windows=session().list_windows(include_titles=args.include_titles))

    def get_window(args: GetWindowInput, _context=None) -> GetWindowResult:
        return GetWindowResult(
            window=session().get_window(args.window_id, include_title=args.include_title)
        )

    registry.register(
        ToolDefinition(
            "list_windows",
            "List current windows.",
            ListWindowsInput,
            ListWindowsResult,
            list_windows,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("window_management",),
        )
    )
    registry.register(
        ToolDefinition(
            "get_window",
            "Read a window in this request.",
            GetWindowInput,
            GetWindowResult,
            get_window,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("window_management",),
        )
    )

    def change_state(args: WindowStateInput, minimize: bool) -> WindowStateResult:
        current = session()
        identity = current.resolve(args.window_id)
        state = current.manager.set_agent_window_state(identity, minimize=minimize)
        return WindowStateResult(
            window={
                key: value for key, value in state.items() if key not in {"handle", "process_id"}
            }
            | {"window_id": args.window_id}
        )

    registry.register(
        ToolDefinition(
            "minimize_window",
            "Minimize a window from this request.",
            WindowStateInput,
            WindowStateResult,
            lambda args, _context=None: change_state(args, True),
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("window_management",),
        )
    )
    registry.register(
        ToolDefinition(
            "restore_window",
            "Restore a window from this request.",
            WindowStateInput,
            WindowStateResult,
            lambda args, _context=None: change_state(args, False),
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("window_management",),
        )
    )

    def activate(args: WindowStateInput, _context=None) -> WindowStateResult:
        current = session()
        identity = current.resolve(args.window_id)
        activate_with_fallback = getattr(_context, "activate_window", None)
        if callable(activate_with_fallback):
            if not activate_with_fallback(identity):
                raise RuntimeError("window_activation_not_confirmed")
        else:
            activated = current.manager.activate_window(identity)
            if activated is None or not activated.activated:
                raise RuntimeError("window_activation_not_confirmed")
        tracker = getattr(_context, "surface_tracker", None)
        if tracker is not None:
            tracker.reset(target=identity)
        return WindowStateResult(window=current.get_window(args.window_id))

    def move(args: MoveWindowInput, _context=None) -> WindowStateResult:
        current = session()
        identity = current.resolve(args.window_id)
        state = current.get_window(args.window_id)
        left, top, right, bottom = state["bounds"]
        target = (args.x, args.y, args.x + right - left, args.y + bottom - top)
        actual = current.manager.set_window_bounds(
            identity,
            (left, top, right, bottom),
            target,
        )
        if tuple(actual) != target:
            raise RuntimeError("window_move_not_applied")
        return WindowStateResult(window=current.get_window(args.window_id))

    def resize(args: ResizeWindowInput, _context=None) -> WindowStateResult:
        if args.width <= 0 or args.height <= 0:
            raise ValueError("invalid_window_size")
        current = session()
        identity = current.resolve(args.window_id)
        left, top, right, bottom = current.get_window(args.window_id)["bounds"]
        target = (left, top, left + args.width, top + args.height)
        actual = current.manager.set_window_bounds(identity, (left, top, right, bottom), target)
        if tuple(actual) != target:
            raise RuntimeError("window_resize_not_applied")
        return WindowStateResult(window=current.get_window(args.window_id))

    registry.register(
        ToolDefinition(
            "activate_window",
            "Activate a listed window.",
            WindowStateInput,
            WindowStateResult,
            activate,
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("window_management",),
        )
    )
    registry.register(
        ToolDefinition(
            "move_window",
            "Move a listed window.",
            MoveWindowInput,
            WindowStateResult,
            move,
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("window_management",),
        )
    )
    registry.register(
        ToolDefinition(
            "resize_window",
            "Resize a listed window.",
            ResizeWindowInput,
            WindowStateResult,
            resize,
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("window_management",),
        )
    )

    if window_manager is not None:

        def launch_application(
            args: LaunchApplicationInput, _context=None
        ) -> LaunchApplicationResult:
            from desktop_agent.application.snapshot_tools import _record_probe_event
            from desktop_agent.application.usage_context import (
                launch_trace_context,
                request_id_context,
            )

            request_id = request_id_context.get()

            def trace(event, **details):
                if diagnostics is not None and request_id:
                    _record_probe_event(diagnostics, request_id, event, **details)

            def timed(stage, operation):
                started = time.perf_counter()
                trace("application_launch_stage_started", stage=stage)
                try:
                    result = operation()
                except Exception as exc:
                    trace(
                        "application_launch_stage_finished",
                        stage=stage,
                        status="error",
                        duration_ms=round((time.perf_counter() - started) * 1000),
                        error_type=type(exc).__name__,
                    )
                    raise
                trace(
                    "application_launch_stage_finished",
                    stage=stage,
                    status="ok",
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    found=result is not None,
                )
                return result

            current = session()
            application_name = args.application_name.strip()
            find_window = getattr(window_manager, "find_referenced_window", None)
            activation = timed(
                "take_early_application", lambda: current.take_early_application(application_name)
            )
            launched = activation is not None and activation.launched
            if activation is None and callable(find_window):
                activation = timed("find_referenced_window", lambda: find_window(application_name))
            elif activation is None:
                activation = timed(
                    "activate_referenced_window",
                    lambda: window_manager.activate_referenced_window(application_name),
                )
            if activation is None:
                token = launch_trace_context.set(trace)
                try:
                    activation = timed(
                        "launch_application",
                        lambda: window_manager.launch_application(application_name),
                    )
                finally:
                    launch_trace_context.reset(token)
                launched = activation is not None and bool(getattr(activation, "launched", False))
            if activation is None:
                raise RuntimeError("application_launch_not_confirmed")
            activated = bool(getattr(activation, "activated", False))
            if not activated:
                activate_with_fallback = getattr(_context, "activate_window", None)
                if callable(activate_with_fallback):
                    activated = bool(
                        timed(
                            "activate_window", lambda: activate_with_fallback(activation.identity)
                        )
                    )
                elif not launched:
                    result = timed(
                        "activate_window",
                        lambda: window_manager.activate_window(activation.identity),
                    )
                    activated = bool(result is not None and result.activated)
            observation = None
            plan = getattr(_context, "plan", None)
            uia_first = (
                not getattr(plan, "needs_desktop", False) and not getattr(plan, "teaching_mode", False)
                and registry.is_available("find_accessible_control")
                and current.needs_uia_before_pixels(current.register(activation.identity))
            )
            if launched and screen_capture is not None and not uia_first:
                from desktop_agent.application.snapshot_tools import observe_application_launch

                question = args.readiness_question
                plan = getattr(_context, "plan", None)
                reference = getattr(plan, "application_reference", None)
                if not question and isinstance(reference, str):
                    if reference.strip().casefold() == application_name.casefold():
                        question = getattr(plan, "readiness_question", None)
                observation = timed(
                    "readiness_probe",
                    lambda: observe_application_launch(
                        registry,
                        screen_capture,
                        activation.identity,
                        question,
                        application_name=application_name,
                        diagnostics=diagnostics,
                        request_id=request_id_context.get(),
                        check_interruption=getattr(_context, "check_interruption", None),
                        limits=automation_limits_provider() if automation_limits_provider else None,
                        snapshot_session=current,
                    ),
                )
            window_id = current.register(activation.identity)
            tracker = getattr(_context, "surface_tracker", None)
            if tracker is not None:
                tracker.reset(target=activation.identity)
            return LaunchApplicationResult(
                application_name=application_name,
                window_id=window_id,
                launched=launched,
                activated=activated,
                launch_ui_observation=observation,
            )

        registry.register(
            ToolDefinition(
                "launch_application",
                "Activate or launch a named app from the local catalog. Supply a structured "
                "English readiness_question for the first interaction. Never pass executable paths.",
                LaunchApplicationInput,
                LaunchApplicationResult,
                launch_application,
                conditional_plan_safe=True,
                invalidates_snapshots=True,
                invalidates_snapshots_before=True,
                requires_capabilities=(
                    "application_discovery",
                    "application_launch",
                    "window_management",
                ),
            )
        )
