# Windows update releases

Munshi checks the stable GitHub release channel from signed Windows installations. The two installers share one app payload. The full installer includes all current model packs for offline installation. The slim installer reuses the verified model packs already staged on the machine.

## Publish an app release

1. Update the version in `pyproject.toml`. Create the matching GitHub tag, for example `v0.1.1`.
2. Build with `scripts/build_windows_installer.ps1 -SigningCertificateThumbprint <thumbprint>`. The certificate must be trusted for Authenticode signing and accessible from the current user's certificate store. Use `-SignTool` or `-Iscc` if the tools are outside their default locations.
3. In one stable GitHub release, upload `Munshi-Setup-<version>-win-x64.exe`, `Munshi-Setup-<version>-win-x64-slim.exe`, `munshi_release_manifest.ps1`, and the model archives referenced by that manifest. Publish when all assets are uploaded. The manifest is signed data and is never executed by Munshi.
4. Test a clean offline install using the full installer and an upgrade from the previous signed release using the updater. Include a custom installation folder and a paused request queue.

Munshi verifies the signer and release integrity before preparing an update. The updater stages new revisions of installed models and fetches a required pack if missing. It reuses matching local files and then downloads the slim installer. The current revisions stay available while the update is being prepared. Explicit model retirements apply after the new app or model plan is active. A previous revision can remain on disk until the pack is removed.

## Publish models without rebuilding the app

Build with `-ModelOnly -ModelSequence <positive integer> -SigningCertificateThumbprint <thumbprint>`. Keep the app version unchanged and increment the sequence for each model-only release of that version. Publish the signed manifest and its referenced archives under `v<app-version>-models.<sequence>`. Set it as the latest stable release. Treat the app release tag as the baseline for clients upgrading from an older app.

Include unchanged packs in the release assets using the identical generated archives. Their names are derived from their contents, so installed copies remain reusable. To retire an optional pack, pass its identifier in `-RetireModel`. Keep previous retirements listed until you intentionally reintroduce that model. Local intent is required. Dekho, UI-TAG and MobileNet can be removed individually.

If automatic downloads are off, the user can select **Download** in the updater. **Restart to update** applies the staged models or starts the verified slim installer and reopens Munshi. Use **Settings > Models & providers > Local model packs** for individual downloads and removals. Restart Munshi after making an individual model change.

The first signed build with the updater must be installed manually. Plan certificate renewal before changing signers because installed builds trust the embedded publisher certificate.
