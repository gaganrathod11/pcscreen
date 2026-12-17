import asyncio
import queue as thread_queue

import numpy as np
import sounddevice as sd

CHANNELS = 1


class SpeakerPlayer:
    """Plays received audio on the PC speakers."""

    def __init__(self):
        out_dev = sd.query_devices(kind="output")
        self.device_name = out_dev["name"]
        self.rate = int(out_dev["default_samplerate"])
        print(f"PTT AUDIO: opening speakers '{self.device_name}' at {self.rate} Hz")
        self._q = thread_queue.Queue(maxsize=200)   # thread-safe by design
        self._left = np.zeros(0, dtype="int16")
        self._stream = sd.OutputStream(
            samplerate=self.rate,
            channels=CHANNELS,
            dtype="int16",
            blocksize=max(256, int(self.rate * 0.02)),
            callback=self._on_playback,
        )
        self._stream.start()
        print("PTT AUDIO: speakers opened OK")
        self._ding()

    def _ding(self):
        t = np.linspace(0, 0.4, int(self.rate * 0.4), False)
        tone = (np.sin(2 * np.pi * 880 * t) * 0.4 * 32767).astype("int16")
        self.add_chunk(tone)

    def _on_playback(self, outdata, frames, time_info, status):
        # Runs on sounddevice's own thread. Only touches the Queue (thread-safe).
        filled = 0
        while filled < frames:
            if self._left.size == 0:
                try:
                    self._left = self._q.get_nowait()
                except thread_queue.Empty:
                    outdata[filled:] = 0
                    return
            take = min(frames - filled, self._left.size)
            outdata[filled:filled + take, 0] = self._left[:take]
            self._left = self._left[take:]
            filled += take

    def add_chunk(self, samples_int16):
        if self._q.full():
            return
        self._q.put_nowait(samples_int16)

    def play_tone(self, freq=600, seconds=2.0):
        t = np.linspace(0, seconds, int(self.rate * seconds), False)
        tone = (np.sin(2 * np.pi * freq * t) * 0.5 * 32767).astype("int16")
        self.add_chunk(tone)

    def stop(self):
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass


class PttService:
    """Receives microphone audio streamed from the browser over HTTPS."""

    def __init__(self, voice_changer=None):
        self.voice_changer = voice_changer
        self.player = None
        self._lock = asyncio.Lock()
        self.frames = 0
        self.peak = 0
        self.mic_rate = None

    def _ensure_current_output_device(self):
        if self.player is None:
            return
        try:
            cur_name = sd.query_devices(kind="output")["name"]
            if cur_name != self.player.device_name:
                self.player.stop()
                self.player = SpeakerPlayer()
        except Exception:
            pass

    async def handle_audio(self, data: bytes, mic_rate: int):
        # int16 needs whole 2-byte samples
        if len(data) % 2:
            data = data[:-1]
        if len(data) == 0:
            return
        if mic_rate <= 0:
            mic_rate = 16000

        async with self._lock:
            if self.player is None:
                # Open the speakers in a worker thread: device calls can block
                # 100-500ms, which would otherwise freeze all video streams.
                self.player = await asyncio.to_thread(SpeakerPlayer)
            elif self.frames % 25 == 0:
                await asyncio.to_thread(self._ensure_current_output_device)
            self.mic_rate = mic_rate
            arr = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
            if self.player.rate != mic_rate:
                n_out = int(len(arr) * self.player.rate / mic_rate)
                if n_out > 0:
                    arr = np.interp(
                        np.linspace(0, len(arr) - 1, n_out),
                        np.arange(len(arr)),
                        arr,
                    ).astype(np.float32)
            if self.voice_changer is not None:
                arr = self.voice_changer.process_mic_f32(arr, self.player.rate)
            out = np.clip(arr * 32767.0, -32768, 32767).astype(np.int16)
            self.player.add_chunk(out)
            self.frames += 1
            p = int(np.max(np.abs(out.astype(np.int32))) / 32767 * 100)
            if p > self.peak:
                self.peak = p
            if self.frames == 1:
                print("PTT AUDIO: [OK] FIRST sound chunk arrived from the client!")
            if self.frames % 20 == 0:
                print(f"PTT AUDIO: {self.frames} chunks flowing, loudest {self.peak}%")

    async def play_test_tone(self):
        if self.player is None:
            self.player = await asyncio.to_thread(SpeakerPlayer)
        self.player.play_tone()
        return "Test tone played through the PTT speaker path"

    async def stop(self):
        if self.player is not None:
            self.player.stop()
            self.player = None
        self.frames = 0
        self.peak = 0