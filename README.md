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
  <a href="#what-you-can-do">Features</a>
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

1. **Ask.** Speak or type a question or a task. You can also point at a control or select part of the screen for context.
2. **Find the right action.** Munshi handles simple commands locally when it can. For more involved desktop tasks, it checks the app's accessible controls first and uses screen text or visual recognition when it needs more context.
3. **Act and report back.** Munshi can guide you, click and type on your behalf, or answer directly. Desktop actions follow your approval setting. Replies appear in chat or on the desktop, depending on where you asked.

## Where Munshi stays

- **System tray.** Closing the main window keeps Munshi in the tray. Use the tray icon to reopen the app or quit.
- **Floating bar.** The bar docks to the top of your screen and can move between monitors. Type a request, use the mic, or minimize the bar with its close button.
- **Cursor companion.** The companion follows desktop actions so you can see where Munshi is pointing, clicking, or typing.

## Privacy and docs

Chat history and settings are stored locally by default. Depending on the request, your configured provider may receive audio, text, or screen evidence. Local diagnostics are opt-in.

[Windows installer and updates](docs/windows-installer.md) · [Source setup and storage](docs/setup_and_data.md) · [Terms of Service](TERMS.md) · [Third-party notices](src/desktop_agent/THIRD_PARTY_NOTICES.md)

Built by [Shikhar Srivastava](https://www.linkedin.com/in/ItisShikhar). [Report an issue](https://github.com/ItisShikhar/munshi/issues).
