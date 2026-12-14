import base64
import ctypes
from fractions import Fraction
import struct
import threading
import time
from ctypes import wintypes

import av
import cv2
import mss
import numpy as np

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", wintypes.POINT),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


_cursor_cache = {}
_cache_lock = threading.Lock()
MAX_CURSOR_CACHE = 32

# Header: frame_id(I), flags(B: 1=JPEG full, 2=JPEG patch, 3=H264 key, 4=H264 delta), x, y, w, h, full_w, full_h
FRAME_HEADER = struct.Struct(">IBHHHHHH")
FLAG_FULL = 1
FLAG_PATCH = 2
FLAG_H264_KEY = 3
FLAG_H264_DELTA = 4


def _read_bitmap_32(hbmp, w, h):
    """Read an HBITMAP as a top-down 32bpp BGRA ndarray (height h, width w), or None."""
    hdc = user32.GetDC(0)
    if not hdc:
        return None
    memdc = gdi32.CreateCompatibleDC(hdc)
    try:
        gdi32.SelectObject(memdc, hbmp)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(memdc, hbmp, 0, h, buf, ctypes.byref(bmi), 0):
            return None
        return np.frombuffer(buf.raw, dtype=np.uint8).reshape(h, w, 4).copy()
    finally:
        gdi32.DeleteDC(memdc)
        user32.ReleaseDC(0, hdc)


def _load_cursor_bitmap(hcursor):
    """Return (BGRA ndarray, hotspot_x, hotspot_y) or None for color and monochrome cursors."""
    ii = ICONINFO()
    if not user32.GetIconInfo(hcursor, ctypes.byref(ii)):
        return None
    try:
        if ii.hbmColor:
            bm = BITMAP()
            if not gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(BITMAP), ctypes.byref(bm)):
                return None
            w, h = bm.bmWidth, bm.bmHeight
            if w <= 0 or h <= 0 or w > 256 or h > 256:
                return None
            img = _read_bitmap_32(ii.hbmColor, w, h)
            if img is None:
                return None
            if np.all(img[:, :, 3] == 0):
                if ii.hbmMask:
                    mbm = BITMAP()
                    if gdi32.GetObjectW(ii.hbmMask, ctypes.sizeof(BITMAP), ctypes.byref(mbm)) and mbm.bmWidth == w and mbm.bmHeight >= h:
                        mask_full = _read_bitmap_32(ii.hbmMask, w, mbm.bmHeight)
                        if mask_full is not None:
                            and_w = mask_full[:h, :, 0]
                            img[:, :, 3] = np.where(and_w < 128, 255, 0).astype(np.uint8)
                if np.all(img[:, :, 3] == 0):
                    non_black = np.any(img[:, :, :3] > 0, axis=2)
                    if np.any(non_black):
                        img[:, :, 3] = np.where(non_black, 255, 0).astype(np.uint8)
                    else:
                        return None
            return img, ii.xHotspot, ii.yHotspot

        if not ii.hbmMask:
            return None
        bm = BITMAP()
        if not gdi32.GetObjectW(ii.hbmMask, ctypes.sizeof(BITMAP), ctypes.byref(bm)):
            return None
        w, mh = bm.bmWidth, bm.bmHeight
        if w <= 0 or mh <= 0 or w > 256:
            return None
        h = mh // 2 if (mh % 2 == 0 and mh >= 2) else mh
        if h <= 0 or h > 256:
            return None
        full = _read_bitmap_32(ii.hbmMask, w, mh)
        if full is None:
            return None
        and_mask = full[:h]
        xor_mask = full[h:2 * h] if mh >= 2 * h else np.zeros_like(and_mask)
        and_w = and_mask[:, :, 0]
        xor_w = xor_mask[:, :, 0]
        out = np.zeros((h, w, 4), dtype=np.uint8)
        opaque = and_w < 128
        white = xor_w >= 128
        out[opaque & ~white] = (0, 0, 0, 255)
        out[opaque & white] = (255, 255, 255, 255)
        out[(~opaque) & white] = (170, 170, 170, 255)
        return out, ii.xHotspot, ii.yHotspot
    finally:
        if ii.hbmColor:
            gdi32.DeleteObject(ii.hbmColor)
        if ii.hbmMask:
            gdi32.DeleteObject(ii.hbmMask)


def _fallback_cursor_bitmap():
    """Simple drawn arrow (BGRA ndarray + hotspot), used if system cursor capture fails."""
    img = np.zeros((24, 16, 4), dtype=np.uint8)
    pts = np.array([[1, 1], [1, 17], [5, 13], [8, 20], [11, 19], [8, 12], [13, 12]], np.int32)
    cv2.fillPoly(img, [pts], (255, 255, 255, 255))
    cv2.polylines(img, [pts], True, (0, 0, 0, 255), 1)
    return img, 1, 1


def get_cursor_handle():
    """Return current cursor handle as int, or None if hidden."""
    try:
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        if not user32.GetCursorInfo(ctypes.byref(ci)) or ci.flags == 0:
            return None
        return int(ci.hCursor)
    except Exception:
        return None


def get_cursor_png():
    """Return current Windows cursor as (base64 PNG, hx, hy, w, h), or None."""
    try:
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        if not user32.GetCursorInfo(ctypes.byref(ci)) or ci.flags == 0:
            return None
        key = int(ci.hCursor)
        with _cache_lock:
            entry = _cursor_cache.get(key)
            if entry is None:
                entry = _load_cursor_bitmap(ci.hCursor)
                if entry is None:
                    entry = _fallback_cursor_bitmap()
                if len(_cursor_cache) >= MAX_CURSOR_CACHE:
                    _cursor_cache.clear()
                _cursor_cache[key] = entry
        img, hx, hy = entry
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return None
        return (
            base64.b64encode(buf.tobytes()).decode("ascii"),
            int(hx),
            int(hy),
            int(img.shape[1]),
            int(img.shape[0]),
        )
    except Exception as e:
        print("Cursor capture failed:", e)
        return None


def _target_width_for_quality(quality, native_w):
    """Map quality (20..95) to stream width across HD, medium, and slow networks."""
    if quality >= 78:
        max_w = 1920
    elif quality >= 64:
        max_w = 1600
    elif quality >= 48:
        max_w = 1366
    elif quality >= 36:
        max_w = 1152
    else:
        max_w = 800
    return min(native_w, max_w)


def _h264_tier(quality):
    """Map quality score to (crf, maxrate, bufsize) for libx264 zerolatency."""
    if quality >= 80:
        return ("19", "4500k", "2200k")
    if quality >= 65:
        return ("22", "2800k", "1400k")
    if quality >= 45:
        return ("25", "1800k", "900k")
    return ("28", "1000k", "500k")


def _encode_jpeg(bgr, quality, sharp=True):
    """Encode BGR image to JPEG bytes. Uses 4:4:4 chroma subsampling for crisp desktop text."""
    params = [cv2.IMWRITE_JPEG_QUALITY, int(max(25, min(92, quality)))]
    if sharp and hasattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR_444"):
        params.extend([cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444])
    ok, buf = cv2.imencode(".jpg", bgr, params)
    if not ok:
        return None
    return buf.tobytes()


class H264StreamEncoder:
    """Stateful Annex-B H.264 encoder tuned for low-latency WebCodecs streaming."""

    def __init__(self):
        self._enc = None
        self._cfg = None
        self._pts = 0

    def reset(self):
        if self._enc is not None:
            try:
                self._enc.close()
            except Exception:
                pass
        self._enc = None
        self._cfg = None
        self._pts = 0

    def _ensure_encoder(self, w, h, tier):
        cfg = (w, h, tier)
        if self._enc is not None and self._cfg == cfg:
            return
        self.reset()
        crf, maxrate, bufsize = tier
        enc = av.CodecContext.create("libx264", "w")
        enc.width = w
        enc.height = h
        enc.pix_fmt = "yuv420p"
        enc.time_base = Fraction(1, 30)
        enc.framerate = Fraction(30, 1)
        enc.gop_size = 90
        enc.max_b_frames = 0
        enc.options = {
            "preset": "ultrafast",
            "tune": "zerolatency",
            "profile": "baseline",
            "crf": crf,
            "maxrate": maxrate,
            "bufsize": bufsize,
        }
        enc.open()
        self._enc = enc
        self._cfg = cfg

    def encode_bgr(self, bgr, quality=78, force_keyframe=False):
        """Encode BGR ndarray to (is_keyframe, h264_annexb_bytes) or None."""
        h, w = bgr.shape[:2]
        tier = _h264_tier(quality)
        need_key = force_keyframe or (self._enc is None) or (self._cfg != (w, h, tier))
        self._ensure_encoder(w, h, tier)

        yuv = cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV_I420)
        frame = av.VideoFrame.from_ndarray(yuv, format="yuv420p")
        frame.pts = self._pts
        self._pts += 1
        if need_key:
            frame.pict_type = av.video.frame.PictureType.I

        pkts = self._enc.encode(frame)
        if not pkts:
            return None
        is_key = any(p.is_keyframe for p in pkts)
        payload = b"".join(bytes(p) for p in pkts)
        if not payload:
            return None
        return is_key, payload


class ScreenCapture:
    """Thread-affine screen capturer supporting H.264 (WebCodecs) and JPEG dirty-rect fallback."""

    def __init__(self):
        self._sct = None
        self._prev_bgr = None
        self._prev_gray_small = None
        self._frame_seq = 0
        self._last_keyframe_time = 0.0
        self._h264 = H264StreamEncoder()

    def _get_sct(self):
        if self._sct is None:
            self._sct = mss.mss()
        return self._sct

    def reset_session(self):
        """Force a fresh keyframe on the next grab (used when a new client connects)."""
        self._prev_bgr = None
        self._prev_gray_small = None
        self._last_keyframe_time = 0.0
        self._h264.reset()

    def _next_seq(self):
        self._frame_seq = (self._frame_seq + 1) & 0xFFFFFFFF
        if self._frame_seq == 0:
            self._frame_seq = 1
        return self._frame_seq

    def _grab_resized_bgr(self, quality, even=False):
        sct = self._get_sct()
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = np.array(sct.grab(mon))
        bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)

        native_h, native_w = bgr.shape[:2]
        tw = _target_width_for_quality(quality, native_w)
        th = max(2, int(round(tw * native_h / native_w))) if tw < native_w else native_h
        if even:
            tw &= ~1
            th &= ~1
        if tw != native_w or th != native_h:
            bgr = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
        return bgr

    def _detect_dirty_rect(self, bgr):
        """Return (is_full, (x, y, w, h)) or (False, None) if screen has not changed."""
        h, w = bgr.shape[:2]
        sw = max(64, w // 4)
        sh = max(36, h // 4)
        small = cv2.cvtColor(
            cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA),
            cv2.COLOR_BGR2GRAY,
        )

        if (
            self._prev_bgr is None
            or self._prev_bgr.shape != bgr.shape
            or self._prev_gray_small is None
            or self._prev_gray_small.shape != small.shape
        ):
            self._prev_bgr = bgr
            self._prev_gray_small = small
            return True, (0, 0, w, h)

        diff = cv2.absdiff(small, self._prev_gray_small)
        _, mask = cv2.threshold(diff, 6, 255, cv2.THRESH_BINARY)
        nz = cv2.findNonZero(mask)
        if nz is None:
            return False, None

        sx, sy, s_w, s_h = cv2.boundingRect(nz)
        scale_x = w / sw
        scale_y = h / sh

        pad = 16
        x1 = max(0, int(sx * scale_x) - pad)
        y1 = max(0, int(sy * scale_y) - pad)
        x2 = min(w, int((sx + s_w) * scale_x) + pad)
        y2 = min(h, int((sy + s_h) * scale_y) + pad)

        x1 = (x1 // 8) * 8
        y1 = (y1 // 8) * 8
        rw = min(w - x1, ((x2 - x1 + 7) // 8) * 8)
        rh = min(h - y1, ((y2 - y1 + 7) // 8) * 8)

        self._prev_bgr = bgr
        self._prev_gray_small = small

        if rw <= 0 or rh <= 0:
            return False, None

        if (rw * rh) > 0.55 * (w * h):
            return True, (0, 0, w, h)

        return False, (x1, y1, rw, rh)

    def get_h264_packet(self, quality=78, force_keyframe=False):
        """Capture screen and return (frame_id, binary_packet) using Annex-B H.264, or None if idle."""
        try:
            bgr = self._grab_resized_bgr(quality, even=True)
            full_h, full_w = bgr.shape[:2]

            if not force_keyframe and self._prev_bgr is not None and self._prev_bgr.shape == bgr.shape:
                _, rect = self._detect_dirty_rect(bgr)
                if rect is None:
                    return None
            else:
                self._detect_dirty_rect(bgr)

            encoded = self._h264.encode_bgr(bgr, quality=quality, force_keyframe=force_keyframe)
            if encoded is None:
                return None
            is_key, payload = encoded
            flags = FLAG_H264_KEY if is_key else FLAG_H264_DELTA
            fid = self._next_seq()
            header = FRAME_HEADER.pack(fid, flags, 0, 0, full_w, full_h, full_w, full_h)
            return fid, header + payload
        except Exception as e:
            print("H264 capture error:", e)
            self._sct = None
            self.reset_session()
            return None

    def get_packet(self, quality=76, force_full=False):
        """Capture screen and return (frame_id, binary_packet) using JPEG dirty-rect, or None if idle."""
        try:
            bgr = self._grab_resized_bgr(quality, even=False)
            full_h, full_w = bgr.shape[:2]
            now = time.monotonic()

            if force_full or (now - self._last_keyframe_time > 8.0 and self._prev_bgr is None):
                self._prev_bgr = None
                self._prev_gray_small = None

            is_full, rect = self._detect_dirty_rect(bgr)
            if rect is None:
                return None

            x, y, rw, rh = rect
            sharp = quality >= 60
            if is_full:
                flags = FLAG_FULL
                crop = bgr
                self._last_keyframe_time = now
            else:
                flags = FLAG_PATCH
                crop = bgr[y:y + rh, x:x + rw]

            jpeg = _encode_jpeg(crop, quality, sharp=sharp)
            if jpeg is None:
                return None

            fid = self._next_seq()
            header = FRAME_HEADER.pack(fid, flags, x, y, rw, rh, full_w, full_h)
            return fid, header + jpeg
        except Exception as e:
            print("Screen capture error:", e)
            self._sct = None
            self.reset_session()
            return None

    def get_frame(self, quality=75):
        """Legacy JPEG-only helper kept for backwards compatibility."""
        try:
            frame = self._grab_resized_bgr(quality, even=False)
            return _encode_jpeg(frame, quality, sharp=True)
        except Exception as e:
            print("Screen capture error:", e)
            self._sct = None
            return None


screen = ScreenCapture()
