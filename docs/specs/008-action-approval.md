# Action approval modes

Status: design in progress. The policy module exists, but the approval modes are not yet connected to the application.

## Goal

Let the user choose how much oversight to apply to computer actions. Evaluate each action using the user's request, the proposed target, the visible state, and locally available evidence. A model assessment can be wrong and does not by itself establish that an action is safe.

## Modes

- Ask: approve each interaction before execution; observation does not need approval.
- Assisted: allow observation, navigation, and explicitly requested media control. Ask about editing, external effects, sensitive actions, and unknown effects. This initial policy is conservative until more reliable evidence is available.
- Autonomous: execute actions without per-action approval, subject to the user's instructions and existing hard boundaries.

## Assessment

Represent effects as a set, since one action may have multiple effects. Effects include navigation, text entry, local changes, destructive changes, external submission, financial or legal effects, security or privacy changes, system changes, and unknown effects. Empty or invalid assessments must be treated as unknown. The policy uses the most restrictive applicable effect.

An effect assessment is evidence from a model, not proof. Combine it with available local facts about the window, target, and control.

## Approval lifecycle

The UI must show the proposed action, target, expected effect, and relevant text or destination. Approval applies once to that specific action. After a decision, revalidate the window, control, geometry, focus, and content. If anything relevant changed, discard the approval and reassess. A denial, dismissed dialog, cancellation, or shutdown stops the action.

Apply the policy to every action path, including clicks, scrolls, drags, typing, search submission, application launch, activation fallbacks, and task-view interactions. Do not publish a mode in settings until all paths are covered. Internal observation remains available without triggering approval.

## Verification

Exercise each mode against the same actions, including multiple simultaneous effects, missing assessments, denied approvals, changing windows, and keyboard and launch paths. Verify the approval dialog runs on the UI thread without hanging a request worker. Verify diagnostics capture decisions without exposing secrets.
