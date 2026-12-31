<div align="center">

<picture>
  <source srcset="docs/assets/readme/munshi_lockup_dark.png" media="(prefers-color-scheme: dark)">
  <img src="docs/assets/readme/munshi_lockup_light.png" alt="Munshi mascot and wordmark" width="320">
</picture>

<h1>Munshi</h1>

<p><strong>Your desktop assistant. Get things done by speaking or typing.<br>A SkyDive alternative (well, almost)</strong></p>

<p>
  <a href="#privacy-and-docs">Documentation</a> |
  <a href="#get-started">Get Started</a> |
  <a href="https://github.com/ItisShikhar/munshi/releases">Releases</a> |
  <a href="#what-you-can-do">Features</a> |
  <a href="TODO.md">Roadmap</a>
</p>

<p>
  <a href="https://github.com/ItisShikhar/munshi/releases"><img src="https://img.shields.io/badge/version-v0.1.0-blue?style=flat-square" alt="Version 0.1.0"></a>
  <a href="#get-started"><img src="https://img.shields.io/badge/Windows-11%20x64-blue?style=flat-square" alt="Windows 11 x64"></a>
  <a href="https://github.com/ItisShikhar/munshi/stargazers"><img src="https://img.shields.io/github/stars/ItisShikhar/munshi?style=flat-square" alt="GitHub stars"></a>
</p>

<p>⭐ <em>If Munshi helps you get things done, give it a star on GitHub.</em></p>

</div>

<p align="center">
  <img src="docs/assets/readme/munshi_demo.gif" alt="Munshi opens Calculator and guides you to Scientific mode" width="100%">
</p>

## What is Munshi?

**Munshi is a screen-aware desktop assistant you can talk to or type to.**

Ask what's on your screen, learn your way around an app, or have Munshi click and type for you.

## Get started

1. On **Windows 11 x64**, check [GitHub Releases](https://github.com/ItisShikhar/munshi/releases) for the full Munshi installer. You can also run [`start_munshi.bat`](start_munshi.bat) from a local clone.
2. Add an **OpenAI** or **OpenRouter** API key in **Settings → Models & providers** for model-powered requests. Voice uses the transcription provider you select.
3. Double-tap **Left Ctrl** to speak, or type in the floating bar or chat. Try **“Where is Scientific mode in Calculator?”**

## What you can do

- **Speak at your own pace.** Watch words appear as you speak. Clear commands like “Open Chrome” can start locally while you’re still talking. Enable **Hey Munshi** in Voice settings to start hands-free.
- **Point and ask.** Ask what a control does or select a screen area. Munshi uses Windows UI Automation first and can use OCR or [Dekho UI](https://github.com/ItisShikhar/dekho-ui) when it needs more evidence.
- **Guide or run desktop tasks.** Follow the cursor companion as it points, clicks, or types. Choose **Ask for approval** or **Auto Approve**.
- **Keep answers close.** Read replies on the desktop, copy or pin them, open the original chat, or have Munshi read them aloud.

## How it works

1. **Capture the request.** The chat composer and floating bar send text directly into the request graph. Voice records audio and uses the configured transcription provider. Realtime transcription streams partial text into the input box. The endpoint detector combines silence, audio energy, and transcript stability to decide whether to send or leave a draft for review. If a realtime session fails, Munshi can fall back to recorded-audio transcription.
2. **Run a clear command locally.** A stable voice prefix with an unambiguous app target can launch the app while you are still talking. The final transcript carries forward that launch result and routes only the remaining words. For a submitted request, the local multilingual intent model scores the intent and the Windows app catalog resolves the app name. If that path abstains, command matching can still handle supported app launches, window switches, known folders, and scrolls. These typed commands can run without a provider key.
3. **Route conversation or build a task plan.** A named control can resolve and execute through UI Automation itself. Otherwise, the conversation router can answer in chat, call the screen-answer tool, or hand off to the desktop planner. Screen-specific requests can go straight to the planner. The planner receives the request, available tools, current window context, and any selected evidence. Optional tool filtering narrows the tools exposed to the planner. The planner returns a typed task plan, asks for clarification, or uses observation tools for what it still needs to know. A named app is resolved against the local catalog before launch.
4. **Ground actions in UI Automation first.** For a normal window-scoped action, Munshi first tries to resolve the control locally. If it misses, the planner sees a bounded tree of control IDs, roles, labels, and automation IDs. Munshi revalidates the chosen control against the live window before invoking, focusing, or typing. A plan can use `wait_for_control` to wait for an accessibility event and recheck whether the named control appeared or disappeared. The UIA preflight tries at most four passes before handing off to visual grounding.
5. **Use pixels when accessibility is insufficient.** Munshi captures the target window or uses a snapshot already available for that scope. For text targets, Windows OCR supplies text and positions. For an icon target, UI-TAG detects candidate elements, Munshi crops the individual regions, and Dekho classifies the icon crops locally when the model is available. Text and candidate bounds form a compact screen map for the planner. If that evidence is insufficient, the visual planner can use the scoped screenshot itself.
6. **Execute a batch and check the outcome.** The planner can return a conditional graph of registered tools. The local executor validates the plan and runs its branches without a model round trip between each step. It checks approval, window identity, bounds, and focus before input. For a canvas or other surface with little accessibility data, a batch can sample for pixel changes or visual stability and take a final verification capture. Stability is a readiness signal. Completion depends on evidence of the requested outcome, such as a newly visible control or matching OCR text.
7. **Continue, verify again, or stop.** When the UI changes, stale evidence is discarded and the next action is grounded again. If a local batch reaches a checkpoint, the planner can continue from completed steps and fresh evidence. Munshi stops or asks for clarification if the target is ambiguous, a result cannot be verified, or input may have partially landed. Retry budgets are scoped to each stage. The shipped defaults allow up to six additional attempts for retryable model-call failures and four additional post-action OCR checks.

[Request graph](src/desktop_agent/agent/voice_graph.py) · [Tool registry and local plans](docs/tool-registry-and-local-plans.md) · [Retry defaults](src/desktop_agent/domain/default_settings.json)

[![Munshi request flowchart](docs/diagrams/agent_request_flow.svg)](docs/diagrams/agent_request_flow.svg)

[Editable Excalidraw source](docs/diagrams/agent_request_flow.excalidraw)

## Where Munshi stays

- **System tray.** Closing the main window keeps Munshi in the tray. Use the tray icon to reopen the app or quit.
- **Floating bar.** The bar docks to the top of your screen and can move between monitors. Type a request, use the mic, or minimize the bar with its close button.
- **Cursor companion.** The companion follows desktop actions so you can see where Munshi is pointing, clicking, or typing.

## Privacy and docs

Chat history and settings are stored locally by default. Depending on the request, your configured provider may receive audio, text, or screen evidence. Local diagnostics are opt-in.

[Windows installer and updates](docs/windows-installer.md) · [Source setup and storage](docs/setup_and_data.md) · [Terms of Service](TERMS.md) · [Third-party notices](src/desktop_agent/THIRD_PARTY_NOTICES.md)

Built by [Shikhar Srivastava](https://www.linkedin.com/in/ItisShikhar). [Report an issue](https://github.com/ItisShikhar/munshi/issues).
