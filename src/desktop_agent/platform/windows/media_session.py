"""Read Windows media sessions and conservatively confirm requested playback."""

import asyncio
import unicodedata


def _words(value: str) -> set[str]:
    text = unicodedata.normalize("NFKC", value).casefold()
    return {word for word in "".join(c if c.isalnum() else " " for c in text).split() if word}


def assess_sessions(sessions, app, query):
    app_key = "".join(c for c in app.casefold() if c.isalnum())
    # A browser's Windows media session can use its short product name.
    app_keys = {
        "googlechrome": ("googlechrome", "chrome"),
        "microsoftedge": ("microsoftedge", "msedge"),
        "mozillafirefox": ("mozillafirefox", "firefox"),
    }.get(app_key, (app_key,))
    terms = _words(query) - {"by"}
    if len(app_key) < 3 or not terms:
        return {"status": "unavailable", "reason": "missing_app_or_title", "sessions": sessions}
    candidates = [
        session for session in sessions
        if any(key in "".join(c for c in session["app_id"].casefold() if c.isalnum()) for key in app_keys)
    ]
    if not candidates:
        return {"status": "unavailable", "reason": "no_matching_app_session", "sessions": sessions}
    matches = [
        s
        for s in candidates
        if terms <= (_words(s["title"]) | _words(s["artist"])) and bool(terms & _words(s["title"]))
    ]
    if len(matches) > 1:
        return {"status": "ambiguous", "reason": "multiple_matching_sessions", "sessions": sessions}
    if not matches:
        return {
            "status": "ambiguous",
            "reason": "requested_media_not_identified",
            "sessions": sessions,
        }
    if matches[0]["playback_status"] != "playing":
        return {
            "status": "not_playing",
            "reason": "matching_session_not_playing",
            "sessions": sessions,
        }
    return {"status": "confirmed", "reason": "matching_session_playing", "sessions": sessions}


class WindowsMediaSessionVerifier:
    def control(self, app_id: str, action: str, position_seconds: float | None = None):
        if not app_id.strip():
            return {
                "status": "unavailable",
                "reason": "missing_app_id",
                "accepted": None,
                "observed": None,
            }
        if action not in {"play", "pause", "next", "previous", "seek"}:
            raise ValueError("unsupported_media_action")
        if (action == "seek") != (position_seconds is not None):
            raise ValueError("invalid_seek_position")
        try:
            return asyncio.run(
                asyncio.wait_for(
                    self._control(app_id, action, position_seconds),
                    timeout=5.0,
                )
            )
        except TimeoutError:
            return {
                "status": "unknown",
                "reason": "media_command_timed_out",
                "accepted": None,
                "observed": None,
            }
        except Exception as exc:
            return {
                "status": "unknown",
                "reason": type(exc).__name__,
                "accepted": None,
                "observed": None,
            }

    async def _control(self, app_id, action, position_seconds):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

        manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        sessions = [
            s
            for s in manager.get_sessions()
            if s.source_app_user_model_id.casefold() == app_id.casefold()
        ]
        if len(sessions) != 1:
            return {
                "status": "unavailable",
                "reason": "session_missing_or_ambiguous",
                "accepted": None,
                "observed": None,
            }
        session = sessions[0]
        methods = {
            "play": "try_play_async",
            "pause": "try_pause_async",
            "next": "try_skip_next_async",
            "previous": "try_skip_previous_async",
            "seek": "try_change_playback_position_async",
        }
        method = getattr(session, methods[action])
        accepted = bool(
            await method(int(position_seconds * 10_000_000)) if action == "seek" else await method()
        )
        observed = None
        try:
            await asyncio.sleep(0.5)
            media = await session.try_get_media_properties_async()
            playback = session.get_playback_info().playback_status
            timeline = session.get_timeline_properties()
            observed = {
                "title": media.title or "",
                "artist": media.artist or "",
                "playback_status": getattr(playback, "name", str(playback)).lower(),
                "position_seconds": timeline.position.total_seconds(),
            }
        except Exception:
            pass
        return {
            "status": "accepted" if accepted else "rejected",
            "reason": "command_result",
            "accepted": accepted,
            "observed": observed,
        }

    def observe(self, app: str, query: str, timeout_seconds: float = 1.0):
        try:
            return asyncio.run(asyncio.wait_for(self._observe(app, query), timeout=timeout_seconds))
        except TimeoutError:
            return {"status": "timed_out", "reason": "media_query_timeout", "sessions": []}
        except Exception as exc:
            code = getattr(exc, "winerror", None)
            if code is None and getattr(exc, "args", None):
                code = exc.args[0] if isinstance(exc.args[0], int) else None
            if isinstance(code, int) and (code & 0xFFFFFFFF) == 0x80070424:
                return {
                    "status": "unavailable",
                    "reason": "windows_media_service_missing",
                    "sessions": [],
                }
            if isinstance(exc, ImportError):
                return {
                    "status": "unavailable",
                    "reason": "media_dependency_missing",
                    "sessions": [],
                }
            return {"status": "unavailable", "reason": type(exc).__name__, "sessions": []}

    async def _observe(self, app, query):
        return assess_sessions(await self._read_sessions(), app, query)

    def list_sessions(self):
        try:
            sessions = asyncio.run(asyncio.wait_for(self._read_sessions(), timeout=1.0))
            return {"status": "observed", "reason": "sessions_read", "sessions": sessions}
        except Exception as exc:
            return {"status": "unavailable", "reason": type(exc).__name__, "sessions": []}

    async def _read_sessions(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

        manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        sessions = []
        for session in manager.get_sessions():
            media = await session.try_get_media_properties_async()
            playback = session.get_playback_info().playback_status
            timeline = session.get_timeline_properties()
            sessions.append(
                {
                    "app_id": session.source_app_user_model_id,
                    "title": media.title or "",
                    "artist": media.artist or "",
                    "playback_status": getattr(playback, "name", str(playback)).lower(),
                    "position_seconds": timeline.position.total_seconds(),
                }
            )
        return sessions

    def verify(self, plan):
        if not plan.allow_media_playback or not plan.playback_is_complete_goal:
            return {
                "status": "unavailable",
                "reason": "playback_not_completion_goal",
                "sessions": [],
            }
        return self.observe(plan.application_reference or "", plan.prepared_text or "")

    def is_playing(self, plan):
        return self.verify(plan)["status"] == "confirmed"
