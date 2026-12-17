import asyncio
import queue as thread_queue

import numpy as np
import sounddevice as sd

try:
    from voice_changer import _find_sd_output_device, is_virtual_audio_name
except ImportError:
    _find_sd_output_device = None
    def is_virtual_audio_name(name): return "cable input" in (name or "").lower()

CHANNELS = 1


def _resolve_real_output(target_name=None):
    if target_name and _find_sd_output_device is not None:
        idx, dev = _find_sd_output_device(target_name)
        if idx is not None and dev is not None:
            return idx, dev
    default_dev = sd.query_devices(kind="output")
    if not is_virtual_audio_name(default_dev.get("name", "")):
        return None, default_dev
    for i, dev in enumerate(sd.query_devices()):
        if int(dev.get("max_output_channels", 0)) > 0 and not is_virtual_audio_name(dev.get("name", "")):
            return i, dev
    return None, default_dev


class SpeakerPlayer:
    """Plays received audio on the real PC speakers (never routes into VB-Cable virtual input)."""

    def __init__(self, target_device_name=None):
        dev_idx, out_dev = _resolve_real_output(target_device_name)
        self.device_name = out_dev["name"]
        self.target_name = target_device_name or self.device_name
        self.rate = int(out_dev["default_samplerate"])
        self.channels = min(2, max(1, int(out_dev.get("max_output_channels", 1)))) if dev_idx is not None else CHANNELS
        print(f"PTT AUDIO: opening speakers '{self.device_name}' at {self.rate} Hz ({self.channels}ch)")
        self._q = thread_queue.Queue(maxsize=200)   # thread-safe by design
        self._left = np.zeros(0, dtype="int16")
        self._stream = sd.OutputStream(
            device=dev_idx,
            samplerate=self.rate,
            channels=self.channels,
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
            for c in range(self.channels):
                outdata[filled:filled + take, c] = self._left[:take]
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

    def _preferred_output_name(self):
        if self.voice_changer is not None and hasattr(self.voice_changer, "get_preferred_ptt_output_name"):
            name = self.voice_changer.get_preferred_ptt_output_name()
            if name:
                return name
        return sd.query_devices(kind="output")["name"]

    def _open_speaker_player(self):
        return SpeakerPlayer(target_device_name=self._preferred_output_name())

    def _ensure_current_output_device(self):
        if self.player is None:
            return
        try:
            pref = self._preferred_output_name()
            cur_target = getattr(self.player, "target_name", self.player.device_name)
            if pref != cur_target:
                self.player.stop()
                self.player = SpeakerPlayer(target_device_name=pref)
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
                self.player = await asyncio.to_thread(self._open_speaker_player)
            elif self.frames > 0 and self.frames % 25 == 0:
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