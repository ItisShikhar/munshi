"""Listen locally through the Windows speech recognizer while wake mode is enabled."""

import io
import re
import wave
from threading import Event

from PySide6.QtCore import QThread, Signal

_WAKE = re.compile(r"^hey[ ,]+munshi\b[ ,.!?:]*", re.IGNORECASE)


def wake_command(text: str) -> tuple[bool, str]:
    text = text.strip()
    match = _WAKE.match(text)
    return (True, text[match.end():].strip()) if match else (False, "")


_REPLY_CONTROLS = ("quiet", "shush", "done reading", "hide the output")


def configure_wake_grammar(context, *, controls_only: bool):
    """Activate only the wake phrase and local reply-control phrases."""
    grammar = context.CreateGrammar(1)
    rule_name = "munshiVoiceControls"
    rule = grammar.Rules.Add(rule_name, 33, 1)  # top-level, dynamic
    initial = rule.InitialState
    for command in _REPLY_CONTROLS:
        initial.AddWordTransition(None, command)
    if not controls_only:
        context.RetainedAudio = 1
        tail = rule.AddState()
        tail.AddSpecialTransition(None, 1)  # wildcard: retain the audio without guessing its words
        initial.AddWordTransition(tail, "Hey Munshi")
        initial.AddWordTransition(None, "Hey Munshi")
    grammar.Rules.Commit()
    grammar.CmdSetRuleState(rule_name, 1)
    return grammar, rule_name


def wake_tail_audio(result) -> bytes:
    elements = result.PhraseInfo.Elements.Count
    if elements <= 2:
        return b""
    tail = result.Audio(2, elements - 2)
    fmt = tail.Format.GetWaveFormatEx()
    if fmt.FormatTag != 1:
        return b""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(fmt.Channels)
        output.setsampwidth(fmt.BitsPerSample // 8)
        output.setframerate(fmt.SamplesPerSec)
        output.writeframes(bytes(tail.GetData()))
    return buffer.getvalue()


class WakeListener(QThread):
    recognized = Signal(str)
    wake_detected = Signal(bytes)
    ready = Signal()
    unavailable = Signal()

    def __init__(self, *, controls_only: bool = False) -> None:
        super().__init__()
        self._stop = Event()
        self._controls_only = controls_only

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        worker = self
        recognizer = context = grammar = events = None

        class RecognitionEvents:
            def OnRecognition(self, _stream, _position, _type, result):
                if worker._stop.is_set():
                    return
                result = win32com.client.Dispatch(result)
                if result.PhraseInfo.Rule.Confidence < 0:
                    return
                text = result.PhraseInfo.GetText()
                if text.strip().rstrip(".!?").casefold() in _REPLY_CONTROLS:
                    worker.recognized.emit(text)
                elif not worker._controls_only and wake_command(text)[0]:
                    try:
                        audio = wake_tail_audio(result)
                    except Exception:
                        audio = b""
                    worker.wake_detected.emit(audio)

        try:
            recognizer = win32com.client.Dispatch("SAPI.SpInprocRecognizer")
            inputs = recognizer.GetAudioInputs()
            if not inputs.Count or not recognizer.GetRecognizers().Count:
                self.unavailable.emit()
                return
            recognizer.AudioInput = inputs.Item(0)
            context = recognizer.CreateRecoContext()
            events = win32com.client.WithEvents(context, RecognitionEvents)
            grammar, rule_name = configure_wake_grammar(context, controls_only=self._controls_only)
            self.ready.emit()
            while not self._stop.wait(0.025):
                pythoncom.PumpWaitingMessages()
        except Exception:
            if not self._stop.is_set():
                self.unavailable.emit()
        finally:
            if grammar is not None:
                try:
                    grammar.CmdSetRuleState(rule_name, 0)
                except Exception:
                    pass
            if events is not None:
                events.close()
            del events, grammar, context, recognizer
            pythoncom.CoUninitialize()
