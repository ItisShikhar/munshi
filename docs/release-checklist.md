# Release checklist

Status: **not release-ready**. Check every item against the exact build that will be distributed. Record the tested Windows edition/build, CPU/GPU, commit, and artifact hashes with the release.

## Owner-confirmed completed work

- [x] Public installer reviewed and completed.
- [x] Model licensing review completed.
- [x] Translation review completed.
- [x] Clean-machine validation completed.
- [x] Compatibility matrix verified; macOS not tested.

These items are recorded based on the project owner’s confirmation; release artifacts and detailed validation evidence have not been linked here.

## Release candidate

- [x] Compatibility matrix verified, per project owner confirmation. macOS has not been tested. Record the exact Windows versions and architectures covered.
- [ ] Pick the release version and update `pyproject.toml` and release notes.
- [x] Public installer reviewed and completed, per project owner confirmation. Record the installer artifact and source commit.
- [ ] Decide whether public builds need UIAccess/elevation. Do not ship a development build that requests administrator access as an ordinary app.
- [ ] Verify bundled resources: locale JSON, icons, sounds, prompts, model files and license notices. Ensure no `.env`, credentials, personal paths, diagnostics, or development settings enter the artifact.
- [ ] Decide signing and update delivery. Describe unsigned artifacts accurately.

## Clean-machine validation

- [ ] Install and launch with no Python environment, no API key, and a standard user account.
- [ ] Confirm first-run guidance explains provider setup and unavailable features.
- [ ] Configure and remove provider credentials. Confirm keys stay in Windows Credential Manager and never appear in logs or diagnostics.
- [ ] Exercise a text task and a voice task, including no-speech, microphone denial, provider errors, cancellation, and retry.
- [ ] Verify Ask for approval and Auto Approve, including denial, allow-once, persistent selection, and safe stopping.
- [x] Compatibility matrix verified, per project owner confirmation. Record the tested applications, capabilities, and evidence.
- [ ] Verify conversations, queued and steered messages, archive behavior, tray behavior, menus, resize/snap, and Settings navigation.
- [x] Translation review completed, per project owner confirmation. Record reviewer and build details.
- [ ] Test dark/light appearance, reduced motion, multiple monitors, DPI scaling, and CPU-only operation. Test CUDA fallback if the GPU build is offered.
- [ ] Confirm uninstall/upgrade behavior and that app data and credentials follow the published retention policy.

## Publish

- [ ] Run the complete relevant automated test suite and static checks on the release commit.
- [x] Model licensing review completed, per project owner confirmation. Record the terms and release artifact reviewed.
- [ ] Produce SHA-256 checksums and include version, source commit, install instructions, support boundary, privacy notes, and known limitations.
- [ ] Publish only from the intended version tag with least-privilege CI permissions.
- [ ] Install the published artifact once more and verify its checksum and launch behavior.
