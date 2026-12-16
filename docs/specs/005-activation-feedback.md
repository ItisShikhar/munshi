# Spec 005: Activation feedback

**Status:** Implementation in progress  
**Related PRD:** Sections 6, 7, 12, 13, and 14

## User outcome

While Munshi is running, a user can activate it with a double tap of the left Ctrl key and receive immediate visual and audio feedback.

## Requirements

- **HOTKEY-001** The initial Windows gesture is two distinct left Ctrl presses within 400 ms of the first release.
- **HOTKEY-002** The callback handles only left Ctrl events. Other key events received by the hook are discarded immediately and are not stored, interpreted, or forwarded.
- **HOTKEY-003** The listener runs only while the Munshi process is running and the gesture is enabled in Settings.
- **HOTKEY-004** Activation feedback is delivered on the desktop UI thread.
- **FEEDBACK-001** Activation plays a short system sound and displays a red, yellow, and blue animated halo at the current pointer location.
- **FEEDBACK-002** The halo is temporary, does not move the native pointer, and does not take focus.
- **FEEDBACK-003** The overlay allows mouse input to pass through to the underlying application.
- **FEEDBACK-004** Until voice capture is implemented, the overlay says that voice interaction is not connected.
- **HOTKEY-005** The user can disable the gesture in Settings. The current implementation requires a restart for the saved value to take effect.

## Acceptance criteria

- Two left Ctrl taps within the threshold produce one sound and one animation.
- A right Ctrl tap, a held left Ctrl, or taps outside the threshold do not activate Munshi.
- The activation overlay does not prevent a click on the app beneath it.
- Disabling the gesture and restarting Munshi prevents activation feedback.
- No API key, screen capture, microphone input, or other key event is read during activation.

## Module boundaries

- `src/desktop_agent/platform/windows/hotkey_listener.py`: low-scope global key listener.
- `src/desktop_agent/platform/windows/activation_overlay.py`: pointer-position feedback overlay and system sound.
- `src/desktop_agent/app.py`: connects the platform listener to the UI signal.
- `src/desktop_agent/ui/settings_window.py`: supported gesture selection and restart guidance.
