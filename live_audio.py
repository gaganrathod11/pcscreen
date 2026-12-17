import asyncio
import queue as thread_queue
import threading
import time

import numpy as np
import sounddevice as sd

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    pyaudio = None


class LiveMic:
    """Captures PC system audio (WASAPI loopback / Stereo Mix) or microphone and serves 48 kHz chunks."""

    CHUNK_SECONDS = 0.03  # 30 ms chunks for low-latency real-time effects & streaming
    TARGET_RATE = 48000  # 48 kHz output rate

    def __init__(self, mic, voice_changer=None):
        self.mic = mic
        self.voice_changer = voice_changer
        self.source = "system"
        self.chunks = {}          # seq -> bytes (int16 PCM @ 48 kHz)
        self.next_seq = 0
        self.oldest_seq = 0
        self.frames_served = 0
        self.rate = self.TARGET_RATE
        self.device_rate = None
        self.device_channels = 1
        self._in_q = thread_queue.Queue(maxsize=200)
        self._buffer = np.zeros(0, dtype="float32")
        self._stream = None       # sounddevice InputStream
        self._pa = None           # PyAudioWPatch instance
        self._pa_stream = None    # PyAudioWPatch stream
        self._bridge_mode = False
        self._active = False
        self._lock = threading.Lock()
        self.last_poll = 0
        if self.voice_changer is not None and hasattr(self.voice_changer, "set_live_audio_bridge"):
            self.voice_changer.set_live_audio_bridge(self._on_bridge_pcm, self._on_bridge_mode_change)

    def _on_bridge_pcm(self, pcm_bytes: bytes):
        with self._lock:
            if not (self._active and self._bridge_mode and self.source == "system"):
                return
            seq = self.next_seq
            self.chunks[seq] = pcm_bytes
            self.next_seq += 1
            if self.next_seq - self.oldest_seq > 150:
                self.chunks.pop(self.oldest_seq, None)
                self.oldest_seq += 1

    def _on_bridge_mode_change(self, bridge_active: bool):
        with self._lock:
            if not (self._active and self.source == "system"):
                return
            if bridge_active == self._bridge_mode:
                return
            if bridge_active:
                self._stop_capture_handles_unlocked()
                self._bridge_mode = True
                self.device_rate = self.TARGET_RATE
                self.device_channels = 1
                self.chunks = {}
                self.next_seq = 0
                self.oldest_seq = 0
            else:
                self._bridge_mode = False
                self._buffer = np.zeros(0, dtype="float32")
                self.chunks = {}
                self.next_seq = 0
                self.oldest_seq = 0
                self._start_wasapi_loopback() or self._start_stereo_mix()

    def _find_stereo_mix(self):
        """Find an enabled Stereo Mix input device as fallback if WASAPI loopback is unavailable."""
        devices = sd.query_devices()
        # Prefer WASAPI Stereo Mix (hostapi name contains WASAPI), then any Stereo Mix
        best = None
        for i, dev in enumerate(devices):
            if "stereo mix" in dev["name"].lower() and dev["max_input_channels"] > 0:
                if best is None:
                    best = (i, dev)
                if int(dev["default_samplerate"]) == self.TARGET_RATE:
                    return i, dev
        return best if best is not None else (None, None)

    def start(self, source="system"):
        source = "mic" if source == "mic" else "system"
        with self._lock:
            if self._active and self.source == source:
                return True
            if self._active:
                self._stop_unlocked()

            self.source = source
            self.chunks = {}
            self.next_seq = 0
            self.oldest_seq = 0
            self._buffer = np.zeros(0, dtype="float32")
            while not self._in_q.empty():
                try:
                    self._in_q.get_nowait()
                except thread_queue.Empty:
                    break

            started = False
            self._bridge_mode = False
            if source == "system":
                if self.voice_changer is not None and hasattr(self.voice_changer, "is_bridge_active") and self.voice_changer.is_bridge_active():
                    self._bridge_mode = True
                    self.device_rate = self.TARGET_RATE
                    self.device_channels = 1
                    started = True
                else:
                    started = self._start_wasapi_loopback() or self._start_stereo_mix()
            else:
                started = self._start_mic()

            if not started:
                return False

            self._active = True
            self.last_poll = time.time()
            threading.Thread(target=self._watchdog, daemon=True).start()
            return True

    def _start_wasapi_loopback(self):
        if pyaudio is None:
            return False
        p = None
        try:
            p = pyaudio.PyAudio()
            lb = p.get_default_wasapi_loopback()
            if not lb:
                p.terminate()
                return False
            ch = max(1, int(lb["maxInputChannels"]))
            rate = int(lb["defaultSampleRate"])
            self.device_channels = ch
            self.device_rate = rate

            def _cb(in_data, frame_count, time_info, status):
                if in_data and not self._in_q.full():
                    arr = np.frombuffer(in_data, dtype=np.int16)
                    if ch > 1:
                        arr = arr.reshape(-1, ch).mean(axis=1)
                    mono = (arr.astype(np.float32) / 32768.0)
                    self._in_q.put_nowait(mono)
                return (None, pyaudio.paContinue)

            stream = p.open(
                format=pyaudio.paInt16,
                channels=ch,
                rate=rate,
                input=True,
                input_device_index=lb["index"],
                frames_per_buffer=max(256, int(rate * 0.02)),
                stream_callback=_cb,
            )
            stream.start_stream()
            self._pa = p
            self._pa_stream = stream
            print(f"Live system audio (WASAPI loopback): {lb['name']} @ {rate} Hz, {ch}ch")
            return True
        except Exception as e:
            print("WASAPI loopback start failed:", e)
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass
            return False

    def _start_stereo_mix(self):
        idx, dev = self._find_stereo_mix()
        if idx is None:
            return False
        try:
            self.device_rate = int(dev["default_samplerate"])
            self.device_channels = 1
            self._stream = sd.InputStream(
                samplerate=self.device_rate,
                channels=1,
                dtype="float32",
                blocksize=0,
                device=idx,
                callback=self._on_sd_audio,
            )
            self._stream.start()
            print(f"Live system audio (Stereo Mix): {dev['name']} @ {self.device_rate} Hz")
            return True
        except Exception as e:
            print("Stereo Mix start failed:", e)
            self._stream = None
            return False

    def _start_mic(self):
        if not self.mic.find_microphone():
            return False
        try:
            dev = self.mic.device_index
            in_dev = sd.query_devices(dev)
            self.device_rate = int(in_dev["default_samplerate"])
            self.device_channels = 1
            self._stream = sd.InputStream(
                samplerate=self.device_rate,
                channels=1,
                dtype="float32",
                blocksize=0,
                device=dev,
                callback=self._on_sd_audio,
            )
            self._stream.start()
            print(f"Live mic: capture started (device rate {self.device_rate})")
            return True
        except Exception as e:
            print("Live mic start failed:", e)
            self._stream = None
            return False

    def _on_sd_audio(self, indata, frames, time_info, status):
        if not self._in_q.full():
            self._in_q.put_nowait(indata.reshape(-1).copy())

    def pump(self):
        """Convert captured audio into numbered 48 kHz mono int16 chunks."""
        if not self.device_rate:
            return
        while True:
            try:
                raw = self._in_q.get_nowait()
            except thread_queue.Empty:
                break
            self._buffer = np.concatenate([self._buffer, raw.reshape(-1)])
            need = int(self.device_rate * self.CHUNK_SECONDS)
            while self._buffer.shape[0] >= need:
                piece = self._buffer[:need]
                self._buffer = self._buffer[need:]
                if self.device_rate == self.TARGET_RATE:
                    down = piece
                else:
                    n_out = int(len(piece) * self.TARGET_RATE / self.device_rate)
                    down = np.interp(
                        np.linspace(0, len(piece) - 1, n_out),
                        np.arange(len(piece)),
                        piece,
                    ).astype(np.float32)
                if self.source == "system" and self.voice_changer is not None:
                    down = self.voice_changer.process_system_f32(down, self.TARGET_RATE)
                pcm = np.clip(down * 32767, -32768, 32767).astype(np.int16)
                seq = self.next_seq
                self.chunks[seq] = pcm.tobytes()
                self.next_seq += 1
                if self.next_seq - self.oldest_seq > 150:
                    self.chunks.pop(self.oldest_seq, None)
                    self.oldest_seq += 1

    async def get_chunk(self, seq, timeout=2.0):
        """Wait for chunk `seq`. Return (served_seq, bytes) or (None, None)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._active:
                return None, None
            self.pump()
            self.last_poll = time.time()
            if self.chunks:
                oldest = min(self.chunks)
                if seq in self.chunks:
                    served = seq
                    self.frames_served += 1
                    return served, self.chunks[seq]
                if seq < oldest:
                    served = oldest
                    self.frames_served += 1
                    return served, self.chunks[oldest]
            await asyncio.sleep(0.02)
        return None, None

    def _watchdog(self):
        """Release audio capture if nobody polls/listens for 30s."""
        while True:
            time.sleep(10)
            with self._lock:
                if not self._active:
                    break
                if time.time() - self.last_poll > 30:
                    print("Live audio: no listener for 30s - auto-stopped")
                    self._stop_unlocked()
                    break

    def _stop_capture_handles_unlocked(self):
        if self._pa_stream is not None:
            try:
                self._pa_stream.stop_stream()
                self._pa_stream.close()
            except Exception:
                pass
            self._pa_stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _stop_unlocked(self):
        self._active = False
        self._bridge_mode = False
        self._stop_capture_handles_unlocked()
        self.chunks = {}
        self.next_seq = 0
        self.oldest_seq = 0
        self._buffer = np.zeros(0, dtype="float32")

    def stop(self):
        with self._lock:
            self._stop_unlocked()
        print("Live audio: stopped and released.")
