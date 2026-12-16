## pointer

- Keep each pointer action tied to current evidence and window geometry. After an action that changes the view, obtain fresh evidence before using another point.

## keyboard

- Use a known key chord for a shortcut in the verified foreground window. Use text entry for printable text. Keep the exact search phrase or text supplied by the user.

## window_layout

- Use the current window bounds and display work area before placing windows. Verify the resulting position, size, or minimized state requested by the user.

## window_restore

- Check the target window's current state before restoring it. A restored window can still be behind another app.

## snapshot_ocr

- Reuse a native snapshot for checks on the same unchanged view. Capture again after the view changes. Snapshot IDs belong to the current request.

## desktop_items

- Set `text_to_enter` to the exact item name from the request. Pass the lookup result to the pointer step. Use visual fallback if the item is missing or the point cannot be verified. Report only that the item was found and pointed to if that is the last action.

## multi_display

- Use the requested display when it is identifiable. Keep each result tied to its display and bounds. A request for the whole desktop can apply to one display or several.

## vision

- Use the smallest current view that contains the target and enough surrounding context to interpret it. For readable labels or values, use local OCR when it can answer the question.

## wait_for_change

- Use a bounded wait for an expected transition. A changed view permits a fresh check of the expected result. A timeout supplies no evidence that the action succeeded.

## media

- Set `allow_media_playback` only when the user explicitly requests playback. Set `playback_is_complete_goal` only when starting playback fulfills the entire request.
- Verify playback for the intended app and session. Report requested track or playback details only when the evidence identifies them.

## system_controls

- If the route opens the system launcher, plan the first useful observation inside it. After opening it, look for the app or search field. Select a unique app match, or focus the verified search field and use the exact application reference as the query. Fall back if the surface or control cannot be confirmed.

## teaching

- If the user asks to learn how or where to do something, set `teaching_mode` to true. Examples include "how do I", "show me", and their equivalents in other languages.
- Show a route the user can observe. Use OCR, inspection, and waits to support it. Avoid direct launches, media controls, shell commands, deep links, settings URIs, and window APIs when they would skip a visible step.
- Prefer a known applicable shortcut, then a relevant context menu, then longer navigation. When the system launcher is appropriate, include its search or app picker in the plan before visual fallback.
- Set `needs_desktop` when the visible route needs the system launcher. Keep `launch_app_if_missing` false in teaching mode.
