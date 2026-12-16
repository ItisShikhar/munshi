# Munshi implementation plan

## Product boundary

Windows-first desktop action assistant. Semantic-tree grounding is the default, with screenshot grounding as an automatic fallback for missing controls, low Decision-1 confidence, no match, or semantic planning errors. Screenshot-only remains an explicit setting. Munshi does not answer screen questions. Photoshop is the first reference flow. The application support matrix is expanded through observed behavior, not assumed universal support.

## Source layout

```text
src/desktop_agent/
  domain/                              # settings, interaction state, request values
    audio_device.py                    # selected microphone identity
  application/                         # settings and voice request use cases
    ports.py                           # repository, secret, capture, and provider interfaces
    screenshot_action_grounder.py      # image targets, scaling, and guarded navigation clicks
  agent/
    voice_state.py                     # ephemeral graph state
    voice_graph.py                     # LangGraph request orchestration
  infrastructure/
    json_settings_repository.py        # non-secret settings
    windows_credential_store.py        # secure Windows credential adapter
    voice_request_diagnostics.py       # local transcript, status, and event log
    providers/
      openrouter_capabilities.py       # image-input preflight
      openrouter_transcriber.py        # speech-to-text API
      langchain_vision_answerer.py     # multimodal LangChain call
  platform/windows/
    hotkey_listener.py                 # Left Ctrl activation
    activation_overlay.py              # click-through feedback
    audio_devices.py                   # available microphone inputs
    audio_level_monitor.py             # local-only input meter
    audio_capture.py                   # bounded microphone capture
    screen_capture.py                  # context-aware, all-display, and focused-window capture
  ui/
    settings_window.py                 # Settings and BYOK
    microphone_level_meter.py          # bounded microphone test control
    voice_request_controller.py        # UI lifecycle and background workers
    response_window.py                 # transcript and answer display
```

UI and agent modules do not call Windows APIs directly. Platform operations go through adapters. LangGraph holds request state only in memory and has no checkpointer in this flow.

## Delivery increments

1. **Repo foundation and settings shell:** package layout, dependency metadata, validated settings, architecture record, provider form, secure credential storage, explicit connection check. **Status: implemented in source; not verified.**
2. **Activation feedback:** double Left Ctrl listener, system sound, temporary colored halo, cancel gesture. **Status: implemented in source; not verified. Tray and debug timeline remain pending.**
3. **Voice and text actions:** bounded audio capture, OpenRouter transcription, action-only LangChain planning, local diagnostics, no-input reset. Text requests start at the same planner and skip microphone capture and transcription. **Status: implemented in source; target-machine verification pending.**
4. **Context-aware screen selection:** strengthen background app matching, use pointer-path lasso selection, inspect UI Automation before screenshots, and crop and annotate relevant regions.
5. **Desktop observation:** Bounded UI Automation snapshots of the foreground app and supported taskbar controls are implemented; broader app support and a tested support matrix remain open.
6. **Agent actions:** A multilingual LangChain tool planner chooses Guide, Click, or Clarify. In semantic-first mode it chooses the next action type and risk; Microsoft-Decision-1 selects the exact target from fresh UI Automation candidates. Any missing, low-confidence, or failed semantic result routes to the screenshot planner. Screenshot mode sends a bounded image for each connected display at every target decision. If neither path can ground a safe action, Munshi does nothing. Client-side policy permits navigation clicks only; data-changing actions remain blocked until approval UI is implemented. Every LangChain prompt, tool schema, and response is saved under local request diagnostics; submitted vision images are saved as referenced attachments.
7. **Ground and act:** Semantic targets use fresh bounded UI Automation controls. Decision-1 selects an exact control ID; the local app validates its freshness, uniqueness, enabled state, window identity, and action risk. Missing controls, no match, low confidence, or semantic model errors route to screenshot grounding. Screenshot targets use a selected display image and normalized box scaled to that display's bounds. A structured app reference may restore a matching window or launch its Start menu shortcut when the user asks Munshi to perform a task in that app. Paint falls back to its Start menu shortcut, then the fixed `mspaint.exe` alias when Windows resolves it, then its Start app catalog ID. After app activation, Munshi waits two seconds before the first screenshot. If focus changes while capturing or planning, Munshi saves the attempt and replans from fresh all-display images without forcing focus back to the target. Before input, Windows hit-testing must confirm that the target app or its owned popup is topmost at the exact click point; covered targets stop safely. After input, Munshi returns focus to the user's latest window if no new dialog became foreground. Invalid plans, focus changes during a capture or model call, loading decisions, and locally rejected targets may trigger up to three fresh-capture retries. Each target is bound to the named target window rectangle and selected display rectangle. Munshi rechecks both before pointer movement and immediately before input, then discards and replans up to two times if geometry or hit testing changed. After a direct click, Munshi captures the displays again, verifies the visible result, and may retry with a different fresh target up to three total clicks. Opening a dialog, picker, menu, panel, or tool is complete only when the requested surface itself is visible. It never reports success from the pre-action plan message. Diagnostics record screenshot-space and desktop-space target geometry and the Paint launch method. LangChain prompts, tool schemas, and model responses are preserved under each request's local diagnostics; images submitted to vision are saved as prompt attachments. Local policy applies confidence and risk checks. Munshi temporarily replaces the normal and hand system cursor shapes with the stripes cursor, moves the real pointer for hover and clicks, saves a hover screenshot, and restores the user cursor scheme when the request ends. Pointer drift updates the route origin only; it never alters screenshot-scaled target coordinates.
8. **Application reference flow:** Photoshop new-canvas guide and teach-along.
9. **Distribution:** PyInstaller build, clean-machine release checklist, GitHub Release workflow.

## Spec-driven workflow

For each increment:

1. Read the relevant PRD section and spec.
2. Implement only the behaviors covered by that spec.
3. Record unresolved behavior or platform dependencies in the spec.
4. Link changes to requirement IDs.
5. Update the spec before expanding scope.

## Decisions still open

- Verify PySide6 transparent, click-through overlay behavior on supported Windows versions.
- Confirm the Windows UI Automation binding and behavior against the initial supported application matrix.
- Verify Python Keyring selects the Windows Vault backend on supported Windows versions; retain the fail-closed check.
- Add voice-and-screen adapters for OpenAI and Anthropic, or keep that workflow OpenRouter-only.
- Define model capability metadata and model selection experience for providers other than OpenRouter.
- Select speech-to-text providers beyond OpenRouter and whether local transcription is needed.
- Select the first supported application matrix and evaluation scenarios.
- Validate PyInstaller and GitHub Release automation on a clean Windows runner.
- Measure visual-grounding confidence and ambiguity thresholds before enabling clicks.
- Verify pywinauto UIA coverage and native click behavior on the initial supported app matrix.

## Explicitly deferred

The current voice and text flows treat requests as actions, use semantic-first grounding with screenshot fallback, and do not answer screen questions. Prompt and response exchanges are saved in local diagnostics, with submitted vision images stored as attachments. Multi-step tasks capture fresh observations after each click. Native desktop behavior and target confidence still need validation on a normal interactive Windows session and across supported Windows versions.
