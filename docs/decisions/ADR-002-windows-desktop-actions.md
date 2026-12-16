# ADR 002: Windows UI Automation and bounded pointer actions

**Status:** Accepted for the first agent-action increment  
**Related spec:** [Spec 002](../specs/002-desktop-interaction.md)

## Decision

- Use pywinauto's Windows UI Automation backend to read a bounded snapshot of named controls in the foreground window.
- Use a text-only LangChain tool call to classify the original-language transcript as Guide, Click, or Clarify. Screen Ask is disabled. Do not route requests through English phrase rules.
- For Guide/Click, send a bounded list of visible, enabled control IDs, labels, roles, automation IDs, and scopes from the active app and supported system UI to the target planner.
- Language support is limited by the selected speech transcription and chat models. Munshi preserves the transcript's Unicode text and asks the route/target planners to interpret and reply in that language.
- Let LangChain tool calling propose one control ID and, for clicks, a risk category. Treat both as untrusted proposals. The application policy validates the ID, role, enabled state, bounds, active-window identity, freshness, and allowed risk before execution.
- Use a separate click-through visual cursor by default. Guide routes do not move the native cursor. Click routes invoke the freshly observed UI Automation control when it exposes the Invoke pattern.
- Offer an opt-in native cursor setting. When enabled, keep Windows mouse input behind `WindowsPointerInput`: read the native cursor at action time, move it in bounded steps, check for Escape and user pointer movement, reobserve the target, then send one left-click through `SendInput`.
- The Windows adapter exposes taskbar controls through the same bounded observation contract as app controls. The model chooses Start or another supported system control by meaning, not by an English command rule.
- Limit this increment to one pointer move or one navigation click per request. Do not expose typing, arbitrary coordinates, shell commands, multi-step plans, or data-changing/external actions until an approval flow exists.

## Rationale

UI Automation provides semantic labels and control roles when an application's provider exposes them. The model can map a spoken request to a short-lived control ID, while deterministic code retains authority over whether and where to act. The default cursor overlay leaves the user's pointer in place, and UI Automation invokes supported controls. Native pointer movement remains available as an explicit user choice. The grounded target remains an absolute screen rectangle in either mode.

## Consequences

- Custom-rendered, elevated, secure, or unsupported windows may expose no useful UIA controls. Munshi stops without clicking in those cases.
- A model request can transmit UIA labels that may contain private information. Settings and the README disclose this behavior.
- Munshi cursor mode depends on the control exposing UI Automation's Invoke pattern. Unsupported controls stop safely; users can opt into native cursor mode for those cases.
- The first increment does not prove that a click caused the user's intended application result. Munshi reports that it dispatched one click and asks the user to check the app.
