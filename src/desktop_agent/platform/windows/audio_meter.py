"""Observe audio session activity without inferring media identity."""

import time


def observe_process_audio(process_id: int, duration_seconds: float = 1.0):
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    except ImportError as exc:
        return {"status": "unavailable", "reason": type(exc).__name__, "sessions": []}
    sessions = []
    initialized = False
    try:
        comtypes.CoInitialize()
        initialized = True
        for session in AudioUtilities.GetAllSessions():
            if session.ProcessId != process_id:
                continue
            try:
                meter = session._ctl.QueryInterface(IAudioMeterInformation)
                sessions.append((session, meter, []))
            except Exception:
                sessions.append((session, None, []))
        if not sessions:
            return {"status": "unavailable", "reason": "no_matching_audio_session", "sessions": []}
        deadline = time.monotonic() + duration_seconds
        while True:
            for _session, meter, values in sessions:
                if meter is not None:
                    try:
                        values.append(float(meter.GetPeakValue()))
                    except Exception:
                        pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.1, remaining))
        results = [
            {
                "process_id": process_id,
                "state": int(s.State),
                "peak": max(values) if values else None,
                "samples": len(values),
            }
            for s, _meter, values in sessions
        ]
        return {
            "status": "observed" if any(r["samples"] for r in results) else "unavailable",
            "reason": "audio_signal_is_not_media_identity"
            if any(r["samples"] for r in results)
            else "session_meter_unavailable",
            "sessions": results,
        }
    except Exception as exc:
        return {"status": "unavailable", "reason": type(exc).__name__, "sessions": []}
    finally:
        if initialized:
            comtypes.CoUninitialize()
