import atexit
import queue as thread_queue
import threading
import time
from ctypes import POINTER, Structure, Union, byref, c_int, c_uint32, c_uint64, c_wchar_p, cast
from ctypes.wintypes import DWORD, WORD

import numpy as np
import sounddevice as sd

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    pyaudio = None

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
            result[1] = fn()
            result[0] = True
        except Exception as exc:
            result[2] = exc
        finally:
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


def is_virtual_audio_name(name: str) -> bool:
    low = (name or "").lower()
    return ("cable input" in low) or ("vb-audio" in low) or ("cable output" in low)


def _find_sd_output_candidates(target_name: str):
    """Return ordered list of matching non-virtual sounddevice outputs (DirectSound -> WASAPI -> MME)."""
    if not target_name:
        return []
    try:
        devices = sd.query_devices()
        hostapis = [sd.query_hostapis(i)["name"] for i in range(len(sd.query_hostapis()))]
    except Exception:
        return []

    t_low = target_name.strip().lower()
    candidates = []
    for i, d in enumerate(devices):
        if int(d.get("max_output_channels", 0)) <= 0:
            continue
        d_name = str(d.get("name", ""))
        if is_virtual_audio_name(d_name):
            continue
        api_name = hostapis[int(d.get("hostapi", 0))] if int(d.get("hostapi", 0)) < len(hostapis) else ""
        api_low = api_name.lower()
        if "wdm-ks" in api_low:
            continue
        d_low = d_name.strip().lower()

        exact = False
        if d_low == t_low:
            exact = True
        elif len(d_low) >= 16 and t_low.startswith(d_low):
            pass
        elif len(t_low) >= 16 and d_low.startswith(t_low[:20]):
            pass
        else:
            continue

        score = 10 if exact else 5
        if "directsound" in api_low:
            score += 30
        elif "wasapi" in api_low:
            score += 25
        elif "mme" in api_low:
            score += 20
        candidates.append((score, i, d))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [(i, d) for _, i, d in candidates]


def _find_sd_output_device(target_name: str):
    """Find best sounddevice output index & device dict matching CoreAudio friendly name."""
    cands = _find_sd_output_candidates(target_name)
    return cands[0] if cands else (None, None)


class AudioEndpointManager:
    """Queries Windows active render endpoints and switches default playback for VB-Cable routing."""

    CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    CLSID_PolicyConfigClient = "{870af99c-171d-4f9e-af0d-e63df40c2bc9}"

    def __init__(self):
        self._lock = threading.Lock()
        self._switched_by_us = False
        self._saved_real_id = None
        self._saved_real_name = None
        atexit.register(self.restore_default_endpoint)

    @staticmethod
    def _make_enumerator():
        if comtypes is None:
            return None, None, None

        class PROPERTYKEY(Structure):
            _fields_ = [("fmtid", GUID), ("pid", DWORD)]

        class PROPVARIANT_VAL(Union):
            _fields_ = [("pwszVal", c_wchar_p), ("uhVal", c_uint64)]

        class PROPVARIANT(Structure):
            _fields_ = [
                ("vt", WORD), ("wReserved1", WORD), ("wReserved2", WORD), ("wReserved3", WORD),
                ("val", PROPVARIANT_VAL),
            ]

        class IPropertyStore(IUnknown):
            _iid_ = GUID("{886d8eeb-8cf2-4446-8d02-cdba1dbdcf99}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(DWORD), "cProps")),
                COMMETHOD([], HRESULT, "GetAt"),
                COMMETHOD([], HRESULT, "GetValue", (["in"], POINTER(PROPERTYKEY), "key"), (["out"], POINTER(PROPVARIANT), "pv")),
            ]

        class IMMDevice(IUnknown):
            _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
            _methods_ = [
                COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], c_uint32, "dwClsCtx"), (["in"], POINTER(c_uint32), "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
                COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], DWORD, "stgmAccess"), (["out"], POINTER(POINTER(IPropertyStore)), "ppProperties")),
                COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_wchar_p), "ppstrId")),
                COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(DWORD), "pdwState")),
            ]

        class IMMDeviceCollection(IUnknown):
            _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_uint32), "pcDevices")),
                COMMETHOD([], HRESULT, "Item", (["in"], c_uint32, "nDevice"), (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
            ]

        class IMMDeviceEnumerator(IUnknown):
            _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            _methods_ = [
                COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int, "dataFlow"), (["in"], c_uint32, "dwStateMask"), (["out"], POINTER(POINTER(IMMDeviceCollection)), "ppDevices")),
                COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "dataFlow"), (["in"], c_int, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
            ]

        class IPolicyConfig(IUnknown):
            _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetMixFormat"),
                COMMETHOD([], HRESULT, "GetDeviceFormat"),
                COMMETHOD([], HRESULT, "ResetDeviceFormat"),
                COMMETHOD([], HRESULT, "SetDeviceFormat"),
                COMMETHOD([], HRESULT, "GetProcessingPeriod"),
                COMMETHOD([], HRESULT, "SetProcessingPeriod"),
                COMMETHOD([], HRESULT, "GetShareMode"),
                COMMETHOD([], HRESULT, "SetShareMode"),
                COMMETHOD([], HRESULT, "GetPropertyValue"),
                COMMETHOD([], HRESULT, "SetPropertyValue"),
                COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p, "wszDeviceId"), (["in"], c_int, "role")),
                COMMETHOD([], HRESULT, "SetEndpointVisibility"),
            ]

        pkey = PROPERTYKEY(GUID("{a45c254e-df1c-4efd-8020-67d146a850e0}"), 14)
        enum = comtypes.CoCreateInstance(GUID(AudioEndpointManager.CLSID_MMDeviceEnumerator), IMMDeviceEnumerator, clsctx=CLSCTX_ALL)
        return enum, pkey, IPolicyConfig

    @classmethod
    def list_active_render_endpoints(cls):
        def _query():
            enum, pkey, _ = cls._make_enumerator()
            if enum is None:
                return []
            try:
                def_id = enum.GetDefaultAudioEndpoint(0, 1).GetId()
            except Exception:
                def_id = None
            col = enum.EnumAudioEndpoints(0, 1)  # eRender=0, DEVICE_STATE_ACTIVE=1
            items = []
            for i in range(col.GetCount()):
                dev = col.Item(i)
                did = dev.GetId()
                ps = dev.OpenPropertyStore(0)
                pv = ps.GetValue(byref(pkey))
                name = str(pv.val.pwszVal or "")
                items.append((did, name, did == def_id))
            return items

        try:
            ok, items = _run_on_com_thread(_query)
            return items if ok and items else []
        except Exception:
            return []

    @classmethod
    def _set_default_id(cls, dev_id: str) -> bool:
        if not dev_id or comtypes is None:
            return False

        def _apply():
            _, _, IPolicyConfig = cls._make_enumerator()
            pc = comtypes.CoCreateInstance(GUID(cls.CLSID_PolicyConfigClient), IPolicyConfig, clsctx=CLSCTX_ALL)
            for role in (0, 1, 2):  # eConsole, eMultimedia, eCommunications
                pc.SetDefaultEndpoint(dev_id, role)
            return True

        try:
            ok, res = _run_on_com_thread(_apply)
            return bool(ok and res)
        except Exception as exc:
            print(f"Voice changer endpoint switch failed: {exc}")
            return False

    @classmethod
    def find_vb_cable_endpoint(cls):
        for did, name, _ in cls.list_active_render_endpoints():
            if "cable input" in name.lower():
                return (did, name)
        return None

    @classmethod
    def get_real_output_endpoint(cls):
        eps = cls.list_active_render_endpoints()
        for did, name, is_def in eps:
            if is_def and not is_virtual_audio_name(name):
                return (did, name)
        for did, name, _ in eps:
            if not is_virtual_audio_name(name):
                return (did, name)
        return None

    def get_preferred_real_output_name(self):
        with self._lock:
            if self._switched_by_us and self._saved_real_name:
                return self._saved_real_name
        ep = self.get_real_output_endpoint()
        return ep[1] if ep else None

    def ensure_vb_cable_routed(self):
        """Switch Windows default playback to CABLE Input and return (vb_name, real_name) or (None, None)."""
        with self._lock:
            vb = self.find_vb_cable_endpoint()
            if not vb:
                return None, None
            vb_id, vb_name = vb
            if not self._switched_by_us:
                real = self.get_real_output_endpoint()
                if not real:
                    return None, None
                self._saved_real_id, self._saved_real_name = real
            if not self._set_default_id(vb_id):
                return None, None
            self._switched_by_us = True
            return vb_name, self._saved_real_name

    def restore_default_endpoint(self) -> bool:
        with self._lock:
            if not self._switched_by_us:
                return False
            saved_id = self._saved_real_id
            if not saved_id:
                real = self.get_real_output_endpoint()
                saved_id = real[0] if real else None
            self._switched_by_us = False
            self._saved_real_id = None
            self._saved_real_name = None
        if saved_id:
            return self._set_default_id(saved_id)
        return False

    def restore_if_stuck_on_virtual(self) -> bool:
        """If Windows booted or resumed with VB-Cable as default playback, restore real speakers."""
        eps = self.list_active_render_endpoints()
        cur_def = next((e for e in eps if e[2]), None)
        if not cur_def or not is_virtual_audio_name(cur_def[1]):
            return False
        real = self.get_real_output_endpoint()
        if real and real[0]:
            print(f"Voice changer startup: restoring default output from '{cur_def[1]}' to '{real[1]}'")
            return self._set_default_id(real[0])
        return False

    @property
    def is_vb_routed(self) -> bool:
        with self._lock:
            return self._switched_by_us


class SystemVoiceBridge:
    """Captures CABLE Input loopback, applies DSP once, plays to real PC speakers, and feeds phone stream."""

    TARGET_RATE = 48000
    CHUNK_SECONDS = 0.03

    def __init__(self, process_fn):
        self._process_fn = process_fn
        self._lock = threading.Lock()
        self._active = False
        self._pa = None
        self._pa_stream = None
        self._sd_out = None
        self._worker = None
        self._in_q = thread_queue.Queue(maxsize=200)
        self._out_q = thread_queue.Queue(maxsize=200)
        self._out_left = np.zeros((0, 2), dtype=np.float32)
        self._out_channels = 2
        self._out_rate = 48000
        self._src_rate = 48000
        self._real_name = ""
        self._vb_name = ""
        self._live_sink = None

    def set_live_sink(self, sink_cb):
        with self._lock:
            self._live_sink = sink_cb

    @staticmethod
    def _find_vb_loopback(p, vb_name: str):
        vb_low = (vb_name or "cable input").lower()
        lbs = list(p.get_loopback_device_info_generator())
        for lb in lbs:
            if "cable input" in str(lb.get("name", "")).lower():
                return lb
        for lb in lbs:
            if vb_low in str(lb.get("name", "")).lower():
                return lb
        return None

    def start(self, vb_name: str, real_name: str) -> bool:
        with self._lock:
            if self._active and self._vb_name == vb_name and self._real_name == real_name:
                return True
            self._stop_unlocked()
            if pyaudio is None:
                return False

            candidates = _find_sd_output_candidates(real_name)
            if not candidates:
                print(f"Voice bridge: real output '{real_name}' not found in sounddevice")
                return False

            def _open_output_stream():
                last_exc = None
                for out_idx, out_dev in candidates:
                    out_ch = min(2, max(1, int(out_dev["max_output_channels"])))
                    out_rate = int(out_dev["default_samplerate"])
                    s = None
                    try:
                        self._out_channels = out_ch
                        self._out_rate = out_rate
                        self._out_left = np.zeros((0, out_ch), dtype=np.float32)
                        s = sd.OutputStream(
                            device=out_idx,
                            samplerate=out_rate,
                            channels=out_ch,
                            dtype="float32",
                            blocksize=max(256, int(out_rate * 0.02)),
                            callback=_on_out,
                        )
                        s.start()
                        return s, out_dev
                    except Exception as exc:
                        last_exc = exc
                        if s is not None:
                            try:
                                s.stop()
                                s.close()
                            except Exception:
                                pass
                raise last_exc or RuntimeError("No output candidate opened")

            p = None
            stream = None
            sd_out = None
            try:
                p = pyaudio.PyAudio()
                lb = self._find_vb_loopback(p, vb_name)
                if not lb:
                    p.terminate()
                    print(f"Voice bridge: loopback for '{vb_name}' not found")
                    return False

                src_ch = max(1, int(lb["maxInputChannels"]))
                src_rate = int(lb["defaultSampleRate"])

                self._src_rate = src_rate
                self._real_name = real_name
                self._vb_name = vb_name
                while not self._in_q.empty():
                    try:
                        self._in_q.get_nowait()
                    except thread_queue.Empty:
                        break
                while not self._out_q.empty():
                    try:
                        self._out_q.get_nowait()
                    except thread_queue.Empty:
                        break

                def _on_in(in_data, frame_count, time_info, status):
                    if in_data and not self._in_q.full():
                        arr = np.frombuffer(in_data, dtype=np.int16)
                        if src_ch > 1:
                            arr = arr.reshape(-1, src_ch).mean(axis=1)
                        self._in_q.put_nowait(arr.astype(np.float32) / 32768.0)
                    return (None, pyaudio.paContinue)

                def _on_out(outdata, frames, time_info, status):
                    filled = 0
                    while filled < frames:
                        if self._out_left.shape[0] == 0:
                            try:
                                self._out_left = self._out_q.get_nowait()
                            except thread_queue.Empty:
                                outdata[filled:] = 0
                                return
                        take = min(frames - filled, self._out_left.shape[0])
                        outdata[filled:filled + take] = self._out_left[:take]
                        self._out_left = self._out_left[take:]
                        filled += take

                sd_out, out_dev = _open_output_stream()
                out_ch = self._out_channels
                out_rate = self._out_rate

                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=src_ch,
                    rate=src_rate,
                    input=True,
                    input_device_index=lb["index"],
                    frames_per_buffer=max(256, int(src_rate * 0.02)),
                    stream_callback=_on_in,
                )
                stream.start_stream()

                self._pa = p
                self._pa_stream = stream
                self._sd_out = sd_out
                self._active = True
                self._worker = threading.Thread(target=self._run_loop, daemon=True)
                self._worker.start()
                print(f"Voice bridge: '{lb['name']}' ({src_rate}Hz) -> '{out_dev['name']}' ({out_rate}Hz, {out_ch}ch)")
                return True
            except Exception as exc:
                print(f"Voice bridge start failed: {exc}")
                for closer in (
                    lambda: stream.stop_stream() if stream else None,
                    lambda: stream.close() if stream else None,
                    lambda: p.terminate() if p else None,
                    lambda: sd_out.stop() if sd_out else None,
                    lambda: sd_out.close() if sd_out else None,
                ):
                    try:
                        closer()
                    except Exception:
                        pass
                return False

    def _run_loop(self):
        buf = np.zeros(0, dtype=np.float32)
        need = max(256, int(self._src_rate * self.CHUNK_SECONDS))
        while self._active:
            try:
                raw = self._in_q.get(timeout=0.05)
            except thread_queue.Empty:
                continue
            buf = np.concatenate([buf, raw.reshape(-1)])
            while buf.shape[0] >= need and self._active:
                piece = buf[:need]
                buf = buf[need:]
                if self._src_rate != self.TARGET_RATE:
                    n_48 = max(1, int(len(piece) * self.TARGET_RATE / self._src_rate))
                    piece_48 = np.interp(
                        np.linspace(0, len(piece) - 1, n_48),
                        np.arange(len(piece)),
                        piece,
                    ).astype(np.float32)
                else:
                    piece_48 = piece

                processed_48 = self._process_fn(piece_48, self.TARGET_RATE)

                # Feed phone live stream sink (expects 48 kHz mono int16 bytes)
                sink = self._live_sink
                if sink is not None:
                    try:
                        pcm_phone = np.clip(processed_48 * 32767.0, -32768, 32767).astype(np.int16)
                        sink(pcm_phone.tobytes())
                    except Exception:
                        pass

                # Feed real PC output speakers
                if self._out_rate != self.TARGET_RATE:
                    n_out = max(1, int(len(processed_48) * self._out_rate / self.TARGET_RATE))
                    spk_mono = np.interp(
                        np.linspace(0, len(processed_48) - 1, n_out),
                        np.arange(len(processed_48)),
                        processed_48,
                    ).astype(np.float32)
                else:
                    spk_mono = processed_48
                spk_mono = np.clip(spk_mono, -1.0, 1.0)
                if self._out_channels == 1:
                    frame = spk_mono.reshape(-1, 1)
                else:
                    frame = np.column_stack([spk_mono] * self._out_channels).astype(np.float32)
                if not self._out_q.full():
                    self._out_q.put_nowait(frame)

    def _stop_unlocked(self):
        self._active = False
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
        if self._sd_out is not None:
            try:
                self._sd_out.stop()
                self._sd_out.close()
            except Exception:
                pass
            self._sd_out = None
        self._worker = None

    def stop(self):
        with self._lock:
            self._stop_unlocked()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active


class SystemAudioMuteController:
    """Safely mutes/restores the Windows default playback endpoint volume on a dedicated COM STA thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._muted_by_us = False
        self._saved_orig_mute = None
        atexit.register(self.restore)

    @staticmethod
    def _run_on_com_thread(fn):
        return _run_on_com_thread(lambda: fn(SystemAudioMuteController._get_endpoint_volume()))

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

    def __init__(self, mute_controller=None, endpoint_manager=None):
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
        self._ep_mgr = endpoint_manager or AudioEndpointManager()
        self._bridge = SystemVoiceBridge(self.process_system_f32)
        self._mode_change_cb = None
        if hasattr(self._ep_mgr, "restore_if_stuck_on_virtual"):
            try:
                self._ep_mgr.restore_if_stuck_on_virtual()
            except Exception:
                pass

    def set_live_audio_bridge(self, sink_cb, mode_change_cb=None) -> None:
        self._bridge.set_live_sink(sink_cb)
        with self._lock:
            self._mode_change_cb = mode_change_cb

    def is_bridge_active(self) -> bool:
        return self._bridge.active

    def get_preferred_ptt_output_name(self):
        return self._ep_mgr.get_preferred_real_output_name()

    def _effective_system_active_unlocked(self) -> bool:
        return (not self.normal_mode) and self.system_enabled and (self.effect != "none")

    def _effective_mic_active_unlocked(self) -> bool:
        return (not self.normal_mode) and self.mic_enabled and (self.effect != "none")

    def get_state(self) -> dict:
        vb_ep = self._ep_mgr.find_vb_cable_endpoint()
        real_ep = self._ep_mgr.get_preferred_real_output_name()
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
                "vb_cable_ready": bool(vb_ep is not None and real_ep),
                "bridge_active": self._bridge.active,
                "real_output": real_ep or "",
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

            want_sys_active = self._effective_system_active_unlocked()
            mode_cb = self._mode_change_cb

        prev_bridge = self._bridge.active
        if want_sys_active:
            vb_name, real_name = self._ep_mgr.ensure_vb_cable_routed()
            if vb_name and real_name:
                self._mute_ctrl.set_muted(False)
                if not self._bridge.start(vb_name, real_name):
                    # Safe fallback to Option A if bridge fails to open
                    self._ep_mgr.restore_default_endpoint()
                    self._mute_ctrl.set_muted(True)
            else:
                self._bridge.stop()
                self._ep_mgr.restore_default_endpoint()
                self._mute_ctrl.set_muted(True)
        else:
            self._bridge.stop()
            self._ep_mgr.restore_default_endpoint()
            self._mute_ctrl.set_muted(False)

        if mode_cb is not None and prev_bridge != self._bridge.active:
            try:
                mode_cb(self._bridge.active)
            except Exception:
                pass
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
        self._bridge.stop()
        self._ep_mgr.restore_default_endpoint()
        self._mute_ctrl.restore()
