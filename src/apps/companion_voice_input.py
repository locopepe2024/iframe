"""Per-call audio input. Feed only authorized, mono 16 kHz PCM16 frames."""

import asyncio
from collections import deque
from uuid import uuid4


class VoiceInput:
    def __init__(self, *, authorized, speech, recognize, submit):
        self.authorized = authorized
        self.speech = speech
        self.recognize = recognize
        self.submit = submit
        self.closed = False
        self.prefix = deque(maxlen=10)
        self.frames = []
        self.voiced = 0
        self.quiet = 0
        self.discarding = False
        self.lock = asyncio.Lock()

    def close(self):
        self.closed = True
        self.prefix.clear()
        self.frames.clear()

    def active(self):
        if self.closed or not self.authorized():
            self.close()
            return False
        return True

    def feed(self, pcm: bytes, on_interrupt=None):
        if not self.active():
            return None
        if len(pcm) != 640:
            raise ValueError('Expected 20 ms of mono PCM16 at 16 kHz')
        speaking = self.speech(pcm, 16000)
        self.quiet = 0 if speaking else self.quiet + 1
        if self.discarding:
            self.discarding = self.quiet < 20
            return None
        if not self.frames:
            if not speaking:
                self.prefix.append(pcm)
                return None
            self.frames.extend(self.prefix)
            self.prefix.clear()
        self.frames.append(pcm)
        self.voiced += int(speaking)
        if speaking and self.voiced == 30 and on_interrupt is not None:
            on_interrupt()
        if len(self.frames) > 1500:
            self.frames.clear()
            self.voiced = 0
            self.discarding = True
            raise ValueError('Voice turn exceeded 30 seconds; please repeat in shorter phrases')
        if self.quiet < 25:
            return None
        frames, self.frames = self.frames, []
        voiced, self.voiced = self.voiced, 0
        if voiced < 6:
            return None
        return self._finish(b''.join(frames))

    async def _finish(self, audio):
        async with self.lock:
            if not self.active():
                return None
            text = (await asyncio.to_thread(self.recognize, audio)).strip()
            if not text or not self.active():
                return None
            receipt = await self.submit(operation_id=str(uuid4()), text=text)
            return receipt if self.active() else None


async def receive_voice(track, voice, deliver, on_interrupt=None):
    from av import AudioResampler
    from aiortc.mediastreams import MediaStreamError

    resampler = AudioResampler(format='s16', layout='mono', rate=16000, frame_size=320)
    pending = deque()
    receiving = None
    try:
        while voice.active():
            if receiving is None:
                receiving = asyncio.create_task(track.recv())
            await asyncio.wait([receiving, *list(pending)[:1]], timeout=0.25,
                               return_when=asyncio.FIRST_COMPLETED)
            if not voice.active():
                break
            if receiving.done() and receiving.exception():
                if isinstance(receiving.exception(), MediaStreamError):
                    break
                receiving.result()
            while pending and pending[0].done() and voice.active():
                receipt = pending.popleft().result()
                if receipt is not None:
                    await deliver(receipt)
            if not receiving.done():
                continue
            frame = receiving.result()
            receiving = None
            for chunk in resampler.resample(frame):
                if not voice.active():
                    return
                final = voice.feed(bytes(chunk.planes[0])[:chunk.samples * 2], on_interrupt)
                if final is not None:
                    if len(pending) >= 2:
                        final.close()
                        raise RuntimeError('Voice turn backlog exceeded')
                    pending.append(asyncio.create_task(final))
    finally:
        voice.close()
        track.stop()
        if receiving is not None:
            pending.append(receiving)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def session_submit(execute, request, authorized):
    async def submit(*, operation_id, text):
        if not authorized():
            return None
        receipt = await execute(**request, submission_id=operation_id, question=text)
        if not authorized():
            return None
        if receipt['submission_id'] != operation_id:
            raise ValueError('Unexpected voice turn receipt')
        request['revision'] = receipt['revision']
        return receipt

    request = dict(request)
    return submit


def sensevoice_input(*, recognizer, authorized, submit):
    import numpy as np
    import webrtcvad

    def recognize(audio):
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, np.frombuffer(audio, dtype='<i2').astype(np.float32) / 32768)
        recognizer.decode_stream(stream)
        return stream.result.text

    return VoiceInput(authorized=authorized, speech=webrtcvad.Vad(2).is_speech,
                      recognize=recognize, submit=submit)
