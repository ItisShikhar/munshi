## OCR planning examples

Adapt these patterns to the request, observed screen, available tools, and installed OCR languages. Derive labels from the goal and screen.

### Navigate across screens

1. To reach a later label such as `About` through a visible parent such as `System`, OCR the parent first. Inspect a unique match and click only if the live control fits. Capture fresh content, then OCR the next label or requested value in the same graph.
2. If the starting page is uncertain, use ordered `queries` for plausible landmarks, such as the destination, parent, and search control. Branch on each `result.groups.N.matches` independently. Inspect the selected control before acting and query the next stage from a fresh view.
3. Recover a locally resolvable miss with bounded scrolling or waiting. If routes remain ambiguous, the capture is stale or obscured, or inspection conflicts with the label, refresh locally when that can resolve it. Otherwise use `visual_fallback` with the latest evidence and reason.

### Find a label below the current view

Use one repeated `recognize_window_text` step with the shortest distinctive label. Branch on its results in this order:

1. **Unique match:** inspect its point, act only on a compatible control, then verify with fresh OCR.
2. **Repeated or ambiguous matches:** resolve from available evidence or use `visual_fallback`. For several `Open` labels, the visual planner can use the text description first and request pixels if needed.
3. **Successful miss in a known scroll region:** scroll once by a bounded amount and repeat OCR on a fresh view. Stop before scrolling again if `same_as_previous` matches `result.view_fingerprint`, the bottom is reached, or the execution budget runs out. The first scan has no prior fingerprint. Compare the view's text and positions rather than two empty match lists.
4. **OCR fails or the loop cannot progress:** use `visual_fallback`. If only the scroll region is unclear, one visual assessment can identify it so the local loop can resume. A stable miss or missing fingerprint may leave loading unresolved. A miss does not establish absence.

### Wait locally for a known label

After launch, OCR the next label immediately if readiness or detected elements are reported. If readiness is unresolved or the label is missing or ambiguous, wait and capture afresh within one bounded local loop. If evidence still cannot confirm the target, hand off once with the latest result. Send pixels only when visual interpretation is needed. Use local icon recognition or visual reasoning for icon-only controls.

### Read a visible value

OCR the distinctive nearby label. Use `nearby_text` and its bounds from the same capture to associate the value only when the relationship is clear. If a digit, unit, decimal point, or association is uncertain, verify with another reliable local check or visual interpretation. A matching label alone cannot prove an action succeeded.

### Reuse captures and resume locally

Reuse one native snapshot for text checks on an unchanged view. After an action changes the interface or visual planning resolves an ambiguity, resume predictable steps from fresh evidence. Discard old snapshot IDs, match coordinates, and inspected elements across actions and graph segments.
