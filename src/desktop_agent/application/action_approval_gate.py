"""Enforce the selected approval mode before desktop side effects."""

from threading import Event, Lock, local

from desktop_agent.application.errors import UserInterruptedPointerMove
from desktop_agent.domain.action_approval import (
    ActionAssessment,
    ActionEffect,
    ApprovalDecision,
    ApprovalMode,
    decide_approval,
)


class ActionApprovalGate:
    """Serialize decisions and stop the request when an action is denied."""

    def __init__(self, mode_provider, ask, cancel_event, restore_focus=None, audit=None, session_changed=None) -> None:
        self._mode_provider = mode_provider
        self._ask = ask
        self._cancel_event = cancel_event
        self._restore_focus = restore_focus
        self._audit = audit
        self._lock = Lock()
        self._local = local()
        self._session_allowed = Event()
        self._session_changed = session_changed

    def reset_session(self) -> None:
        """Return to the saved approval mode without changing the setting."""
        if self._session_allowed.is_set():
            self._session_allowed.clear()
            if self._session_changed is not None:
                self._session_changed(False)

    def require(self, title: str, detail: str) -> None:
        if getattr(self._local, "restoring_focus", False):
            return
        if self._cancel_event.is_set():
            raise UserInterruptedPointerMove("The request was cancelled.")
        mode = ApprovalMode(self._mode_provider())
        assessment = ActionAssessment(frozenset({ActionEffect.UNKNOWN}))
        if decide_approval(mode, assessment) is ApprovalDecision.ALLOW:
            self._record("approval_auto_allowed", title)
            return
        while not self._lock.acquire(timeout=0.1):
            if self._cancel_event.is_set():
                raise UserInterruptedPointerMove("The request was cancelled.")
        try:
            if self._cancel_event.is_set():
                raise UserInterruptedPointerMove("The request was cancelled.")
            if self._session_allowed.is_set():
                self._record("approval_session_allowed", title)
                return
            self._record("approval_requested", title)
            try:
                accepted, previous_foreground = self._ask(title, detail, self._cancel_event)
            except Exception as exc:
                self._cancel_event.set()
                self._record("approval_prompt_failed", title)
                raise UserInterruptedPointerMove("The approval prompt failed.") from exc
            if not accepted or self._cancel_event.is_set():
                self._record("approval_denied", title)
                self._cancel_event.set()
                raise UserInterruptedPointerMove("The action was not approved.")
            if self._restore_focus is not None and previous_foreground is not None:
                self._local.restoring_focus = True
                try:
                    try:
                        restored = self._restore_focus(previous_foreground)
                    except Exception:
                        restored = False
                finally:
                    self._local.restoring_focus = False
                if not restored:
                    self._record("approval_focus_restore_failed", title)
                    self._cancel_event.set()
                    raise UserInterruptedPointerMove("The target window could not be restored.")
            self._record("approval_granted", title)
            if accepted == "session":
                self._session_allowed.set()
                if self._session_changed is not None:
                    self._session_changed(True)
        finally:
            self._lock.release()

    def _record(self, event: str, title: str) -> None:
        if self._audit is not None:
            try:
                self._audit(event, action=title)
            except Exception:
                pass
