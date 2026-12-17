# Spec 006: Voice and text action requests

**Status:** Action-only flow implemented in source; target-machine verification pending  
**Related PRD:** Sections 5, 6, 7, 9, 10, 12, and 13

## User outcome

The user can speak after activation or queue a text request in Settings. Munshi interprets either input as a possible desktop action. Voice input uses transcription; text input skips the microphone and transcription. Munshi does not answer general questions about the screen.

## Requirements

- **VOICE-001** Voice capture starts only after the user activates Munshi.
- **VOICE-002** Munshi verifies secure key availability and the configured OpenRouter model before opening the microphone.
- **VOICE-003** Voice transcription can use OpenAI or OpenRouter independently of the planner. Live models stream partial text; when live transcription fails, the same platform's recorded-audio model is used as a fallback.
- **VOICE-004** When the app is open, the user finishes recording manually. From the tray, capture finishes after four seconds of silence, or after five seconds without any speech.
- **VOICE-005** Double-tapping Left Ctrl during recording finishes and sends it; another double-tap cancels the active request.
- **VOICE-006** Munshi shows listening and processing states. Microphone capture and network processing run outside the Qt UI thread.
- **VOICE-007** A second double-tap during provider preflight cancels the pending request before the microphone opens.
- **TEXT-001** Settings accepts a bounded text request, queues it locally, and submits it on the next activation. The user must return focus to the target app before activation.
- **TEXT-002** A queued text request starts at the LangGraph planner and skips microphone capture and speech transcription. The queue can be cancelled before activation.
- **ACTION-001** Voice and text use the same planner. The planner may select Guide (point to one visible control), Click (perform a direct navigation action and verify its visible result), or Clarify (ask a short question to resolve genuine ambiguity).
- **ACTION-002** Question-shaped how-to requests are interpreted as Guide actions when one next visible control can be identified. Munshi must not answer with general instructions or tell the user to finish the task manually.
- **ACTION-003** If planning, target selection, or local policy cannot safely produce an action, Munshi performs no desktop action. It may ask one clarifying question when that could resolve ambiguity; otherwise it may show “No action was taken.”
- **ACTION-004** The planner has no screen-answer Ask tool. Screenshot grounding captures each connected display separately. Semantic-tree mode may use one active-window screenshot if UI Automation cannot ground a guided target. A bounded clarification tool is allowed for genuine ambiguity.
- **ACTION-005** A screenshot-grounded Click captures all connected displays after each click. Munshi may retry only with a newly grounded, distinct navigation target, up to three total clicks. It reports completion only when a fresh screenshot provides visible evidence; otherwise it reports an unconfirmed result.
- **ACTION-006** A guided request may launch a Windows app, click a visible focused search field, and type one exact phrase copied from the user request. The phrase is limited to 120 printable characters. Short phrases are paced within 0.5 seconds; longer phrases within approximately 3 seconds. Munshi checks that the target app remains foreground before typing and captures a fresh screenshot after typing.
- **ACTION-007** A user-requested local media playback action may be clicked once. Munshi reports success only after a fresh screenshot shows active playback. If it cannot verify playback, it stops without repeating the click. Purchases, subscriptions, and other external commits remain blocked.
- **AUDIO-001** Settings lists available microphone inputs and lets the user choose one or use the Windows default.
- **AUDIO-002** Munshi persists the selected microphone identity and uses it for capture. If that device is missing, Munshi reports the problem and does not silently switch to another input.
- **AUDIO-003** Settings provides an explicit, bounded input-level test with in-memory playback. It does not save or transmit test audio.
- **DIAG-001** Local request diagnostics are off by default and can be enabled in Privacy settings for new requests. When enabled, the `diagnostics` folder alongside the local conversation database can contain captured voice recordings, transcripts, model requests and responses, screenshots, and event logs. Disabling recording stops further writes but does not delete existing files. Live activity remains in memory. The LangGraph run has no checkpointer and tracing is disabled.
- **STATE-001** A no-speech result, cancellation, credential error, or provider failure returns the controller to idle after a short cooldown.
- **STATE-002** A second activation during preflight cancels before microphone capture. During recording it finishes and submits the audio; during processing it requests cancellation. A new request can start after processing and cooldown complete.

## Acceptance criteria

- A configured OpenRouter key allows the microphone flow to reach Listening before audio is sent.
- Voice requests send audio to transcription, then pass the transcript to the action-only planner.
- Typed requests skip microphone capture and transcription, then use the same action-only planner.
- Multilingual requests can select Guide, Click, or Clarify without fixed English phrase matching.
- **Open the Start menu**, **How do I open Calculator?**, and **How can I change my wallpaper?** are interpreted as action requests. If a safe next target cannot be grounded, Munshi performs no action.
- Guide shows the cursor at each fresh UI Automation target, clicks one allowed navigation control, and observes the UI again before planning the next bounded step.
- “Open Apple Music and play Umbrella” uses a guided multi-step plan. It launches the matching installed Windows app, targets its search field from a fresh screenshot, types only the user-provided title at a controlled pace, then grounds a playback click from another screenshot. It confirms active playback from a later screenshot.
- Click captures a fresh screenshot after acting. It may retry up to three total clicks only when the goal is visibly incomplete and the planner selects a different safe target. It stops on a repeated target and never treats its pre-action success message as proof.
- Screen questions are not answered. Screenshot-grounded actions capture each connected display as a separate target-grounding image. The graph contains no Ask or screen-answer branch.
- No audio or API key is written to settings or diagnostics. Transcript and status are saved as UTF-8 text; event logs contain metadata only.
- A no-speech result or provider failure does not leave Munshi stuck in Listening or Processing.
- The microphone test does not create an audio recording, write audio to disk, or call a provider.

## Module boundaries

- `src/desktop_agent/platform/windows/audio_capture.py`: bounded microphone capture and local silence detection.
- `src/desktop_agent/infrastructure/providers/openrouter_transcriber.py`: OpenRouter transcription API.
- `src/desktop_agent/infrastructure/providers/langchain_action_planner.py`: LangChain action tools and bounded UIA target selection.
- `src/desktop_agent/agent/voice_state.py` and `voice_graph.py`: ephemeral LangGraph state and action-only flow.
- `src/desktop_agent/application/voice_request_service.py`: settings, key access, and graph invocation.
- `src/desktop_agent/ui/voice_request_controller.py`: UI lifecycle and background workers.
- `src/desktop_agent/infrastructure/voice_request_diagnostics.py`: local transcript, response status, and metadata events.
- `src/desktop_agent/ui/response_window.py`: response, diagnostics-folder shortcut, and copy-path action.
