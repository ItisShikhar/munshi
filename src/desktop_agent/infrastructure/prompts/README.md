# Model prompts

This folder contains the instructions sent to Munshi's language models.

- `request_planning.txt` defines how a request becomes a typed plan.
- `visual_target_system.txt` defines screenshot-based target selection.
- `visual_flow_fragments.md` contains task-specific guidance inserted into visual planning when needed.
- `hover_observations.md` contains the local hover comparison messages sent to visual planning.
- `ocr_first_policy.md` contains shared modules for grounding, launch readiness, and specialist tools.
- `ocr_planning_examples.md` contains detailed patterns for local OCR navigation.
- `planner_tool_guidance.md` adds workflow rules for exposed tool groups.

The initial request planner can use a compact profile from the existing tool filter and startup Decisions batch. The full profile is the default for uncertain decisions, follow-up calls, and requests with images. Both profiles use the same base prompt. Full prompts add guidance for the tools exposed on that call.

Python supplies the request, screen observations, action history, and image metadata as JSON. It binds available tools with their schemas. The prompt renderer fills `{{PRODUCT_NAME}}` from the shared product setting and uses caller-supplied values for other placeholders. It selects Markdown prompt sections by their `## section_name` heading.
