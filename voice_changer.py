import atexit
import threading
import time
from ctypes import POINTER, c_int, c_uint32, cast

import numpy as np

try:
    import comtypes
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown
except ImportError:
    comtypes = None


EFFECT_IDS = ("none", "chipmunk", "deep", "robot", "echo", "mouse", "demon")


class _EffectState:
    """Per-direction continuous DSP ring buffers and phase accumulators (thread-owned)."""

    RING_SIZE = 16384       # ~341 ms @ 48 kHz
    DELAY_BUF_SIZE = 32768  # ~682 ms @ 48 kHz

    def __init__(self):
        self.sample_rate = 0
        self.ring = np.zeros(self.RING_SIZE, dtype=np.float32)
        self.ring_wr = 0
        self.pitch_phase = 0.0
        self.lfo_phase = 0.0
        self.robot_phase = 0.0
        self.delay_buf = np.zeros(self.DELAY_BUF_SIZE, dtype=np.float32)
        self.delay_wr = 0
        self.fir_tail = np.zeros(4, dtype=np.float32)

    def reset_for_rate(self, sr: int) -> None:
        if self.sample_rate == sr:
            return
        self.sample_rate = sr
        self.ring.fill(0.0)
        self.ring_wr = 0
        self.pitch_phase = 0.0
        self.lfo_phase = 0.0
        self.robot_phase = 0.0
        self.delay_buf.fill(0.0)
        self.delay_wr = 0
        self.fir_tail.fill(0.0)


def _apply_fir_stateful(x: np.ndarray, kernel: np.ndarray, state: _EffectState) -> np.ndarray:
    """Chunk-continuous 5-tap FIR filter in C-speed numpy (zero boundary clicks)."""
    n = len(x)
    if n == 0:
        return x
    pad = len(kernel) - 1
    tail = state.fir_tail[-pad:]
    combined = np.concatenate([tail, x])
    if n >= pad:
        state.fir_tail[:] = x[-pad:]
    else:
        state.fir_tail[:] = combined[-pad:]
    # 'valid' over (n + pad) with kernel len (pad + 1) yields exact length n
    return np.convolve(combined, kernel, mode="valid").astype(np.float32)


def _pitch_shift_chunk(
    x: np.ndarray,
    sr: int,
    pitch_factor: float,
    state: _EffectState,
    vibrato_depth: float = 0.0,
    vibrato_hz: float = 5.5,
) -> np.ndarray:
    """
    Click-free vectorized dual-tap OLA pitch shifter using a circular ring buffer.
    Output length strictly matches input length `len(x)` (zero drift / zero stutter).
    """
    n = len(x)
    if n == 0:
        return x

    ring = state.ring
    rmask = state.RING_SIZE - 1  # RING_SIZE is power of 2
    wr0 = state.ring_wr

    # Write input chunk into circular buffer
    write_idx = (wr0 + np.arange(n)) & rmask
    ring[write_idx] = x
    state.ring_wr = int((wr0 + n) & rmask)

    grain_len = max(256.0, float(int(sr * 0.042)))  # ~42 ms Hann crossfade grain

    if vibrato_depth > 0.0:
        t_idx = np.arange(n, dtype=np.float64)
        lfo = np.sin(state.lfo_phase + (2.0 * np.pi * vibrato_hz / sr) * t_idx)
        state.lfo_phase = float((state.lfo_phase + (2.0 * np.pi * vibrato_hz / sr) * n) % (2.0 * np.pi))
        alpha = pitch_factor + vibrato_depth * lfo
        # Phase step per sample is (1 - alpha) / grain_len (negative when pitching up)
        step = (1.0 - alpha) / grain_len
        phases = state.pitch_phase + np.cumsum(step)
        state.pitch_phase = float(phases[-1] % 1.0)
        p1 = np.mod(phases, 1.0)
    else:
        step = (1.0 - pitch_factor) / grain_len
        sample_offsets = np.arange(1, n + 1, dtype=np.float64)
        phases = state.pitch_phase + step * sample_offsets
        state.pitch_phase = float(phases[-1] % 1.0)
        p1 = np.mod(phases, 1.0)

    p2 = np.mod(p1 + 0.5, 1.0)
    # Keep a small safety guard offset (>= 4 samples) so linear interp never reads ahead of write_idx
    d1 = 4.0 + p1 * grain_len
    d2 = 4.0 + p2 * grain_len

    # Output sample i corresponds to write position (wr0 + i)
    base_pos = wr0 + np.arange(n, dtype=np.float64)
    rp1 = base_pos - d1
    rp2 = base_pos - d2

    i1_0 = np.floor(rp1).astype(np.int64) & rmask
    i1_1 = (i1_0 + 1) & rmask
    f1 = (rp1 - np.floor(rp1)).astype(np.float32)
    s1 = ring[i1_0] * (1.0 - f1) + ring[i1_1] * f1

    i2_0 = np.floor(rp2).astype(np.int64) & rmask
    i2_1 = (i2_0 + 1) & rmask
    f2 = (rp2 - np.floor(rp2)).astype(np.float32)
    s2 = ring[i2_0] * (1.0 - f2) + ring[i2_1] * f2

    # Complementary raised-cosine weights always sum to 1.0
    w1 = (0.5 - 0.5 * np.cos(2.0 * np.pi * p1)).astype(np.float32)
    w2 = 1.0 - w1
    return (s1 * w1 + s2 * w2).astype(np.float32)


def _echo_delay_chunk(
    x: np.ndarray,
    sr: int,
    delay_ms: float,
    feedback: float,
    wet: float,
    state: _EffectState,
) -> np.ndarray:
    """Block-vectorized delay + feedback line accurate across 20-80ms chunks (delay_ms > chunk)."""
    n = len(x)
    if n == 0:
        return x
    buf = state.delay_buf
    dmask = state.DELAY_BUF_SIZE - 1
    delay_samples = max(64, min(state.DELAY_BUF_SIZE - n - 4, int(sr * delay_ms / 1000.0)))
    wr0 = state.delay_wr

    # For n <= delay_samples, read positions never overlap write positions in the same call.
    pos = 0
    out = np.empty(n, dtype=np.float32)
    while pos < n:
        step = min(delay_samples, n - pos)
        cur_wr = wr0 + pos
        wr_idx = (cur_wr + np.arange(step)) & dmask
        rd_idx = (cur_wr - delay_samples + np.arange(step)) & dmask
        delayed = buf[rd_idx]
        seg = x[pos:pos + step]
        buf[wr_idx] = np.tanh(seg + delayed * feedback)
        out[pos:pos + step] = seg + delayed * wet
        pos += step

    state.delay_wr = int((wr0 + n) & dmask)
    return out


def _robot_chunk(x: np.ndarray, sr: int, state: _EffectState, mod_hz: float = 65.0) -> np.ndarray:
    """Continuous-phase ring modulation + short 8ms metallic comb resonance."""
    n = len(x)
    if n == 0:
        return x
    t_idx = np.arange(n, dtype=np.float64)
    w = 2.0 * np.pi * mod_hz / sr
    carrier = np.sin(state.robot_phase + w * t_idx).astype(np.float32)
    state.robot_phase = float((state.robot_phase + w * n) % (2.0 * np.pi))

    ring_mod = x * carrier
    # Subtle 7 ms comb delay on delay_buf for robotic metallic sheen
    buf = state.delay_buf
    dmask = state.DELAY_BUF_SIZE - 1
    comb_delay = max(48, min(512, int(sr * 0.007)))
    wr0 = state.delay_wr
    pos = 0
    comb = np.empty(n, dtype=np.float32)
    while pos < n:
        step = min(comb_delay, n - pos)
        cur_wr = wr0 + pos
        wr_idx = (cur_wr + np.arange(step)) & dmask
        rd_idx = (cur_wr - comb_delay + np.arange(step)) & dmask
        delayed = buf[rd_idx]
        seg = ring_mod[pos:pos + step]
        buf[wr_idx] = np.tanh(seg + delayed * 0.35)
        comb[pos:pos + step] = seg * 0.72 + delayed * 0.42
        pos += step
    state.delay_wr = int((wr0 + n) & dmask)
    # Keep slight dry/carrier clarity
    return np.tanh(comb * 1.15).astype(np.float32)


def _reverb_taps_chunk(x: np.ndarray, sr: int, state: _EffectState) -> np.ndarray:
    """Lightweight multi-tap early reflections layered on top of Demon effect."""
    n = len(x)
    if n == 0:
        return x
    buf = state.delay_buf
    dmask = state.DELAY_BUF_SIZE - 1
    wr0 = state.delay_wr
    t1 = max(64, int(sr * 0.029))
    t2 = max(96, int(sr * 0.047))
    r1 = buf[(wr0 - t1 + np.arange(n)) & dmask]
    r2 = buf[(wr0 - t2 + np.arange(n)) & dmask]
    return (x + 0.22 * r1 + 0.16 * r2).astype(np.float32)


# Light formant / tone-shaping kernels
_BRIGHT_KERNEL = np.array([-0.14, -0.26, 1.80, -0.26, -0.14], dtype=np.float32)
_DARK_KERNEL = np.array([0.16, 0.22, 0.24, 0.22, 0.16], dtype=np.float32)


def process_effect_chunk(samples_f32: np.ndarray, sr: int, effect: str, state: _EffectState) -> np.ndarray:
    """Process a mono float32 chunk in [-1, 1] using the chosen effect cleanly and fast."""
    if effect == "none" or samples_f32.size == 0 or sr <= 0:
        return samples_f32
    state.reset_for_rate(sr)
    x = np.asarray(samples_f32, dtype=np.float32).reshape(-1)

    if effect == "chipmunk":
        shifted = _pitch_shift_chunk(x, sr, 1.55, state)
        return np.clip(_apply_fir_stateful(shifted, _BRIGHT_KERNEL, state), -1.0, 1.0)
    if effect == "deep":
        shifted = _pitch_shift_chunk(x, sr, 0.70, state)
        return np.clip(_apply_fir_stateful(shifted, _DARK_KERNEL, state), -1.0, 1.0)
    if effect == "robot":
        return np.clip(_robot_chunk(x, sr, state, mod_hz=65.0), -1.0, 1.0)
    if effect == "echo":
        return np.clip(_echo_delay_chunk(x, sr, delay_ms=200.0, feedback=0.40, wet=0.55, state=state), -1.0, 1.0)
    if effect == "mouse":
        shifted = _pitch_shift_chunk(x, sr, 1.72, state, vibrato_depth=0.055, vibrato_hz=5.5)
        return np.clip(_apply_fir_stateful(shifted, _BRIGHT_KERNEL, state) * 1.05, -1.0, 1.0)
    if effect == "demon":
        shifted = _pitch_shift_chunk(x, sr, 0.65, state)
        dark = _apply_fir_stateful(shifted, _DARK_KERNEL, state)
        echoed = _echo_delay_chunk(dark, sr, delay_ms=175.0, feedback=0.38, wet=0.45, state=state)
        verbed = _reverb_taps_chunk(echoed, sr, state)
        return np.tanh(verbed * 1.15).astype(np.float32)
    return x


class SystemAudioMuteController:
    """Safely mutes/restores the Windows default playback endpoint volume on a dedicated COM STA thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._muted_by_us = False
        self._saved_orig_mute = None
        atexit.register(self.restore)

    @staticmethod
    def _run_on_com_thread(fn):
        if comtypes is None:
            return False, None
        result = [False, None, None]

        def _worker():
            inited = False
            try:
                comtypes.CoInitialize()
                inited = True
            except OSError:
                pass
            try:
                epv = SystemAudioMuteController._get_endpoint_volume()
                result[1] = fn(epv)
                result[0] = True
            except Exception as exc:
                result[2] = exc
            finally:
                # Release COM pointers before CoUninitialize on this exact thread
                try:
                    if inited:
                        comtypes.CoUninitialize()
                except Exception:
                    pass

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=3.0)
        if result[2] is not None:
            raise result[2]
        return result[0], result[1]

    @staticmethod
    def _get_endpoint_volume():
        if comtypes is None:
            return None

        CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")

        class IMMDevice(IUnknown):
            _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
            _methods_ = [
                COMMETHOD(
                    [], HRESULT, "Activate",
                    (["in"], POINTER(GUID), "iid"),
                    (["in"], c_uint32, "dwClsCtx"),
                    (["in"], POINTER(c_uint32), "pActivationParams"),
                    (["out"], POINTER(POINTER(IUnknown)), "ppInterface"),
                ),
                COMMETHOD([], HRESULT, "OpenPropertyStore"),
                COMMETHOD([], HRESULT, "GetId"),
                COMMETHOD([], HRESULT, "GetState"),
            ]

        class IMMDeviceEnumerator(IUnknown):
            _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            _methods_ = [
                COMMETHOD([], HRESULT, "EnumAudioEndpoints"),
                COMMETHOD(
                    [], HRESULT, "GetDefaultAudioEndpoint",
                    (["in"], c_int, "dataFlow"),
                    (["in"], c_int, "role"),
                    (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint"),
                ),
            ]

        class IAudioEndpointVolume(IUnknown):
            _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
            _methods_ = [
                COMMETHOD([], HRESULT, "RegisterControlChangeNotify"),
                COMMETHOD([], HRESULT, "UnregisterControlChangeNotify"),
                COMMETHOD([], HRESULT, "GetChannelCount"),
                COMMETHOD([], HRESULT, "SetMasterVolumeLevel"),
                COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "GetMasterVolumeLevel"),
                COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "SetChannelVolumeLevel"),
                COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "GetChannelVolumeLevel"),
                COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar"),
                COMMETHOD([], HRESULT, "SetMute", (["in"], c_int, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
                COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_int), "pbMute")),
            ]

        enumerator = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, clsctx=CLSCTX_ALL)
        device = enumerator.GetDefaultAudioEndpoint(0, 1)  # eRender=0, eMultimedia=1
        return cast(device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))

    def set_muted(self, want_mute: bool) -> bool:
        with self._lock:
            if want_mute:
                if self._muted_by_us:
                    return True
                try:
                    def _do_mute(epv):
                        if epv is None:
                            return None
                        orig = int(epv.GetMute())
                        epv.SetMute(1, None)
                        return orig

                    ok, orig = self._run_on_com_thread(_do_mute)
                    if not ok or orig is None:
                        return False
                    self._saved_orig_mute = orig
                    self._muted_by_us = True
                    return True
                except Exception as exc:
                    print(f"Voice changer mute failed: {exc}")
                    return False
            else:
                return self._restore_unlocked()

    def _restore_unlocked(self) -> bool:
        if not self._muted_by_us:
            return False
        saved = self._saved_orig_mute
        try:
            def _do_unmute(epv):
                if epv is not None and saved is not None:
                    epv.SetMute(int(saved), None)

            self._run_on_com_thread(_do_unmute)
        except Exception as exc:
            print(f"Voice changer unmute failed: {exc}")
        finally:
            self._muted_by_us = False
            self._saved_orig_mute = None
        return True

    def restore(self) -> None:
        with self._lock:
            self._restore_unlocked()

    @property
    def is_muted_by_us(self) -> bool:
        with self._lock:
            return self._muted_by_us


class VoiceChangerEngine:
    """Shared real-time voice changer state and DSP processor for Mic (PTT) and System Sound."""

    def __init__(self, mute_controller=None):
        self._lock = threading.Lock()
        self.normal_mode = True
        self.effect = "none"
        self.mic_enabled = False
        self.system_enabled = False
        self.mic_echo_to_phone = False
        self.mic_state = _EffectState()
        self.system_state = _EffectState()
        self.last_mic_process_ms = 0.0
        self.last_system_process_ms = 0.0
        self._mute_ctrl = mute_controller or SystemAudioMuteController()

    def _effective_system_active_unlocked(self) -> bool:
        return (not self.normal_mode) and self.system_enabled and (self.effect != "none")

    def _effective_mic_active_unlocked(self) -> bool:
        return (not self.normal_mode) and self.mic_enabled and (self.effect != "none")

    def get_state(self) -> dict:
        with self._lock:
            return {
                "normal_mode": self.normal_mode,
                "effect": self.effect,
                "mic_enabled": self.mic_enabled,
                "system_enabled": self.system_enabled,
                "mic_echo_to_phone": self.mic_echo_to_phone,
                "mic_active": self._effective_mic_active_unlocked(),
                "system_active": self._effective_system_active_unlocked(),
                "system_muted": self._mute_ctrl.is_muted_by_us,
                "last_mic_ms": round(self.last_mic_process_ms, 2),
                "last_system_ms": round(self.last_system_process_ms, 2),
            }

    def update_state(
        self,
        *,
        normal_mode=None,
        effect=None,
        mic_enabled=None,
        system_enabled=None,
        mic_echo_to_phone=None,
    ) -> dict:
        with self._lock:
            prev_effect = self.effect
            if normal_mode is not None:
                self.normal_mode = bool(normal_mode)
            if effect is not None:
                clean = str(effect).strip().lower()
                if clean not in EFFECT_IDS:
                    return {"error": f"Unknown effect '{effect}'"}
                self.effect = clean
            if mic_enabled is not None:
                self.mic_enabled = bool(mic_enabled)
            if system_enabled is not None:
                self.system_enabled = bool(system_enabled)
            if mic_echo_to_phone is not None:
                self.mic_echo_to_phone = bool(mic_echo_to_phone)

            if self.effect != prev_effect:
                # Reset echo/phase tails softly when switching effect
                self.mic_state.delay_buf.fill(0.0)
                self.system_state.delay_buf.fill(0.0)

            want_sys_mute = self._effective_system_active_unlocked()

        # Apply Windows endpoint mute outside _lock to avoid holding lock across COM
        self._mute_ctrl.set_muted(want_sys_mute)
        return self.get_state()

    def process_mic_f32(self, samples_f32: np.ndarray, sr: int) -> np.ndarray:
        t0 = time.perf_counter()
        with self._lock:
            active = self._effective_mic_active_unlocked()
            eff = self.effect
            if not active:
                return samples_f32
            out = process_effect_chunk(samples_f32, sr, eff, self.mic_state)
            self.last_mic_process_ms = (time.perf_counter() - t0) * 1000.0
            return out

    def process_system_f32(self, samples_f32: np.ndarray, sr: int) -> np.ndarray:
        t0 = time.perf_counter()
        with self._lock:
            active = self._effective_system_active_unlocked()
            eff = self.effect
            if not active:
                return samples_f32
            out = process_effect_chunk(samples_f32, sr, eff, self.system_state)
            self.last_system_process_ms = (time.perf_counter() - t0) * 1000.0
            return out

    def shutdown(self) -> None:
        with self._lock:
            self.normal_mode = True
            self.system_enabled = False
            self.mic_enabled = False
        self._mute_ctrl.restore()
