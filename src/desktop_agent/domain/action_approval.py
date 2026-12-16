"""Pure approval decisions for effects proposed by an action planner."""

from dataclasses import dataclass
from enum import StrEnum


class ApprovalMode(StrEnum):
    ASK = "ask"
    ASSISTED = "assisted"
    AUTONOMOUS = "autonomous"


class ActionEffect(StrEnum):
    OBSERVE = "observe"
    NAVIGATION = "navigation"
    MEDIA_CONTROL = "media_control"
    ENTER_DATA = "enter_data"
    LOCAL_CHANGE = "local_change"
    DESTRUCTIVE_LOCAL = "destructive_local"
    EXTERNAL_COMMIT = "external_commit"
    FINANCIAL_OR_LEGAL = "financial_or_legal"
    SECURITY_OR_PRIVACY = "security_or_privacy"
    SYSTEM_CHANGE = "system_change"
    UNKNOWN = "unknown"


class ApprovalDecision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class ActionAssessment:
    """A model assessment combined with facts collected locally."""

    effects: frozenset[ActionEffect]
    explicitly_requested: bool = False


_AUTO_ALLOWED_EFFECTS = frozenset(
    {
        ActionEffect.OBSERVE,
        ActionEffect.NAVIGATION,
        ActionEffect.MEDIA_CONTROL,
    }
)


def decide_approval(mode: ApprovalMode, assessment: ActionAssessment) -> ApprovalDecision:
    """Apply the selected mode. Empty or unfamiliar assessments must not auto-approve."""
    effects = assessment.effects or frozenset({ActionEffect.UNKNOWN})
    if mode is ApprovalMode.AUTONOMOUS:
        return ApprovalDecision.ALLOW
    if effects == {ActionEffect.OBSERVE}:
        return ApprovalDecision.ALLOW
    if mode is ApprovalMode.ASK:
        return ApprovalDecision.ASK
    if effects <= _AUTO_ALLOWED_EFFECTS and (
        ActionEffect.MEDIA_CONTROL not in effects or assessment.explicitly_requested
    ):
        return ApprovalDecision.ALLOW
    return ApprovalDecision.ASK
