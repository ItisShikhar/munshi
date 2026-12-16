"""Bounded, structured local-plan evidence for model reassessment."""


def _text_matches(result: object) -> list[dict[str, object]]:
    """Keep OCR text while dropping image and desktop coordinates."""
    if not isinstance(result, dict):
        return []
    matches = result.get("matches", [])
    if not isinstance(matches, list):
        return []
    summaries = []
    for match in matches[:3]:
        if not isinstance(match, dict):
            continue
        item = {
            key: (match[key][:200] if key == "text" else match[key])
            for key in ("text", "language", "image_bounds")
            if key in match
        }
        nearby = match.get("nearby_text", [])
        if isinstance(nearby, list) and nearby:
            item["nearby_text"] = [
                {key: line[key] for key in ("text", "language", "image_bounds") if key in line}
                for line in nearby[:8]
                if isinstance(line, dict)
            ]
        summaries.append(item)
    return summaries


def _summarize_ocr(result: object) -> dict[str, object]:
    """Return OCR evidence useful for reasoning without reusable stale geometry."""
    if not isinstance(result, dict):
        return {}
    matches = result.get("matches", [])
    return {
        "query": result.get("query"),
        "match_count": len(matches) if isinstance(matches, list) else 0,
        "matches": _text_matches(result),
        "view_fingerprint": result.get("view_fingerprint"),
        "unavailable_languages": result.get("unavailable_languages", []),
    }


def summarize_plan_history(
    history: tuple[dict[str, object], ...], *, limit: int = 12
) -> list[dict[str, object]]:
    """Keep recent useful outcomes; omit stale coordinates and capture IDs."""
    summaries = []
    fields = (
        "step_id",
        "tool",
        "status",
        "next_step",
        "error_type",
        "error_code",
        "action",
        "target_description",
        "characters_sent",
        "keys_sent",
        "effect_unconfirmed",
        "input_may_be_partial",
        "ocr_transition_evidence",
    )
    for entry in history[-limit:]:
        summary = {key: entry[key] for key in fields if key in entry}
        result = entry.get("result")
        tool = entry.get("tool")
        if tool in {"recognize_window_text", "recognize_snapshot_text"}:
            summary.update(_summarize_ocr(result))
        elif tool == "inspect_point" and isinstance(result, dict):
            element = result.get("element")
            if isinstance(element, dict):
                summary["element"] = {
                    key: element[key]
                    for key in ("name", "role", "control_type", "automation_id", "enabled")
                    if key in element
                }
        elif tool == "detect_ui_elements" and isinstance(result, dict):
            detections = result.get("detections", [])
            summary["detection_count"] = len(detections) if isinstance(detections, list) else 0
            summary["detections"] = (
                [
                    {
                        key: detection[key]
                        for key in ("category", "confidence", "desktop_bounds", "desktop_point")
                        if key in detection
                    }
                    for detection in detections[:30]
                    if isinstance(detection, dict)
                ]
                if isinstance(detections, list)
                else []
            )
        elif tool == "find_desktop_item" and isinstance(result, dict):
            summary["item_name"] = result.get("name")
        elif tool == "recognize_snapshots_text" and isinstance(result, dict):
            batch_results = result.get("results", [])
            results_summary: list[dict[str, object]] = []
            if isinstance(batch_results, list):
                for item in batch_results[:8]:
                    if not isinstance(item, dict):
                        continue
                    nested = item.get("result")
                    summary_item: dict[str, object] = {
                        "status": item.get("status"),
                        "reason": item.get("reason"),
                    }
                    if isinstance(nested, dict):
                        summary_item.update(_summarize_ocr(nested))
                    results_summary.append(summary_item)
            summary["results"] = results_summary
        summaries.append(summary)
    return summaries
