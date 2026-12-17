# Spec 007: Context-aware screen selection

**Status:** Broad screen Ask is deferred. A separate, single-window screenshot fallback is specified in Spec 002 for UIA target grounding only.
**Related PRD:** Sections 6, 7, 9, 10, 12, 13, and 14

## User outcome

Munshi sends the model a small, relevant view of the desktop, even when the relevant app is on a secondary monitor. The user can point out a specific region without Munshi treating the primary display as the only source of context.

## Requirements

- **CTX-001** Munshi chooses screen context with a deterministic local policy. The policy uses the user request and local desktop metadata. It does not make an extra LLM call to decide which image to capture.
- **CTX-002** Target priority is: an explicit user-marked region; a visible app window matching an app named in the request; the window or display under the pointer for requests such as “this” or “here”; then the foreground app window.
- **CTX-003** An app named in the request can be selected from any connected display. The foreground window does not override a clear app reference.
- **CTX-004** A broad question such as “what's on my screen?” captures every connected display as a separately labeled image, regardless of pointer location.
- **CTX-005** If two or more targets remain plausible and the request does not name them clearly, Munshi asks a short clarification before capturing or sending screen content.
- **CTX-006** If the request explicitly compares multiple apps, Munshi may send up to two separately labeled app-window images in one vision call. If more than two app targets are needed, it asks the user to narrow the request. A broad screen question sends one bounded image per connected display.
- **CTX-007** A user-marked region is cropped with nearby context and marked visibly in the image. Munshi records the pointer path only in memory during an active voice request. It does not infer a region from ordinary pointer movement unless the request refers to a local target and a closed lasso gesture is detected.
- **CTX-008** A dedicated screen-selection surface must not pass its drawing gesture through to the app underneath it. The exact gesture and visual feedback must be usability-reviewed before release.
- **CTX-009** Munshi inspects a compact UI Automation summary before using an image when the task asks about controls or text. It uses the screenshot when the semantic information is missing or visual layout matters.
- **CTX-010** Munshi prefers a window or region crop over a full-display image. Standard-resolution captures use a 1280-pixel long-edge cap; captures whose source long edge exceeds 1920 pixels use a 1920-pixel cap. Aspect ratio is preserved. WebP is preferred with JPEG fallback. Diagnostics record dimensions, MIME type, and encoded byte count for later tuning.
- **CTX-011** Munshi sends one image for a single-window question, up to two images for an explicit app comparison, and one image per connected display for a broad screen question. It does not compose all monitors into a panorama.
- **CTX-012** The screenshot stored for diagnostics is the exact image or labeled image set sent to the model. When diagnostics are enabled, captured audio, transcript and answer are saved as separate local files. API keys are excluded from diagnostic files, and transcript/answer content is excluded from the event log.

## Acceptance criteria

- With Photoshop visible on an external monitor, asking “How do I open an image in Photoshop?” selects the Photoshop window even when the pointer is on the laptop display.
- Asking “What is on my screen?” captures the laptop and external displays even when the pointer is on only one of them.
- Asking “How do I change this?” while marking a closed region sends a crop with the selected region visibly outlined and enough surrounding controls to interpret it.
- A named target on a secondary monitor is not dropped because the pointer is elsewhere.
- A request with no reliable target asks for clarification instead of silently sending every display.
- A normal request makes no additional LLM call for target selection.
- A large display capture is cropped or resized to the configured bound while visible text remains readable in the supported evaluation set.
- The diagnostics artifact matches the image payload used by the vision call.
- Ordinary pointer movement and hovering do not create a region selection.

## Proposed graph flow

```text
activate
  ↓
transcribe audio
  ↓
select target locally from transcript and connected-window metadata
  ↓
capture each display for a broad screen question, or a matching app window
  ↓
save the exact image payloads and call the vision model once
```

For voice, screenshot selection happens after transcription. For typed input, it uses the queued request directly. In both cases, the app reference can influence the choice without another model-routing call. Desktop metadata and window matching stay local.

## Module boundaries

- `src/desktop_agent/domain/screen_context.py`: typed targets, windows, regions, and capture plans.
- `src/desktop_agent/application/screen_context_policy.py`: deterministic selection policy.
- `src/desktop_agent/platform/windows/desktop_context.py`: visible windows, pointer position, and monitor geometry.
- `src/desktop_agent/platform/windows/screen_capture.py`: selected window, display, or region capture and bounded encoding.
- `src/desktop_agent/agent/voice_graph.py`: parallel local context collection and transcription, then target selection and capture.
- `src/desktop_agent/infrastructure/providers/langchain_vision_answerer.py`: one or a small bounded set of labeled images.

## Decisions before implementation

- Choose and usability-review the exact lasso gesture. A candidate is a closed cursor loop during listening when the spoken request includes a local reference such as “this”.
- Define how Munshi asks and receives a screen/window clarification in the current response UI.
- Measure readability and provider image usage on common Windows UI examples to tune both resolution bounds and WebP quality.
