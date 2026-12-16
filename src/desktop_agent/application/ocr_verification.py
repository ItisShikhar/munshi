"""Try final verification with fresh, bounded OCR evidence from a local graph."""

import re

from desktop_agent.application.conditional_plan_executor import ConditionalPlanResult
from desktop_agent.application.errors import UserInterruptedPointerMove
from desktop_agent.application.ports import DesktopActionPlanner, VoiceRequestDiagnostics
from desktop_agent.domain.desktop_action import RequestPlan, VerificationArtifact
from desktop_agent.domain.screen_capture import OcrLine


def verify_local_ocr(
    result: ConditionalPlanResult,
    plan: RequestPlan,
    planner: DesktopActionPlanner,
    diagnostics: VoiceRequestDiagnostics,
    *,
    transcript: str,
    api_key: str,
    request_id: str,
) -> str | None:
    """Let the caller continue with vision when text evidence cannot confirm the goal."""
    if result.disposition != "verify_ocr":
        return None

    def record(status: str, **details: object) -> None:
        diagnostics.record_event(
            request_id,
            "ocr_verification_outcome",
            status=status,
            verification_artifact=plan.verification_artifact,
            **details,
        )

    if (
        plan.verification_artifact == VerificationArtifact.SCREENSHOT
        or plan.playback_is_complete_goal
    ):
        record("skipped", reason="visual_evidence_required")
        return None

    last_result = result.last_result or {}
    payload = last_result.get("result")
    if (
        last_result.get("status") != "ok"
        or not isinstance(payload, dict)
        or not payload.get("window_id")
    ):
        record("skipped", reason="window_ocr_unavailable")
        return None

    goal = plan.target_description or transcript
    lines = _verification_lines(payload, result.ocr_lines, goal=f"{goal} {transcript}")
    if not lines:
        record("skipped", reason="no_ocr_lines")
        return None

    last_action = next(
        (
            entry["target_description"]
            for entry in reversed(result.history)
            if entry.get("status") == "ok" and isinstance(entry.get("target_description"), str)
        ),
        None,
    )
    try:
        summary = planner.verify_ocr_text(
            transcript,
            goal,
            plan.application_reference,
            {"last_action": last_action, "lines": lines},
            api_key,
        )
    except UserInterruptedPointerMove:
        raise
    except Exception as exc:
        record("failed", exception_type=type(exc).__name__)
        return None
    record("confirmed" if summary else "inconclusive", line_count=len(lines))
    return summary


def _verification_lines(
    payload: dict[str, object],
    full_lines: tuple[OcrLine, ...],
    *,
    goal: str,
) -> list[dict[str, object]]:
    matches = payload.get("matches")
    if not isinstance(matches, list):
        matches = []
    anchors = [line for line in matches[:12] if isinstance(line, dict)]
    nearby = [
        line
        for anchor in anchors
        for line in anchor.get("nearby_text", ())[:8]
        if isinstance(line, dict)
    ]
    goal_terms = set(re.findall(r"[^\W_]{2,}", goal.casefold()))
    screen_lines = [
        {"text": line.text, "image_bounds": line.bounds}
        for line in sorted(
            full_lines,
            key=lambda line: (
                -len(goal_terms.intersection(re.findall(r"[^\W_]{2,}", line.text.casefold()))),
                line.bounds[1],
                line.bounds[0],
            ),
        )
    ]
    # Reserve room for evidence outside the planner's chosen label neighborhoods.
    selected_keys = {
        (str(line.get("text", "")).strip()[:160], tuple(line["image_bounds"]))
        for line in anchors + nearby
        if isinstance(line.get("image_bounds"), (list, tuple))
    }
    wider = [
        line
        for line in screen_lines
        if (line["text"].strip()[:160], line["image_bounds"]) not in selected_keys
    ]
    lines = []
    seen = set()
    for line in anchors + wider[:8] + nearby + screen_lines:
        content = line.get("text")
        bounds = line.get("image_bounds")
        if (
            not isinstance(content, str)
            or not isinstance(bounds, (list, tuple))
            or len(bounds) != 4
            or any(type(coordinate) is not int for coordinate in bounds)
        ):
            continue
        content = content.strip()[:160]
        position = tuple(bounds)
        key = (content, position)
        if not content or key in seen:
            continue
        lines.append({"text": content, "bounds": position})
        seen.add(key)
        if len(lines) == 24:
            break
    return lines
