# Platform adapters and capability fallback

The application composition root selects a platform adapter through
`desktop_agent.platform.adapter_factory`. Platform implementations are loaded
lazily inside that adapter. Application services use shared interfaces from
`desktop_agent.application.ports`; planner tools use a capability report from
`desktop_agent.domain.platform_capabilities`.

## Current support

Windows is the only implemented desktop adapter. macOS and Linux are detected,
but the app shows a localized unsupported-platform message and performs no
desktop actions. Their capability reports mark every capability unavailable.

## Planner and executor behavior

- The request planner receives the platform capability report and only the
  local tool schemas whose declared capabilities are available.
- The visual planner receives the same report. It exposes pointer, keyboard,
  observation, capture, and window tools only when their required capabilities
  are available.
- The registry checks capabilities again at execution time. An unavailable
  local tool returns `platform_capability_unavailable` with the capability and
  reason code. A declared error branch can choose another available local tool
  or route to visual planning.
- If a guided action reaches visual planning without screen capture, image
  processing, pointer input, or window management, the harness stops before
  dispatch and gives the user a localized reason. It does not claim the action
  was completed.
- Optional features such as OCR, UI Automation, native window capture, media
  verification, microphone capture, and the global hotkey are individually
  reported. Their absence does not disable unrelated tools.

## Adding another operating system

Implement a new adapter factory without changing application services. Keep
native APIs inside platform-specific modules, implement the shared ports, and
report each capability independently. Add tests for adapter selection, tool
schema filtering, direct registry rejection, and fallback routing when an
optional capability is unavailable. Do not advertise a capability until its
adapter can perform it.
