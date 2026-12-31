# Windows update releases

Munshi checks the stable GitHub release channel from installed Windows builds with a trusted release key. The full installer includes the current model packs. The slim installer reuses model packs already staged on the machine.

The Windows installers can be unsigned. Munshi embeds the Ed25519 public release key and verifies the signed manifest. The manifest binds the release tag to both installers and every model archive by size and SHA-256. Munshi verifies cached downloads again before use.

## Create the release key

Create this key once and keep using it for releases served to the installed versions.

```powershell
$releaseKey = Join-Path $env:LOCALAPPDATA 'MunshiReleaseSigning\release-v1.dpapi'
.\.venv\Scripts\python.exe scripts/release_key.py generate $releaseKey
```

The command prints the public key. Windows DPAPI protects the private key for the signing account. Keep the private key outside the repository and maintain a backup that preserves access to that Windows account. If the key is lost, users will need to install a build with a new trust key manually.

## Publish an app release

1. Set the version in `pyproject.toml` and build with `.\scripts\build_windows_installer.ps1 -ReleaseKeyFile $releaseKey`. Pass `-Iscc` if the compiler is outside the default location.
2. Upload both EXEs, `munshi_release_manifest.json`, the referenced model archives, and the checksums to the matching stable tag. Compare the uploaded asset hashes with the signed manifest before publishing.
3. Test a clean offline install with the full installer and an upgrade from the previous release. Include a custom installation folder and a paused request queue.

## Publish models without rebuilding the app

Build with `-ModelOnly -ModelSequence <positive integer> -ReleaseKeyFile $releaseKey`. Keep the app version and raise the sequence for each model-only release of that version. Publish the signed manifest and all referenced archives under `v<app-version>-models.<sequence>`. Keep the base app release available for older clients.

For an optional model retirement, pass its identifier in `-RetireModel`. Keep previous retirements listed until you intentionally reintroduce a model. Local intent is required. Dekho, UI-TAG and MobileNet can be installed or removed individually. Identical packs reuse their existing files.

Auto-download is on by default. If disabled, use **Download** in the update dialog. **Restart to update** applies the verified changes and reopens Munshi. Manage individual models under **Settings → Models & providers → Local model packs**.

Legacy Authenticode builds can continue to use `-SigningCertificateThumbprint` and their signed PowerShell manifest. Builds with the Ed25519 key require the signed JSON manifest.
