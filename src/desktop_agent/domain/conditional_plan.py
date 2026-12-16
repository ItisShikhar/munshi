"""Typed, model-authored branches over local tool results."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from desktop_agent.domain.internal_text import InternalEnglishText

PLAN_TERMINALS = frozenset({"complete", "visual_fallback", "verify_ocr"})
OCR_DECISION_TOOLS = frozenset({"recognize_window_text", "recognize_snapshot_text"})
DecisionId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
DecisionText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=240),
]
DecisionInstruction = Annotated[InternalEnglishText, Field(max_length=240)]


class OcrDecisionCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: DecisionId
    label: DecisionText = Field(description="Exact OCR query label in its original language.")
    description: DecisionInstruction = Field(
        description="In English, explain how to distinguish this candidate and what its action does.",
    )


class OcrDecisionQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: DecisionId
    question: DecisionInstruction = Field(
        description="Ask which candidate advances the goal, in English.",
    )
    candidates: list[OcrDecisionCandidate] = Field(
        min_length=1,
        max_length=8,
        description="Include only candidates that could advance the goal from this screen.",
    )

    @model_validator(mode="after")
    def validate_candidates(self):
        ids = {candidate.id for candidate in self.candidates}
        labels = {candidate.label.casefold() for candidate in self.candidates}
        if "none_of_these" in ids or len(ids) != len(labels) or len(ids) != len(self.candidates):
            raise ValueError("OCR decision candidate IDs and labels must be unique")
        return self


class OcrDecisionBatch(BaseModel):
    """Resolve competing targets on one OCR step, including repeats of a single label.

    Prepare questions for later screens on their own OCR steps.
    """

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    state: DecisionInstruction = Field(
        description=(
            "In English, give the goal, app, relevant landmarks, and expected screen as a hypothesis."
        ),
    )
    questions: list[OcrDecisionQuestion] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def validate_question_ids(self):
        if len({question.id for question in self.questions}) != len(self.questions):
            raise ValueError("OCR decision question IDs must be unique")
        return self


class ConditionOperator(StrEnum):
    """Deterministic comparisons the client can evaluate without another model call."""

    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    CONTAINS = "contains"
    EXISTS = "exists"
    IS_NULL = "is_null"
    IS_TRUE = "is_true"
    IS_FALSE = "is_false"
    SAME_AS_PREVIOUS = "same_as_previous"


@dataclass(frozen=True, slots=True)
class PlanCondition:
    """A typed predicate over one or two local-tool results."""

    source_step: str
    path: str
    operator: ConditionOperator
    value: str | int | float | bool | None = None
    value_reference: str | None = None


@dataclass(frozen=True, slots=True)
class PlanBranch:
    """Continue to another step or a declared terminal when a condition matches."""

    condition: PlanCondition
    next_step: str


@dataclass(frozen=True, slots=True)
class ConditionalPlanStep:
    """One typed tool call with result-dependent routing."""

    step_id: str
    tool_name: str
    arguments: dict[str, object]
    branches: tuple[PlanBranch, ...]
    otherwise: str
    ocr_decision: OcrDecisionBatch | None = None


@dataclass(frozen=True, slots=True)
class ConditionalPlan:
    """A bounded graph of reusable tool calls proposed by the planner."""

    start_step: str
    steps: tuple[ConditionalPlanStep, ...]
    max_executions: int = 128
    ocr_strategy: str = "visual_required"
    ocr_bypass_reason: str | None = "no_text_target"
