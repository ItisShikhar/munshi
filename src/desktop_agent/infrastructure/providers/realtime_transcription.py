"""Live transcription sessions for OpenAI and OpenRouter's Scribe relay."""

import asyncio
import base64
import json
import logging
import queue
from urllib.parse import urlencode

import numpy as np
from PySide6.QtCore import QThread, Signal

from desktop_agent.domain.providers import Provider


class StreamingResampler:
    """Resample consecutive mono PCM16 chunks without losing chunk boundaries."""

    def __init__(self, input_rate: int, output_rate: int):
        self.input_rate = input_rate
        self.output_rate = output_rate
        self._start = 0
        self._next = 0.0
        self._previous = None

    def convert(self, data: bytes) -> bytes:
        chunk = np.frombuffer(data, dtype="<i2").astype(np.float32)
        if not chunk.size:
            return b""
        start = self._start
        self._start += len(chunk)
        if self._previous is not None:
            chunk = np.concatenate(([self._previous], chunk))
            start -= 1
        self._previous = float(chunk[-1])
        last = start + len(chunk) - 1
        step = self.input_rate / self.output_rate
        if self._next >= last:
            return b""
        positions = np.arange(self._next, last, step)
        self._next += len(positions) * step
        values = np.interp(positions - start, np.arange(len(chunk)), chunk)
        return np.clip(np.rint(values), -32768, 32767).astype("<i2").tobytes()


class RealtimeTranscriptionWorker(QThread):
    partial = Signal(str)
    completed = Signal(str)
    failed = Signal(str)
    usage = Signal(object)
    _FINISH = object()
    _CANCEL = object()

    def __init__(self, provider: Provider, model: str, key: str):
        super().__init__()
        self._provider, self._model, self._key = provider, model, key
        self._queue = queue.Queue(maxsize=4096)
        self._failed_queue = False
        self.reported_usage = False

    def push_audio(self, data: bytes, rate: int) -> None:
        try:
            self._queue.put_nowait((data, rate))
        except queue.Full:
            self._failed_queue = True

    def finish(self) -> None:
        try:
            self._queue.put_nowait(self._FINISH)
        except queue.Full:
            self._failed_queue = True
            self._queue.get_nowait()
            self._queue.put_nowait(self._FINISH)

    def cancel(self) -> None:
        try:
            self._queue.put_nowait(self._CANCEL)
        except queue.Full:
            self.requestInterruption()

    def run(self) -> None:
        try:
            result = asyncio.run(self._run_session())
            if result is not None:
                self.completed.emit(result)
        except Exception as exc:
            logging.getLogger(__name__).warning("Realtime transcription failed (%s)", type(exc).__name__)
            self.failed.emit("Live transcription unavailable. Using the recorded-audio model.")
        finally:
            self._key = ""

    async def _run_session(self):
        from websockets.asyncio.client import connect

        is_openai = self._provider is Provider.OPENAI
        target_rate = 24000 if is_openai else 16000
        if is_openai:
            url = "wss://api.openai.com/v1/realtime?intent=transcription"
        else:
            query = urlencode({"model": self._model, "audio_format": "pcm_16000", "commit_strategy": "manual"})
            url = f"wss://openrouter.ai/api/alpha/realtime?{query}"
        async with connect(url, additional_headers={"Authorization": f"Bearer {self._key}"}, open_timeout=10, close_timeout=2) as socket:
            if is_openai:
                await socket.send(json.dumps({"type": "session.update", "session": {"type": "transcription", "audio": {"input": {"format": {"type": "audio/pcm", "rate": target_rate}, "transcription": {"model": self._model}, "turn_detection": None}}}}))
            async def send_audio():
                resampler = None
                while not self.isInterruptionRequested():
                    try:
                        item = await asyncio.to_thread(self._queue.get, True, 0.1)
                    except queue.Empty:
                        continue
                    if item is self._CANCEL:
                        return False
                    if item is self._FINISH:
                        if self._failed_queue:
                            raise RuntimeError("Audio buffer overflow")
                        event = {"type": "input_audio_buffer.commit"} if is_openai else {"message_type": "input_audio_chunk", "audio_base_64": "", "commit": True, "sample_rate": target_rate}
                        await socket.send(json.dumps(event))
                        return True
                    data, rate = item
                    if resampler is None:
                        resampler = StreamingResampler(rate, target_rate)
                    if rate != resampler.input_rate:
                        raise RuntimeError("Microphone rate changed")
                    converted = resampler.convert(data)
                    if converted:
                        encoded = base64.b64encode(converted).decode("ascii")
                        event = {"type": "input_audio_buffer.append", "audio": encoded} if is_openai else {"message_type": "input_audio_chunk", "audio_base_64": encoded, "sample_rate": target_rate, "commit": False}
                        await socket.send(json.dumps(event))
                return False

            async def receive():
                parts = {}
                completed = {}
                committed = []
                target_id = None
                async for raw in socket:
                    event = json.loads(raw)
                    kind = event.get("type") if is_openai else event.get("message_type")
                    if kind in {"error", "conversation.item.input_audio_transcription.failed", "auth_error", "quota_exceeded", "rate_limited", "transcriber_error"}:
                        raise RuntimeError("Transcription provider returned an error")
                    if is_openai:
                        item_id = event.get("item_id")
                        if kind == "conversation.item.input_audio_transcription.delta" and item_id:
                            parts[item_id] = parts.get(item_id, "") + event.get("delta", "")
                            self.partial.emit(parts[item_id])
                        elif kind == "input_audio_buffer.committed":
                            target_id = item_id
                            if target_id in completed:
                                return completed[target_id]
                        elif kind == "conversation.item.input_audio_transcription.completed" and item_id:
                            if isinstance(event.get("usage"), dict):
                                self.reported_usage = True
                                self.usage.emit(event["usage"])
                            completed[item_id] = event.get("transcript", "")
                            if target_id == item_id:
                                return completed[item_id]
                    else:
                        if kind == "partial_transcript":
                            self.partial.emit(" ".join((*committed, event.get("text", ""))).strip())
                        elif kind == "committed_transcript":
                            text = event.get("text", "").strip()
                            if text:
                                committed.append(text)
                            if sender.done() and sender.result():
                                return " ".join(committed)
                raise RuntimeError("Realtime connection closed")

            sender = asyncio.create_task(send_audio())
            receiver = asyncio.create_task(receive())
            try:
                done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    return receiver.result()
                if not sender.result():
                    return None
                return await asyncio.wait_for(receiver, timeout=15)
            finally:
                sender.cancel()
                receiver.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)
