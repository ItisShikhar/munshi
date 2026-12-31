# To-do

## Next release

- [ ] Train the multilingual intent model on more Hinglish, slang, spelling variants, and negations, then benchmark against fresh held-out examples across all six UI languages before relying on it for actions.

- [ ] Show a thumbnail of the selected screen area in the prompt box before sending.
- [ ] Add a Select screen area action to the floating quick input bar.
- [ ] Replace the conversation delete text button with an archive icon that moves the conversation to an archive, and show an Archived folder in the sidebar with the archived conversations.

## Post-launch

- [ ] Audit token usage per request and model call. Identify repeated tool schemas, conversation history, and screen evidence. Reduce avoidable tokens and verify task success on representative runs.

## General-purpose agent architecture

### Shared tool registry

- [x] Unify visual loading waits with the local change-wait mechanism, retaining model assessment for ambiguous readiness.
- [x] Pass interruption handling consistently to app-launch UI-TAG probes across execution routes.
- [x] Reuse the immediately preceding window inspection snapshot for local-plan OCR, with geometry fallback.
- [ ] Verify snapshot reuse and freshness across visual planner calls and independent local observations.
- [x] Share text authorization, existing-value checks, and window identity checks between visual and sequence input paths.
- [ ] Complete the input audit for every keyboard and search-submission route, including focus changes during dispatch and live UI Automation failure.
- [x] Register typed observation, window, pointer, keyboard, OCR, and snapshot tools.
- [x] Share the registry between request planning and the visual action flow.
- [x] Expose task-relevant tool groups to reduce repeated schema tokens.
- [x] Audit the text and visual paths for duplicated tool implementations and inconsistent results.
- [x] Describe tool inputs, outputs, effects, adapter support, and prerequisites in planner metadata.
- [x] Expose read-only display and region capture to both planning and local sequences.
- [ ] Test model-selected actions across multiple unrelated live applications.

### Composable plans and loops

- [x] Let planners propose typed local sequences with result references and conditions.
- [x] Execute bounded loops and fall back when the plan cannot proceed.
- [x] Test a simulated hover, capture, OCR, inspect, and double-click sequence.
- [x] Expose plan execution limits in settings and record when a limit stops a local plan.
- [x] Review local-plan tool availability and document intentional exclusions.
- [x] Check interruption between steps and during local waits and loops.
- [ ] Add cancellation for long-running native calls that cannot currently be interrupted.
- [x] Return bounded structured results and failure codes for model reassessment.
- [ ] Test model-authored sequences and loops against real applications, including unexpected dialogs.
- [ ] Review whether verified local observations can complete more tasks without a visual call.
- [x] Return local-plan validation errors to the model for correction before visual fallback.
- [x] Build provider strict schemas with tool-specific plan arguments and typed result references.
- [ ] Re-evaluate provider strict schema enforcement after testing model and endpoint support.
- [x] Retain local graph validation for cross-step references, conditions, and tool policy.
- [ ] Replay strict tool calls against every model/provider preset and record unsupported routes.

### Model and capability selection

- [ ] Let the planner choose local APIs, OCR, UI Automation, or vision based on the request and evidence.
- [ ] Distinguish requests for a value from requests to show the user where to find it.
- [ ] Measure latency, cost, accuracy, and fallback rates for each route.
- [ ] Test specialized grounding models before adding them to the default route.
- [x] Keep platform-specific APIs behind shared interfaces and verify unavailable-capability fallback.

### Request state and observations

- [ ] Show an “Indexing apps” spinner in the Munshi window while the initial app catalog builds at startup. Hide it when the scan finishes.
- [x] Keep native snapshots request-scoped and share them across supported tools.
- [ ] Resolve references such as "this here" in any request language, including Hindi, with a decision-model answer grounded in the pointer's window and screenshot before planning.
- [ ] Maintain structured state for the goal, target application, observations, actions, and failures.
- [ ] Track uncertainty and expected results separately from confirmed facts.
- [ ] Limit the context sent to each model call while retaining evidence needed for the next decision.
- [ ] Revalidate stale observations after user input, interface changes, window movement, or DPI changes.
- [ ] Test state and snapshot lifetime across planning, execution, fallback, cancellation, and shutdown.

### Action outcomes and verification

- [ ] Record requested action, input dispatch, expected effect, observed effect, and goal status separately.
- [ ] Use local APIs or control state when they can confirm the result reliably.
- [ ] Verify that Windows launch readiness uses UI Automation events first and that MobileNet runs only when UIA cannot confirm readiness. Check launch traces for both paths.
- [ ] Use visual verification when local evidence is missing or ambiguous.
- [ ] Return unexpected or partial outcomes to the model before selecting another action.
- [ ] Do not report success from an accepted input event alone.
- [ ] If the planner returns `finish_guidance` but the target window becomes invisible after the confirming screenshot, preserve that evidence and show a localized prompt asking whether to restart `<application>` or leave it unchanged; do not restart automatically.
- [ ] Test failed clicks, delayed content, partial input, and misleading interface states.

### User autonomy

- [ ] Implement Ask, Assisted, and Autonomous modes after action coverage is complete.
- [ ] Apply the selected mode consistently to every action path and tool sequence.
- [ ] Let the user review sensitive effects in Assisted mode and control approvals in settings.
- [ ] Test approvals, denial, cancellation, and interruption without executing unapproved actions.
- [ ] Keep approval wiring deferred during development until the user requests it.

### End-to-end evaluation

- [ ] Build repeatable tasks for Settings, Calculator, Paint, browsers, and media apps.
- [ ] Include changed layouts, obscured windows, slow loading, multiple monitors, and user interruption.
- [ ] Record verified outcomes, incorrect actions, retries, model calls, tool calls, latency, and cost.
- [ ] Compare local, OCR, UI Automation, and vision routes on the same tasks.
- [ ] Report results and failure categories without exposing private screenshot or credential data.
- [ ] Use evaluation results to improve shared behavior instead of adding app-specific workflows.

## Local OCR for navigation

### Local UI element detection

- [ ] Revisit the planner response for app launch: consider replacing its startup wait hint with a bounded retry count for local UI-TAG and OCR checks, and validate the chosen limits in the executor.
- [x] Benchmark Carwin, OmniParser, and UI-TAG on saved Spotify, Apple Music, and Windows Settings captures.
- [x] Export UI-TAG to ONNX and add it as an optional generic snapshot-detection tool backed by the shared registry.
- [x] Support focused screen-coordinate regions and return category, confidence, and desktop bounds without sending pixels to a vision model.
- [x] Prefer ONNX CUDA when available, fall back to CPU on initialization or inference failure, and report the selected provider and fallback reason.
- [ ] Add GPU runtime selection to the Windows installer when release packaging is implemented; bundle compatible dependencies and retain CPU fallback.
- [ ] Benchmark the detector on live hover-only controls, including Apple Music's revealed Play control, and record misses and false positives.
- [ ] Verify candidate detections through fresh local point inspection before allowing a pointer action.
- [ ] Measure cold and warm detection latency, process memory, installer growth, and fallback rate in live diagnostics.

### Model-authored hybrid routes

- [x] Require the text request planner to choose hybrid, visual, or clarification explicitly; require a valid local graph for hybrid and record the effective route after validation.
- [x] Give the visual planner the same hybrid, visual, and clarification policy through its typed tool choices, and record the selected strategy without adding a separate model call.
- [x] Let the planner author general bounded graphs from the request, trusted OS/runtime facts, and available tool schemas, without application-specific navigation rules.
- [x] Prefer one planned hybrid graph for predictable intermediate launch, wait, OCR, branch, inspect, and action steps instead of separate planning calls for each step.
- [x] Support model-authored OCR match, miss, duplicate, error, and local-hit-test branches, with visual fallback when local evidence cannot resolve the next step.
- [x] Keep graph execution bounded, interruptible, and subject to fresh target and geometry validation before pointer actions.
- [x] Pass the configured graph and planner output limits to the model so it can keep plans within the actual response budget.
- [ ] Replay model-authored graphs in unrelated applications, including app launch, unique and duplicate matches, OCR misses, delayed UI, and user-driven window movement.
- [ ] Compare graph route latency and model-call count against the current step-by-step planning route.

- [ ] Benchmark Windows OCR and RapidOCR on saved app screenshots before selecting a backend.
- [ ] Measure cold and warm latency, accuracy, bounding boxes, language support, and packaged size.
- [ ] Test small text, dark themes, multiple displays, and rotated displays and ui elems like Apple Play Btn.
- [x] Define a shared OCR tool with a Windows adapter and explicit language availability.
- [ ] Investigate Apple Vision on macOS and suitable local OCR engines on Linux.
- [x] Expose OCR as a typed local observation tool with text, bounds, capture identity, and timing.
- [ ] Keep OCR text local unless the planner needs it, and apply diagnostic privacy settings.
- [x] Let the planner choose OCR when text can advance the request, with visual fallback.
- [ ] Treat a text match as a location, not proof that a control is clickable.
- [ ] Validate the target with a fresh local hit test or other evidence before input.
- [ ] Detect duplicate or ambiguous matches and request more context or visual fallback.
- [ ] Capture fresh content after each scroll or click and track window identity and geometry.
- [ ] Map OCR bounds through image scaling and current window and display coordinates.
- [ ] Reassess targets after window movement, resizing, DPI changes, occlusion, or focus changes.
- [ ] Treat an OCR miss as uncertain. Handle small, blurred, animated, and obscured text.
- [x] Add bounded loops to the conditional executor for reusable tool sequences.
- [ ] Stop when the target is found, the view stops changing, the end is reached, or a limit applies.
- [ ] Expose applicable loop limits in settings and support cancellation and user interruption.
- [ ] Return to visual planning when OCR, hit testing, window capture, or a loop cannot resolve the task.
- [ ] Verify the intended result after input before reporting success.
- [ ] Test text in multiple languages, including the case where the request and UI use different languages.
- [ ] Consider a separate local system-information tool for requests that ask for a value without navigation.

## Shared native snapshots

- [x] Capture native pixels once and identify each snapshot within the request.
- [x] Record capture time, source identity, dimensions, desktop bounds, and DPI when available.
- [x] Share native snapshots with OCR and create model images lazily from copies.
- [x] Keep resized and encoded images separate from native OCR inputs.
- [x] Invalidate snapshots after actions that can change the interface.
- [x] Validate window identity, bounds, and DPI before using stored coordinates.
- [x] Support separate monitor snapshots with a timestamp for the shared desktop capture.
- [x] Run independent OCR tasks concurrently and benchmark one and two workers.
- [x] Release native pixels on invalidation and request completion; bound memory use.
- [x] Keep snapshots local unless a model-image tool is requested.
- [x] Test geometry, stale snapshots, cleanup, multiple monitors, and concurrent OCR.
- [ ] Test shared snapshots in a complete live model-driven request, including user changes during planning.

## Local capabilities before visual automation

### Additional system capabilities

- [x] Add SMTC play, pause, skip, and seek for an identified session; report command acceptance and subsequent observed state separately.
- [ ] Validate direct SMTC commands and seek units against real player sessions, including unavailable and ambiguous sessions.
- [ ] Verify window listing, activation, move, resize, and launch across foreground, background, minimized, cloaked, moved, resized, and closed windows in live applications.
- [x] Route visual window activation, local-plan activation, launch of existing windows, and recovery through the configured activator when available.
- [ ] Complete the window lifecycle audit across app resolution, launch, activation, recovery, and restoration; preserve user-driven changes.
- [ ] Make recovery confirm activation succeeded before declaring a target reacquired; retry failed activation and verify the target surface before dispatching input.
- [ ] Separate recovery attempts from relaunch attempts; detect exited processes, apply the configured retry budget consistently, and report exhaustion without silently stopping early.
- [ ] Unify recovery for tracked and untracked surfaces across teaching and normal modes, preserving target identity while revalidating current visibility, bounds, and app state.
- [ ] Handle user interaction during automation independently: detect focus, minimize, close, move, and resize changes; revalidate or recover the target within configured limits, then report clearly if recovery is exhausted.
- [ ] Test concurrent SMTC and process audio evidence with Spotify and a separate background video, including silent, muted, and buffering states.
- [ ] Validate SMTC service failure and recovery, process association, audio evidence timing, and visual fallback in live end-to-end media requests.
- [ ] Support reliable association of audio sessions with application child processes and multiple audio devices; treat ambiguous associations as inconclusive.
- [ ] Add optional per-app audio volume and mute controls for explicitly requested actions.
- [ ] Investigate listing and switching output devices, including platform support and user intent.
- [ ] Add virtual desktop awareness for window selection; respect the user's workspace when considering moves.
- [ ] Evaluate targeted UI Automation Invoke and Value patterns with fresh identity checks and observed outcomes.
- [ ] Add clipboard read and write tools with explicit request context and privacy-conscious diagnostics.
- [ ] Investigate Windows Search and Explorer selection tools for local file lookup and contextual file requests.
- [ ] Investigate URI-based app navigation through a typed tool with safe argument handling and fallback.
- [ ] Evaluate idle, lock, and session-state checks for actions that require an interactive desktop.
- [ ] Evaluate display and DPI topology coverage for mixed-scale monitors and window moves.
- [ ] Investigate power management and notification observation when requested by a task.
- [ ] Offer composable media action and verification tools with separate command and outcome results.

- [x] Expose desktop icon lookup in the request planner with typed arguments and clear limits.
- [x] Use the Windows Shell to locate an explicitly requested desktop icon, with visual fallback when unavailable or ambiguous.
- [x] Check whether the icon is covered before moving the pointer when the desktop is already visible.
- [x] Minimize only windows covering a locally identified icon and point to it before reporting success.
- [ ] Verify the covered-icon flow on a live multi-monitor desktop, including interruptions and windows changed by the user.
- [ ] Make the general Show Desktop visual fallback reliable and avoid restoring windows over a located result.
- [x] Log each local-plan tool's duration and outcome, whether the plan completed or fell back, and total request elapsed time.
- [ ] Summarize local-plan completion and visual-fallback rates across requests, with route-level latency metrics.
- [ ] Extend the capability registry to other tasks after verifying each local API and its fallback.

## Shell tool

- [ ] Design and expose a shell execution tool with explicit command, working directory, timeout, output limits, and platform handling.
- [ ] Connect shell execution to the planned approval modes and document its effects.
- [ ] Record commands, results, failures, and timing without recording credentials; handle cancellation and long-running processes.
- [ ] Verify Windows and future platform behavior before enabling the tool for users.

## Other operating systems

- [ ] Create a macOS first-run setup and launcher, including dependency installation and guidance for screen recording, accessibility, and input permissions. Test setup and end-to-end operation on macOS after the required platform adapters are implemented.

- [ ] Add macOS platform adapters for the shared desktop tools, including capture, window discovery and control, pointer and keyboard input, and application discovery.
- [ ] Add Linux platform adapters for the shared desktop tools, including capture, window discovery and control, pointer and keyboard input, and application discovery.
- [ ] Keep platform-specific implementations behind the shared typed tool registry and verify each adapter on its target OS.

## Action approval modes

Deferred to avoid interrupting development. The policy in `src/desktop_agent/domain/action_approval.py` is not connected to live actions. See [the action approval specification](docs/specs/008-action-approval.md).

- [ ] Add structured, multiple-effect assessments to action proposals and combine them with available local evidence.
- [ ] Add settings for Ask, Assisted, and Autonomous modes after all action paths are covered.
- [ ] Build a localized approval dialog on the UI thread with action, target, effects, and relevant content.
- [ ] Apply approval consistently to pointer actions, typing, search submission, application launch, activation fallbacks, and Task View.
- [ ] Scope each approval to one action and revalidate the target, geometry, focus, and relevant content before execution.
- [ ] Handle denial, dialog dismissal, cancellation, and shutdown without executing the action.
- [ ] Define how the selected approval mode handles closing windows and ending processes.
- [ ] Record approval decisions without exposing secrets.
- [ ] Verify each mode and all action paths, including changing targets and uncertain effects, before exposing the setting.
## OpenAI Responses experiment

- [x] Add an opt-in WebSocket transport with one connection per desktop request, bounded receives, continuation, and connection cleanup.
- [x] Expose typed read-only registry tools to OpenAI programs and return their results through the provider adapter.
- [ ] Compare HTTP, WebSocket, and programmatic observations on live runs. Measure API rounds, cache reads, tokens, latency, and task success.
