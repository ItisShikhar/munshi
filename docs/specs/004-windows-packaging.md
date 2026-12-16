# Spec 004: Windows packaging and GitHub releases

**Status:** Proposed  
**Related PRD:** Sections 3, 13, 16, and 17

## User outcome

A user can download a Windows build from GitHub Releases, launch Munshi without installing Python, and configure their own provider key on their own device.

## Requirements

- **PKG-001** Build artifacts are produced on a Windows runner for the supported architecture.
- **PKG-002** Start with a one-folder PyInstaller bundle for diagnosability. Consider one-file packaging only after the one-folder build works reliably.
- **PKG-003** The app package contains no provider keys, developer settings, local logs, or user data.
- **PKG-004** The app does not request administrator privileges for normal operation.
- **PKG-005** Release artifacts include version, source commit, SHA-256 checksum, install/run notes, and known limitations.
- **PKG-006** The build workflow uses least-privilege GitHub token permissions and publishes only from an intentional version tag.
- **PKG-007** Signing and update delivery are separate release decisions. Unsigned builds must not be described as signed or verified.
- **PKG-008** The bundled app starts without a console window only after all diagnostic errors are surfaced in the UI or log location.
- **PKG-009** Provider keys are entered after installation and stored in the Windows credential store.

## Acceptance criteria

- A clean Windows environment can start the packaged app without a Python installation.
- The packaged app can open Settings, save a key to secure storage, and make a provider check without exposing the key.
- The app launches with no API key and explains that model-backed features need provider setup.
- The release archive contains no `.env`, credential file, debug transcript, or developer-specific path.
- The one-folder bundle is used as the release candidate unless the one-file option passes equivalent launch and credential-storage checks.

## Proposed module boundaries

- `packaging/pyinstaller/`: spec file and resource collection.
- `.github/workflows/build-windows.yml`: build artifact from source on Windows.
- `docs/release/`: build instructions, checksum instructions, and release checklist.
