# Shared tools and local plans

## Registry

The request planner and the visual planner use the same registry instance during a request.
Each registered tool has typed inputs and results, a description, and execution flags.
The planner receives schemas, possible screen effects, platform-adapter status, and prerequisites.
The visual planner requests tool groups when it needs more capabilities.

Read-only inspection and capture tools are available during initial planning and local plans.
Local plans can use registered tools marked `conditional_plan_safe`.
Examples include window management, snapshots, OCR, point inspection, waits, and checked input.
The executor validates arguments and result references before each tool call.

Raw pointer and keyboard tools require an execution context and are not direct local-plan tools.
Local plans use `sequence_pointer`, `sequence_type_text`, and `sequence_press_keys` instead.
These tools reuse the same desktop input adapters and validate targets, windows, or focus.
The visual `pointer_action` proposal uses the existing checked visual executor.
This distinction prevents a plan from calling an input adapter without the required context.
Raw window capture takes a platform handle and stays internal; local plans use request-scoped IDs.
Shell execution is not implemented.

## Plan behavior

A plan contains typed tool steps and routes based on structured results.
Loops can return to an earlier step when that step dominates the loop entry.
Results inside the loop are refreshed on each iteration.
The plan can define up to 1,024 distinct steps and at most 1,024 tool executions.
Settings caps these with the user's **Local plan distinct-step limit** and **Local plan tool-call limit**.
The lower of that setting and the plan's requested limit applies.
When the limit is reached, the result records `plan_execution_limit_reached` and falls back.

Escape and mouse-button interruption are checked between steps and during built-in waits.
A synchronous operating-system call cannot be interrupted until it returns.
An action with an uncertain partial effect stops for reassessment.
A pre-dispatch failure can follow an explicit error branch.
Safe error codes and recent OCR observations are included in fallback context.

Only a tool that reports verified completion can end a local plan as complete.
The desktop-item pointer tool currently supports local completion.
Other outcomes use visual reassessment when no equivalent local completion tool exists.
OCR reports text locations; it does not prove a control is clickable or a task succeeded.

## Verification

Unit tests cover branching, loops, limits, cancellation, OCR, snapshot reuse, and action sequences.
The test suite simulates input dispatch and checks which shared adapters receive calls.
Read-only live checks have exercised capture and OCR on Settings and Calculator.
A model-authored read-only Calculator plan captured a snapshot and found text with OCR.
A model-authored activation and keyboard plan was valid, but Windows denied foreground activation.
The keyboard step did not run. The shared activation tool now uses the configured fallback order.
The fallback path still needs verification with a real Task View selection.
The Settings check missed a visible label. OCR misses require fallback.
These checks do not prove model-authored action plans work across applications.
Continue with live model-driven tasks and unexpected-dialog cases before production release.
