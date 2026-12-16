# ADR-001: Python desktop stack and module boundaries

**Status:** Accepted for the first Windows development increment  
**Date:** 2026-11-14

## Context

Munshi needs a native desktop settings surface, validated non-secret preferences, secure user-owned API keys, provider calls, and eventually a stateful agent workflow. The first implementation must stay small while leaving operating-system integrations replaceable.

## Decision

- Use Python 3.11 or newer and a `src/` package layout.
- Use Pydantic models in the domain layer to validate non-secret settings.
- Use PySide6 for the desktop UI. Widgets call application services and do not call providers or platform APIs directly.
- Define a `SecretStore` port in the application layer. The initial Windows adapter uses Python Keyring only when its active backend is the Windows Credential Locker backend. It fails closed for other backends.
- Store non-secret preferences as versioned JSON under the user's local application data directory. Never serialize a provider key into that file.
- Use LangChain integrations for model calls and typed agent tools. Use LangGraph for the bounded request state machine, approval interruptions, and resume behavior. Neither framework owns desktop permissions.
- Use `sounddevice` for bounded microphone capture, Pillow for selected-display or foreground-window image encoding, and standard-library HTTP for the OpenRouter transcription endpoint. Keep these adapters behind application ports.
- Use a platform contract for observation and input. The first implementation target is Windows; future macOS or Linux adapters must implement the same contract without importing Windows modules into shared code.
- Treat visual grounding as a proposal source. Application policy validates the target and approval before the platform adapter moves or clicks.

## Consequences

- The codebase has more interfaces than a single-file demo, but provider, storage, UI, and operating-system choices can be changed without rewriting the agent policy.
- Screen Ask and screenshot capture are disabled in the current build. The future screen-selection design is documented in Spec 007 but is not wired into the request graph. Current voice and text requests route to Guide, Click, or Clarify.
- UI Automation and pointer control remain unimplemented until their requirements and platform-specific checks are addressed.
- PyInstaller is the planned Windows packager. A distributable build is not part of this increment.

## Alternatives considered

- A single script would be faster for a toy demo but would mix secrets, UI, provider requests, and desktop actions.
- A web UI would add a local server and browser lifecycle without helping the Windows tray and overlay experience.
- A custom encrypted key file would duplicate operating-system credential storage and create key-management risks.
