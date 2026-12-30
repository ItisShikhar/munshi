# Install Munshi on Windows

Munshi Setup targets Windows 11 on x64 PCs. It installs for the current Windows account and defaults to `%LOCALAPPDATA%\Programs\Munshi` and adds Munshi to Start and Installed apps. The packaged app runs with your regular Windows permissions.

1. Download the versioned `Munshi-Setup-<version>-win-x64.exe` from the Munshi release when it is published.
2. Open Setup and select **Next**.
3. Read the Terms of Service and select **Agree and continue**.
4. Keep the default install location, enter a full folder path, or select **Browse**. Select **Install**.
5. Select **Open Munshi**. Follow first-run onboarding and add API keys when needed.

For a manual upgrade, exit Munshi from its tray menu and run the newer installer under the same Windows account. Setup uses the existing install folder. To remove it, go to **Settings > Apps > Installed apps > Munshi > Uninstall**. Setup and uninstall leave your local settings, conversations, and saved credentials in place.

## Build a candidate

Use x64 Windows Python with the `agent,ui-detection-cpu,dev` extras installed in `.venv`. Allow at least 2 GB of working disk space. Install [Inno Setup 6](https://jrsoftware.org/inno-setup/downloads) and check its licensing terms for your use. From the repository root run

```powershell
.\scripts\build_windows_installer.ps1 -Iscc 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
```

The script reads the version from `pyproject.toml` and writes the full and slim installers, their SHA-256 files, and the four model archives to `dist/windows-installer`. Use `-PayloadOnly` to build the runnable app bundle without the installer compiler. The installer uses the Terms of Service linked from the repository root. Setup logs are written to `%LOCALAPPDATA%\munshi\setup`.

Before publishing, sign the installer and regenerate its checksum after signing. Validate clean install, first launch, upgrade, uninstall and retained data as a standard user on a clean Windows 11 x64 machine.

## Automatic updates

Use the full installer on a new PC or to repair missing model files. Signed installations receive slim updates through Munshi. Model packs live alongside local app data and survive app upgrades. In Settings, open **Models & providers > Local model packs** to manage optional packs individually.

See [Windows update releases](windows_update_releases.md) for signing, publishing and model-only releases.
