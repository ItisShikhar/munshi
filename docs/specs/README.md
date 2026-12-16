# Munshi specifications

These specifications define behavior before implementation. Each implementation change should reference the relevant requirement IDs in its commit or pull request description. If implementation needs a requirement change, update the spec first and record the reason.

## Specification set

- [001 - Settings and model providers](001-settings-and-providers.md)
- [002 - Desktop observation and actions](002-desktop-interaction.md)
- [003 - Debug overlay and traces](003-debug-overlay.md)
- [004 - Windows packaging and GitHub releases](004-windows-packaging.md)
- [005 - Activation feedback](005-activation-feedback.md)
- [006 - Voice and text action requests](006-voice-and-text-actions.md)
- [007 - Context-aware screen selection](007-context-aware-screen-selection.md)
- [009 - Settings visual guide](009-settings-visual-guide.md)
- [010 - Future conversation attachments](010-conversation-attachments.md)
- [Implementation plan and proposed modules](../IMPLEMENTATION_PLAN.md)
- [ADR 002 - Windows desktop actions](../decisions/ADR-002-windows-desktop-actions.md)

## Requirement status

“MVP” means one stable user workflow over generic Windows desktop interfaces, with application coverage expanded through a tested support matrix. It does not mean every app's custom-drawn controls will be operable.

Specs 001 and 005 are implemented in source. Spec 006's action-only flow and the semantic-first, screenshot-fallback grounding strategy in Spec 002 are implemented in source, with target-machine verification pending. Screen Ask and capture remain disabled; Spec 007 is deferred. Remaining portions of Specs 002 through 004 still need implementation or target-machine validation.
# Action approval

See [008-action-approval.md](008-action-approval.md) for the proposed approval modes and implementation status.
