# Munshi v0.1.0

Munshi is a screen-aware desktop assistant for Windows 11 x64. Speak or type to ask about your screen, learn an app, or ask Munshi to click and type for you.

## Highlights

- Use the floating bar, the main chat, or double-tap Left Ctrl to talk. Supported realtime providers show words as you speak.
- Run supported typed commands locally, including opening apps and known folders, switching windows, and scrolling.
- Follow the cursor companion as Munshi guides or performs a task. It checks Windows UI Automation first and falls back to OCR or icon recognition when it needs more evidence.
- Read replies in chat or on the desktop. Copy or pin a floating reply, or reopen it in chat.
- Configure your own provider credentials and choose whether desktop actions ask for approval.

## Install

1. Download `Munshi-Setup-0.1.0-win-x64.exe` from the release assets. Use the full installer for a first install. It includes the local model packs. The slim installer requires the matching model packs to be available locally.
2. Run Setup and complete onboarding.
3. Add an OpenAI or OpenRouter key in **Settings → Models & providers** for model-powered requests. Voice transcription uses the provider selected in Voice settings.

Check the SHA-256 checksum before running a download. See the [setup and privacy guide](https://github.com/ItisShikhar/munshi/blob/main/docs/setup_and_data.md), [terms](https://github.com/ItisShikhar/munshi/blob/main/TERMS.md), and [third-party notices](https://github.com/ItisShikhar/munshi/blob/main/src/desktop_agent/THIRD_PARTY_NOTICES.md).

## Windows trust prompt and updates

Download the installer and `SHA256SUMS.txt` from this release's **Assets**. From the Downloads folder, use PowerShell to check the file before running it.

```powershell
Get-FileHash -Algorithm SHA256 .\Munshi-Setup-0.1.0-win-x64.exe
```

Compare the hash with the full installer's entry in `SHA256SUMS.txt`. If the values differ, stop and download a fresh copy from this release.

The installer is unsigned. If SmartScreen says **Windows protected your PC**, choose **More info → Run anyway** if Windows offers it and you trust the verified download. If Windows or your organization blocks the installer, leave those protections in place. [Microsoft’s SmartScreen guide](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation)

Auto-download is enabled by default. Munshi verifies future update manifests with its embedded release key and checks the downloaded installer against the signed SHA-256. When an update is ready, choose **Restart to update**. You can turn auto-download off in Settings.
