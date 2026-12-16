# Critical checks

Run the automated suite from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

The suite covers approval and input guards, conditional plan routing and limits,
planner schema validation, safe application resolution, language selection,
conversation persistence, and request steering. The two request-flow checks use
mock providers or desktop actions: they are integration checks, not full desktop
end-to-end tests.

## Windows end-to-end checks

Run these two checks against the release candidate on an interactive Windows
desktop with a working provider key. Record the Windows version, artifact commit,
result and diagnostics location. These checks use real provider calls and may
incur API charges.

1. **Text, approval and history.** Set Ask for approval, open a new conversation,
   and request that Munshi open Calculator and switch to Scientific mode. Approve
   each action, verify Calculator actually reaches that mode, then reopen the
   conversation and confirm both the request and result persist. Repeat with a
   denial and verify the denied action is not sent.
2. **Voice and cancellation.** Select a working microphone, start a voice request
   from the composer, and ask Munshi to open Calculator. Confirm the waveform,
   transcription and request appear, then stop the task before the next action.
   Verify no further clicks or typing occur and the app remains usable.

Check the diagnostics and final state rather than treating a model's completion
message as evidence of success. The full release checks are listed in
[`docs/release-checklist.md`](../docs/release-checklist.md).
