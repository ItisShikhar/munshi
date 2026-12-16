# Development Instructions

- For Settings UI work, follow [the Settings visual guide](docs/specs/009-settings-visual-guide.md), including the 3x spacing between sections.
- Do not add data or settings migrations during development. Add a migration only for a production release after an explicit user request.
- Include each tool or capability description once per model request. Define each argument and result contract once.
- If a tool is callable directly, use its bound schema for its description and arguments.
- If a local plan can also use that tool, refer to the bound schema for shared arguments.
- Include only the result fields, effects, and argument differences that the local plan needs.
- If a tool is available only to a local plan, put its description and contract in the plan signatures.
- Keep capability availability in runtime context. Use names to refer to tools and capabilities in instructions and history.
- Test the assembled model request for duplicate descriptions after changes to planner prompts, tool schemas, or tool groups.
