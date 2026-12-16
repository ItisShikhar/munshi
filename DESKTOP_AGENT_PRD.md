# Munshi product requirements

**Status:** Development draft, updated against the source on 15 December 2026  
**Product:** Windows-first desktop action assistant  
**Development target:** Windows 11; compatibility matrix verified per project owner; macOS not tested

This document describes current product behavior, intended outcomes, and open release requirements. Source code and current tests are the authority for what is implemented. Earlier specifications and the implementation plan may describe older designs; update them before relying on them for a new change.

## 1. Product and audience

Munshi helps people learn and work in desktop applications by interpreting a typed or spoken request, locating relevant controls, and guiding or performing supported desktop actions. It is designed for people who want visible feedback while navigating unfamiliar software, including learners and users who prefer voice input.

The product aims to work across applications through Windows accessibility APIs and visual observation. Coverage depends on the target application and must not be presented as universal. An action-oriented request such as opening a menu or locating a control is in scope. General-purpose screen question answering is not currently a promised feature.

## 2. Product goals

- Let users start a task by typing, speaking, or using the configured activation gesture.
- Support multi-step tasks with fresh observations, conditional local plans, and a return to model planning when local evidence is insufficient.
- Make pointer actions, targets, activity, captured screenshots, and permission requests understandable to the user.
- Apply the user's approval setting and stop when a target, action, or outcome cannot be safely established.
- Keep conversations and settings on the user's device while using their configured model provider and credentials.
- Provide accessible, consistent Settings and a responsive UI in light or dark appearance, with localization and reduced-motion support.
- Define clear product, privacy, licensing, and compatibility boundaries before public distribution.

## 3. Current scope and limits

Windows 11 is the development target. The project owner confirms that the compatibility matrix has been verified; the exact Windows versions, application cases, and test evidence have not yet been recorded in this document. macOS has not been tested, and macOS and Linux do not have a completed supported desktop adapter. Secure desktops and inaccessible or custom-drawn controls can be unavailable.

The public installer, model licensing, translation review, and clean-machine validation have been reviewed and completed, as confirmed by the project owner. The project owner confirms that the compatibility matrix is verified, with macOS untested; its detailed results still need to be documented. A signed release and automatic updater are not documented as available. The existing `desktop_agent_uiaccess_dev.spec` builds a development UIAccess variant and is not itself a public release. See the [release checklist](docs/release-checklist.md).

The model can propose tasks, but its output is not proof of success. Munshi must avoid claiming an unverified outcome and provide a meaningful failure or clarification when it cannot continue. Shell execution is not a general-purpose capability in the current local plan registry.

## 4. Core experience

1. The user submits a typed request from the main window, or starts voice capture using the microphone control or configured gesture. The default gesture is double-tap Left Ctrl. Voice is transcribed before planning; text skips transcription.
2. The planner creates a task plan, which may contain local tool steps, conditional branches, recovery paths, and a handoff to visual planning. A request can involve multiple actions.
3. Munshi observes relevant windows and controls. Local screen maps can combine OCR, icon detection and classification, and Windows accessibility information. The vision planner can receive screenshots when visual detail or grounding is needed. The selected settings and task determine which observations are used.
4. Before desktop input, Munshi applies the configured approval mode and validates the target and current context where supported. It presents pointer movement, a companion, highlighting and target labels according to Settings.
5. The user sees activity and the result in the conversation. If confirmation fails or the task is interrupted, the result should say what is known rather than infer success.

While a task runs, new messages queue by default. Users can steer the active task at the next safe planning boundary, stop it, or change the default handling in Settings. Conversations are stored locally, and the first request is used to name a new conversation. Starting the app does not itself imply that an old conversation was selected.

## 5. Approval and safety

- **Ask for approval** is the default. Desktop side effects such as clicking, typing, key presses, and app launching require approval through the app's inline prompt. A denial, cancellation, or inability to restore the intended focus must stop the affected action.
- **Full access** allows desktop actions without individual prompts. It persists as a user setting and gives the agent broad control over the desktop; users remain responsible for choosing this mode.
- Local checks and runtime limits still apply. A model's description alone does not prove a target is safe or that an action succeeded.
- Escape, stop, and relevant user input should interrupt work at supported boundaries. A synchronous OS or provider operation may not stop until it returns.
- These are product requirements and implemented safeguards, not a claim that all failure modes or sensitive actions have been audited. Validate them against the exact release candidate.

## 6. Settings, models and languages

Settings covers provider and model selection, API keys, microphone and transcription, activation gesture, appearance, language, reduced motion, pointer feedback, privacy, and advanced behavior. Preferences are saved as they change. The main window includes a language selector and an approval selector.

Non-secret settings are stored locally. Provider API keys use the Windows credential store. OpenRouter is the default provider in the current defaults; actual provider capabilities and model availability vary. OpenAI and OpenRouter transcription paths are present. Model identifiers and provider availability can change and must be checked rather than assumed permanent.

English is the fallback interface language. Hindi, Spanish, French, Korean and Japanese catalogs are included. Translations are JSON-backed and can be added or overridden through a user-writable folder, as described in [translation workflow](docs/translations.md). The current catalogs are machine translated; their translation review has been completed as confirmed by the project owner. Catalog coverage does not prove every runtime-generated message is translated.

The default appearance and reduced-motion preferences follow the system. The cursor companion is visible while Munshi is active by default; target highlighting and labels are enabled by default, while the mouse trail is disabled. Users can change these settings.

## 7. Privacy and data handling

Munshi sends information directly to the configured providers when required for the selected workflow. This can include user text, audio sent for transcription, accessibility or OCR descriptions, model instructions, and screenshots. What is sent depends on the request, provider and privacy settings. User-facing documentation must describe this accurately and direct users to the provider's terms.

Conversation history and preferences are stored locally. Request diagnostics can contain request text, model exchanges, visible text, and captured images. The diagnostics location differs between a source checkout and a frozen build; see `desktop_agent.infrastructure.paths`. Users should review diagnostics before sharing them. Deleting a conversation does not automatically delete the separate request diagnostics.

API keys must not be placed in settings JSON, shipped `.env` files, source code, diagnostics, or release artifacts. Audio is not intended to be saved as a diagnostic artifact. The project owner confirms clean-machine validation is complete. Record the tested build, machine and validation evidence with the release.

## 8. Desktop observation and execution

Windows UI Automation and OCR supply local evidence; UI-TAG detects interface regions, and Dekho UI CLIP can label icon crops when its model files are installed. MobileNet V4 supports the local app-readiness path. Local models, availability, and fallback behavior depend on the installed assets. See [third-party notices](src/desktop_agent/THIRD_PARTY_NOTICES.md) for license details.

Screenshots and screen maps are observation strategies used by the planning pipeline. A conditional local plan can route based on tool results and has configured step and execution limits. Speculative execution of future actions in parallel is not a stated current capability. Model-proposed inputs and results require local validation; on uncertain partial execution the agent must stop or reassess rather than blindly replay an action.

Desktop input should be grounded to the current target window and screen geometry. The app must handle stale targets, changed focus, disappearing transient surfaces, and covered controls conservatively. These mechanisms require testing across real applications, multi-monitor arrangements and DPI settings; passing unit tests alone does not certify desktop safety.

## 9. Acceptance scenarios for a release candidate

- A new user can launch a packaged app as a standard user, understand provider setup, add a key, and start a new conversation without a Python installation.
- With Ask for approval selected, a typed request to open Calculator and navigate to Scientific mode requests approval before each supported desktop action. A denial prevents the corresponding action.
- A voice request shows listening feedback, is transcribed and enters the same task flow. Stop or cancellation prevents subsequent actions at supported interruption boundaries.
- The conversation retains the request and result across app restarts. Queued messages wait by default, while steering is applied at a safe planning boundary.
- When a target or screen changes unexpectedly, Munshi either obtains current evidence and safely continues or stops with an accurate result. It does not claim completion from an unverified plan.
- Language, appearance, and reduced-motion settings persist. UI strings remain readable and usable across supported languages and display sizes.
- A clean build contains the intended models, resources, notices and no developer keys or private diagnostics. Fluent reviewers verify translations and license holders' terms are reviewed before distribution.

The project owner confirms that the public installer, licensing review, translation review, and clean-machine validation are complete. Detailed artifacts and test evidence should be linked here when available. The verified compatibility results, signing and update delivery still need explicit release documentation; macOS has not been tested.

## 10. Architecture and references

The application uses Python, PySide6, Pydantic, LangChain/LangGraph, local model inference, and Windows adapters. Source is organized under `src/desktop_agent` into domain, application, infrastructure, platform and UI modules. Settings UI work follows the [visual guide](docs/specs/009-settings-visual-guide.md).

- [README and development setup](README.md)
- [Release checklist](docs/release-checklist.md)
- [Release notes](docs/release-notes.md)
- [Shared tools and local plans](docs/tool-registry-and-local-plans.md)
- [Translation workflow](docs/translations.md)
- [Third-party notices](src/desktop_agent/THIRD_PARTY_NOTICES.md)
- [Specifications](docs/specs/README.md)
