"""Request-scoped state for alternating local plans and visual decisions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from desktop_agent.application.plan_history import summarize_plan_history
from desktop_agent.application.prompt_csv import bounded_prompt_csv

if TYPE_CHECKING:
    from desktop_agent.application.ocr_context import OcrTargetAmbiguity
    from desktop_agent.application.system_ui_tools import SurfaceTracker

_RETAINED_CHECKPOINTS = 8


def append_hybrid_checkpoint(steps: list[str], checkpoint: str) -> None:
    """Retain recent graph evidence without letting repeated segments bloat prompts."""
    steps.append(checkpoint)
    checkpoint_indexes = [
        index
        for index, item in enumerate(steps)
        if item.startswith("Hybrid checkpoint after local")
    ]
    for index in reversed(checkpoint_indexes[:-_RETAINED_CHECKPOINTS]):
        del steps[index]


@dataclass(slots=True)
class HybridExecutionState:
    """Carry safe checkpoints and budgets across local/visual plan segments.

    Result references and screenshot coordinates stay inside the graph that
    produced them. Only bounded summaries cross a visual-planning boundary.
    """

    local_tool_call_limit: int
    guide_step_limit: int = 0
    guided_task: bool = False
    local_tool_calls_used: int = 0
    guide_steps_used: int = 0
    graph_segments: int = 0
    completed_steps: list[str] = field(default_factory=list)
    surface_tracker: SurfaceTracker | None = None
    ocr_ambiguity: OcrTargetAmbiguity | None = None

    @property
    def remaining_local_tool_calls(self) -> int:
        return max(0, self.local_tool_call_limit - self.local_tool_calls_used)

    @property
    def remaining_guide_steps(self) -> int | None:
        if not self.guided_task or self.guide_step_limit == 0:
            return None
        return max(0, self.guide_step_limit - self.guide_steps_used)

    def execution_limit_for_next_graph(self) -> int:
        """Return the request-wide cap available to the next local graph."""
        remaining = self.remaining_local_tool_calls
        guide_remaining = self.remaining_guide_steps
        if guide_remaining is not None:
            remaining = min(remaining, guide_remaining)
        return remaining

    def record_local_graph(
        self,
        history: tuple[dict[str, object], ...],
        *,
        reason: str,
        source: str,
    ) -> None:
        """Save a bounded checkpoint after a graph yields or completes."""
        self.graph_segments += 1
        calls = len(history)
        self.local_tool_calls_used += calls
        if self.guided_task:
            self.guide_steps_used += calls

        summaries = summarize_plan_history(history)
        outcomes = bounded_prompt_csv(summaries, 2400)

        append_hybrid_checkpoint(
            self.completed_steps,
            f"Hybrid checkpoint after local graph segment {self.graph_segments} ({source}): "
            f"{calls} tool call(s), reason={reason}; outcomes={outcomes}. "
            "This is historical evidence. Continue the same user goal from the fresh current "
            "screen. Do not reuse old result references, screenshot IDs, or target coordinates.",
        )

    def record_local_budget_state(self) -> str:
        """Describe the currently available local budget for planner context."""
        remaining = self.remaining_local_tool_calls
        if remaining == 0:
            local_state = (
                "Hybrid runtime state: the request-wide local tool-call budget is exhausted. "
                "Continue with available visual actions or finish/clarify; no local sequence "
                "tools are available."
            )
        else:
            local_state = (
                "Hybrid runtime state: "
                f"{self.local_tool_calls_used}/{self.local_tool_call_limit} local tool calls used; "
                f"{remaining} remain for all later graph segments in this request."
            )
        if self.guided_task and self.guide_step_limit:
            local_state += f" Guide steps used: {self.guide_steps_used}/{self.guide_step_limit}."
        if self.graph_segments > _RETAINED_CHECKPOINTS:
            local_state += (
                " Earlier local graph details were compacted; the most recent checkpoints "
                "are retained."
            )
        return local_state
