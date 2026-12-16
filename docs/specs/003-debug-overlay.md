# Spec 003: Debug overlay and traces

**Status:** Proposed  
**Related PRD:** Sections 11, 13, 14, and 15

## User outcome

Users and developers can understand what Munshi thought, which target it selected, where it moved the pointer, and what the UI did next.

## Requirements

- **DBG-001** Debug mode is opt-in from Settings and can be toggled off immediately.
- **DBG-002** The overlay shows the interpreted intent and mode, active application/window, current step, and status.
- **DBG-003** The overlay draws pointer origin, destination, target bounds, and target label.
- **DBG-004** The overlay identifies whether the target came from UI Automation, screenshot grounding, or an app profile.
- **DBG-005** The overlay distinguishes model proposal, policy approval, actual execution, and verified result.
- **DBG-006** The overlay shows per-stage latency and failure category.
- **DBG-007** The overlay is transparent to mouse and keyboard input outside Munshi's own controls.
- **DBG-008** API keys, raw provider headers, and secret-like values are always redacted.
- **DBG-009** Voice Ask screenshots and metadata-only events follow SCREEN-004. The debug overlay does not duplicate screenshot or speech content. Any additional verbose traces require explicit session consent and expire at session end.
- **DBG-010** The non-debug product path remains usable and does not require the overlay to be enabled.

## Acceptance criteria

- A demo action visibly shows `intent → target → pointer from/to → action → verification`.
- Turning off debug mode removes the diagnostic layer without disabling Munshi's activation or ordinary response UI.
- A simulated target failure shows the failure reason and stop state, not a false success.
- A test API key inserted into a debug run is never rendered or written to a log.

## Proposed module boundaries

- `application/observability/events.py`: redacted, typed run events.
- `ui/overlay/`: pointer halo, target bounds, labels, and debug timeline.
- `infrastructure/logging.py`: structured, redacting log configuration.
