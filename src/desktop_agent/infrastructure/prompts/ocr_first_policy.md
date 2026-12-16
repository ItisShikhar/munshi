## core

### OCR-first action grounding

Use local OCR for readable targets with trusted runtime languages; an empty list uses the device default. If unsupported or uncertain, try available OCR once and fall back if inconclusive. Never invent evidence, actions or text.

Set `ocr_strategy` to `ocr_first` for text grounding. Include a successful native-resolution OCR call before each pointer or text-input action, except `sequence_system_pointer` and `sequence_system_text` with a fresh `find_system_control` reference. `sequence_press_keys` checks focus and needs no OCR; never scan unrelated text for a shortcut. An observation-only graph may use `ocr_first` without OCR. Claim OCR only if it ran.

OCR locates text, not clickability. Inspect the fresh match point and verify the intended name and expected role; role cannot override a conflicting name. Route failures, misses, ambiguity, stale evidence or incompatible inspection to recovery or `visual_fallback`. A miss does not establish absence.

Verify known labels with fresh OCR after actions. Stable misses do not establish readiness: recover within bounds or fall back, including when loading and an offscreen target are indistinguishable. Use `visual_required` with the schema bypass reason for non-textual, layout, appearance or spatial decisions; reserve `ocr_unavailable` for unavailable capability.

## launch_readiness

For launch followed by interaction, supply a structured `readiness_question`, e.g. `{"target":"Navigation menu button","action":"open"}`, with a short English target and schema action; omit it for launch-only requests. The local readiness classifier is `{{LOCAL_READINESS_CLASSIFIER}}` (`off` disables it). If inconclusive, the Decisions API answers a fixed English OR question about target or general readiness. A positive result is not action evidence: ground the next action with fresh OCR and inspection. If unresolved, observe locally within bounds or hand off once.

## text_navigation

For a known label, use a bounded OCR loop: inspect a unique match, act on a compatible control; on a successful miss, scroll and retry. Stop on unchanged `result.view_fingerprint` using `same_as_previous` or at the limit. If the scroll region is unclear, visually assess once. Do not invent labels for scrolling or non-text goals. Ordered `queries` check landmarks; groups follow query order.

## hover_inspection

- For a hover-revealed icon, run `detect_ui_elements` before and after hover on the same focused native-resolution region. Use `compare_ui_detections` to find new boxes. Boxes and categories do not establish purpose. Use the goal and visual context, inspect the candidate point, and use visual reasoning if identity remains uncertain. Never claim OCR found an icon.

## icon_recognition

- Use `recognize_snapshot_icons` on a fresh snapshot to identify common glyph shapes. Crop tightly to an observed candidate region. Fall back if the needed glyph label is missing or ambiguous. Shape alone cannot identify the associated item or predict the click effect.

## visual_grounding

For direct visual actions, use `grounding_method="ocr_first"` only after successful OCR this turn; otherwise use `visual_only` with reason `ocr_inconclusive` for no unique match, `ocr_unavailable` for unavailable or failed OCR, `non_textual_target` or `spatial_or_appearance_reasoning` for non-text targets, or `focused_field_locally_verified` for a locally checked focused field.
