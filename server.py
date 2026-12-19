import asyncio
import base64
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
import ctypes
import gzip
import hashlib
import hmac
import html
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import tempfile
import time
import secrets
import uuid
import winreg
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
import http.client
from http.cookies import CookieError, SimpleCookie

import cv2
import pyautogui
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect

from camera import camera
import firebase_sync
from live_audio import LiveMic
from mic import mic
from ptt import PttService
from screen import screen
from voice_changer import VoiceChangerEngine
import threading
import socket
import re
import ssl
import urllib.request
import urllib.parse
import urllib.error
import zlib

try:
    import websockets
except ImportError:
    websockets = None

try:
    import psutil
except ImportError:
    psutil = None

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000
_display_power_lock = asyncio.Lock()
_screen_powered_off = False
_display_power_listener_thread = None
_display_power_listener_thread_id = None


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_GUID_SESSION_DISPLAY_STATUS = _GUID(
    0x2B84C20E,
    0xAD23,
    0x4DDF,
    (ctypes.c_ubyte * 8)(0x93, 0xDB, 0x05, 0xFF, 0xBD, 0x7E, 0xFC, 0xA5),
)


class _PowerBroadcastSetting(ctypes.Structure):
    _fields_ = [
        ("PowerSetting", _GUID),
        ("DataLength", wintypes.DWORD),
        ("Data", ctypes.c_ubyte * 4),
    ]


def _set_display_execution_state(flags):
    set_execution_state = kernel32.SetThreadExecutionState
    set_execution_state.argtypes = [wintypes.DWORD]
    set_execution_state.restype = wintypes.DWORD
    if not set_execution_state(flags):
        raise OSError(ctypes.get_last_error(), "SetThreadExecutionState failed")


def _post_monitor_power_message(powered_off):
    user32_api = ctypes.WinDLL("user32", use_last_error=True)
    post_message = user32_api.PostMessageW
    post_message.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    ]
    post_message.restype = wintypes.BOOL
    if not post_message(
        wintypes.HWND(0xFFFF),
        0x0112,
        0xF170,
        2 if powered_off else -1,
    ):
        error = ctypes.get_last_error()
        raise OSError(error, "PostMessageW failed for monitor power request")


def _record_display_power_state(power_state):
    global _screen_powered_off
    if power_state not in (0, 1, 2):
        return
    _screen_powered_off = power_state == 0
    try:
        flags = ES_CONTINUOUS
        if not _screen_powered_off:
            flags |= ES_DISPLAY_REQUIRED
        _set_display_execution_state(flags)
    except OSError as exc:
        print(f"Could not update display execution state: {exc}")


def _listen_for_display_power_changes():
    global _display_power_listener_thread_id

    user32_api = ctypes.WinDLL("user32", use_last_error=True)
    kernel32_api = ctypes.WinDLL("kernel32", use_last_error=True)
    wndproc_type = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class WindowClass(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("wndproc", wndproc_type),
            ("class_extra", ctypes.c_int),
            ("window_extra", ctypes.c_int),
            ("instance", wintypes.HINSTANCE),
            ("icon", wintypes.HICON),
            ("cursor", wintypes.HANDLE),
            ("background", wintypes.HBRUSH),
            ("menu_name", wintypes.LPCWSTR),
            ("class_name", wintypes.LPCWSTR),
        ]

    def window_proc(hwnd, message, wparam, lparam):
        global _screen_powered_off
        if message == 0x0218 and wparam == 0x8013 and lparam:
            setting = ctypes.cast(
                lparam, ctypes.POINTER(_PowerBroadcastSetting)
            ).contents
            if setting.DataLength >= ctypes.sizeof(wintypes.DWORD):
                _record_display_power_state(
                    int.from_bytes(bytes(setting.Data), "little")
                )
            return 1
        return user32_api.DefWindowProcW(hwnd, message, wparam, lparam)

    wndproc = wndproc_type(window_proc)
    class_name = f"PCScreenDisplayPower-{os.getpid()}-{threading.get_ident()}"
    kernel32_api.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32_api.GetModuleHandleW.restype = wintypes.HINSTANCE
    kernel32_api.GetCurrentThreadId.argtypes = []
    kernel32_api.GetCurrentThreadId.restype = wintypes.DWORD
    instance = kernel32_api.GetModuleHandleW(None)
    window_class = WindowClass(
        0, wndproc, 0, 0, instance, None, None, None, None, class_name
    )
    user32_api.RegisterClassW.argtypes = [ctypes.POINTER(WindowClass)]
    user32_api.RegisterClassW.restype = wintypes.WORD
    user32_api.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32_api.CreateWindowExW.restype = wintypes.HWND
    user32_api.RegisterPowerSettingNotification.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_GUID), wintypes.DWORD,
    ]
    user32_api.RegisterPowerSettingNotification.restype = wintypes.HANDLE
    user32_api.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
    ]
    user32_api.GetMessageW.restype = ctypes.c_int
    user32_api.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32_api.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32_api.DefWindowProcW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    ]
    user32_api.DefWindowProcW.restype = ctypes.c_ssize_t
    user32_api.DestroyWindow.argtypes = [wintypes.HWND]
    user32_api.DestroyWindow.restype = wintypes.BOOL
    user32_api.UnregisterPowerSettingNotification.argtypes = [wintypes.HANDLE]
    user32_api.UnregisterPowerSettingNotification.restype = wintypes.BOOL
    user32_api.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32_api.UnregisterClassW.restype = wintypes.BOOL

    if not user32_api.RegisterClassW(ctypes.byref(window_class)):
        raise ctypes.WinError(ctypes.get_last_error())
    window = user32_api.CreateWindowExW(
        0, class_name, class_name, 0, 0, 0, 0, 0,
        None, None, instance, None,
    )
    if not window:
        user32_api.UnregisterClassW(class_name, instance)
        raise ctypes.WinError(ctypes.get_last_error())

    notification = user32_api.RegisterPowerSettingNotification(
        window, ctypes.byref(_GUID_SESSION_DISPLAY_STATUS), 0
    )
    if not notification:
        user32_api.DestroyWindow(window)
        user32_api.UnregisterClassW(class_name, instance)
        raise ctypes.WinError(ctypes.get_last_error())

    _display_power_listener_thread_id = kernel32_api.GetCurrentThreadId()
    try:
        message = wintypes.MSG()
        while True:
            result = user32_api.GetMessageW(ctypes.byref(message), None, 0, 0)
            if result <= 0:
                if result < 0:
                    raise ctypes.WinError(ctypes.get_last_error())
                break
            user32_api.TranslateMessage(ctypes.byref(message))
            user32_api.DispatchMessageW(ctypes.byref(message))
    except OSError as exc:
        print(f"Display power notifications stopped: {exc}")
    finally:
        _display_power_listener_thread_id = None
        user32_api.UnregisterPowerSettingNotification(notification)
        user32_api.DestroyWindow(window)
        user32_api.UnregisterClassW(class_name, instance)
        try:
            _set_display_execution_state(ES_CONTINUOUS)
        except OSError as exc:
            print(f"Could not reset display execution state: {exc}")


async def _stop_display_power_listener():
    thread_id = _display_power_listener_thread_id
    if thread_id is not None:
        user32_api = ctypes.WinDLL("user32", use_last_error=True)
        post_thread_message = user32_api.PostThreadMessageW
        post_thread_message.argtypes = [
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        ]
        post_thread_message.restype = wintypes.BOOL
        if not post_thread_message(thread_id, 0x0012, 0, 0):
            print(f"Could not stop display power listener (error {ctypes.get_last_error()})")

    thread = _display_power_listener_thread
    if thread is not None and thread.is_alive():
        await asyncio.to_thread(thread.join, 2)


async def _set_monitor_power(powered_off):
    global _screen_powered_off
    async with _display_power_lock:
        flags = ES_CONTINUOUS
        if not powered_off:
            flags |= ES_DISPLAY_REQUIRED
        _set_display_execution_state(flags)
        try:
            _post_monitor_power_message(powered_off)
        except OSError:
            if not powered_off:
                _set_display_execution_state(ES_CONTINUOUS)
            raise
        _screen_powered_off = powered_off

# --- Raw SendInput that does NOT wake the monitor ---
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

class INPUT(ctypes.Structure):
    class _I(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]
    _anonymous_ = ("i",)
    _fields_ = [("type", wintypes.DWORD), ("i", _I)]

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_MOVE_NOCOALESCE = 0x2000

def _send_mouse(flags, dx=0, dy=0, data=0):
    inp = INPUT()
    inp.type = 0
    inp.mi = MOUSEINPUT(dx, dy, data, flags, 0, None)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))

def raw_move_absolute_norm(nx, ny):
    ax = int(round(max(0.0, min(1.0, float(nx))) * 65535))
    ay = int(round(max(0.0, min(1.0, float(ny))) * 65535))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_MOVE_NOCOALESCE | 0x8000, ax, ay)

def raw_move_pixel(tx, ty, sw, sh):
    tx = max(0, min(sw - 1, int(round(tx))))
    ty = max(0, min(sh - 1, int(round(ty))))
    ax = min(65535, ((tx * 2 + 1) * 65536) // (2 * sw))
    ay = min(65535, ((ty * 2 + 1) * 65536) // (2 * sh))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_MOVE_NOCOALESCE | 0x8000, ax, ay)

def raw_move_relative(dx, dy):
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_MOVE_NOCOALESCE, int(dx), int(dy))

def raw_mouse_down():
    _send_mouse(MOUSEEVENTF_LEFTDOWN)

def raw_mouse_up():
    _send_mouse(MOUSEEVENTF_LEFTUP)

def raw_click():
    _send_mouse(MOUSEEVENTF_LEFTDOWN); _send_mouse(MOUSEEVENTF_LEFTUP)

def raw_doubleclick():
    _send_mouse(MOUSEEVENTF_LEFTDOWN); _send_mouse(MOUSEEVENTF_LEFTUP)
    _send_mouse(MOUSEEVENTF_LEFTDOWN); _send_mouse(MOUSEEVENTF_LEFTUP)

def raw_rightclick():
    _send_mouse(MOUSEEVENTF_RIGHTDOWN); _send_mouse(MOUSEEVENTF_RIGHTUP)

def raw_middleclick():
    _send_mouse(MOUSEEVENTF_MIDDLEDOWN); _send_mouse(MOUSEEVENTF_MIDDLEUP)

def raw_scroll(amount):
    _send_mouse(MOUSEEVENTF_WHEEL, data=int(amount))

_screen_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="screen-cap")
_cursor_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cursor")

SECRET_PIN = "9999"
_PROTECTED_PROCESS_NAMES = {
    "system",
    "idle",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "smss.exe",
    "svchost.exe",
    "explorer.exe",
    "books.exe",
    "cloudflared.exe",
}


def _windows_process_can_be_terminated(pid):
    if pid <= 0:
        return False
    process_query = 0x0001
    handle = kernel32.OpenProcess(process_query, False, pid)
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def _process_is_protected(pid, name):
    if pid == os.getpid() or str(name).casefold() in _PROTECTED_PROCESS_NAMES:
        return True
    return not _windows_process_can_be_terminated(pid)


def _list_processes():
    processes = []
    if psutil is not None:
        for process in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                pid = int(process.info["pid"])
                name = process.info["name"] or ""
                memory_info = process.info["memory_info"]
                memory_mb = round(memory_info.rss / (1024 * 1024), 1) if memory_info else 0.0
                protected = _process_is_protected(pid, name)
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
            except (psutil.AccessDenied, OSError):
                pid = int(process.pid)
                name = ""
                memory_mb = 0.0
                protected = True
            processes.append({
                "pid": pid,
                "name": name,
                "memory_mb": memory_mb,
                "protected": protected,
            })
    else:
        import csv
        import io

        output = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            creationflags=subprocess.CREATE_NO_WINDOW,
            text=True,
            timeout=10,
        )
        for row in csv.reader(io.StringIO(output)):
            if len(row) < 5:
                continue
            name = row[0]
            try:
                pid = int(row[1])
                memory_mb = round(
                    float(row[4].replace(",", "").replace(" K", "")) / 1024,
                    1,
                )
            except (TypeError, ValueError):
                continue
            processes.append({
                "pid": pid,
                "name": name,
                "memory_mb": memory_mb,
                "protected": _process_is_protected(pid, name),
            })

    processes.sort(key=lambda item: (item["name"].casefold(), item["pid"]))
    return processes


def _kill_process(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {"success": False, "pid": pid, "message": "Invalid process PID."}

    if psutil is not None:
        try:
            process = psutil.Process(pid)
            name = process.name()
        except psutil.NoSuchProcess:
            return {"success": False, "pid": pid, "message": "Process does not exist."}
        except psutil.AccessDenied:
            return {
                "success": False,
                "pid": pid,
                "message": "Process is protected and cannot be terminated.",
            }

        if _process_is_protected(pid, name):
            return {
                "success": False,
                "pid": pid,
                "message": f"Process '{name}' is protected and cannot be terminated.",
            }
        try:
            process.kill()
            process.wait(timeout=5)
        except psutil.NoSuchProcess:
            return {"success": False, "pid": pid, "message": "Process does not exist."}
        except (psutil.AccessDenied, psutil.TimeoutExpired):
            return {
                "success": False,
                "pid": pid,
                "message": "The operating system refused to terminate this process.",
            }
        except OSError as exc:
            return {"success": False, "pid": pid, "message": f"Failed to terminate process: {exc}"}
        return {"success": True, "pid": pid, "message": f"Process '{name}' terminated."}

    try:
        processes = _list_processes()
    except (OSError, subprocess.SubprocessError) as exc:
        return {"success": False, "pid": pid, "message": f"Could not inspect process: {exc}"}
    process = next((item for item in processes if item["pid"] == pid), None)
    if process is None:
        return {"success": False, "pid": pid, "message": "Process does not exist."}
    if process["protected"]:
        return {
            "success": False,
            "pid": pid,
            "message": f"Process '{process['name']}' is protected and cannot be terminated.",
        }

    try:
        process = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"success": False, "pid": pid, "message": f"Failed to terminate process: {exc}"}

    output = (process.stdout + process.stderr).strip()
    if process.returncode == 0:
        return {"success": True, "pid": pid, "message": f"Process {pid} terminated."}
    if "not found" in output.casefold():
        return {"success": False, "pid": pid, "message": "Process does not exist."}
    return {
        "success": False,
        "pid": pid,
        "message": output or "The operating system refused to terminate this process.",
    }

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
user32.OpenClipboard.restype = wintypes.BOOL
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.EmptyClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.SetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
user32.CloseClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []

def set_clipboard_text(text):
    if not text: return False
    if not user32.OpenClipboard(0): return False
    try:
        user32.EmptyClipboard()
        data = (text + "\0").encode("utf-16-le")
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h: return False
        p = kernel32.GlobalLock(h)
        if not p: return False
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
        return True
    finally:
        user32.CloseClipboard()


def _perform_type_text(text: str) -> str:
    if not text:
        return "ERROR: Empty text."
    if text.isascii():
        pyautogui.write(text)
    else:
        set_clipboard_text(text)
        pyautogui.hotkey("ctrl", "v")
    return f"Typed {len(text)} character(s)."


def _perform_press_key(key: str) -> str:
    k = str(key or "").strip()
    if not k:
        return "ERROR: Empty key."
    pyautogui.press(k)
    return f"Pressed '{k}'."


def _perform_hotkey(keys: list) -> str:
    cleaned = [str(k).strip() for k in keys if str(k or "").strip()]
    if not cleaned:
        return "ERROR: Empty hotkey list."
    pyautogui.hotkey(*cleaned)
    return f"Pressed hotkey {'+'.join(cleaned)}."


def _perform_set_block_input(enabled: bool) -> dict:
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.BlockInput.argtypes = [wintypes.BOOL]
        u32.BlockInput.restype = wintypes.BOOL
        success = bool(u32.BlockInput(bool(enabled)))
        if success:
            msg = (
                "Input LOCKED. Press Ctrl+Alt+Del on PC to force unlock."
                if enabled
                else "Input UNLOCKED."
            )
            return {"ok": True, "error": None, "message": msg}
        err = ctypes.get_last_error()
        msg = (
            f"BlockInput failed (Error {err}). Run server as Administrator."
            if enabled
            else f"BlockInput(False) failed (Error {err})."
        )
        return {"ok": False, "error": err, "message": msg}
    except Exception as exc:
        prefix = "Lock Error" if enabled else "Unlock Error"
        return {"ok": False, "error": None, "message": f"{prefix}: {exc}"}


def _perform_list_files(path: str) -> dict:
    try:
        items = os.listdir(path)
        folders = sorted((i for i in items if os.path.isdir(os.path.join(path, i))), key=str.casefold)
        files = sorted((i for i in items if os.path.isfile(os.path.join(path, i))), key=str.casefold)
        return {"folders": folders, "files": files, "path": path}
    except Exception as exc:
        return {"error": str(exc)}


def _perform_open_file(file_path: str) -> dict:
    target = str(file_path or "").strip()
    if not target or not os.path.exists(target):
        return {"ok": False, "message": f"Path not found: {target}"}
    try:
        os.startfile(target)
        return {"ok": True, "message": f"Opened '{target}'."}
    except Exception as exc:
        return {"ok": False, "message": f"Failed to open '{target}': {exc}"}


def _sanitize_upload_name(name):
    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", name)
    sanitized = sanitized.strip(" .")
    if not sanitized or sanitized in {".", ".."}:
        raise ValueError("Invalid upload filename.")
    base_name = sanitized.split(".", 1)[0].upper()
    if base_name in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        raise ValueError("Upload filename is reserved by Windows.")
    return sanitized


def _create_upload_temp_file(folder):
    os.makedirs(folder, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(
        mode="wb",
        dir=folder,
        prefix=".upload-",
        suffix=".tmp",
        delete=False,
    )
    return temp


def _close_upload_file(upload_file):
    upload_file.close()


def _write_upload_chunk(upload_file, chunk):
    upload_file.write(chunk)


def _finish_upload(temp_path, final_path):
    os.replace(temp_path, final_path)


def get_cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y

def set_cursor_pos(x, y, sw=None, sh=None):
    ix, iy = int(round(x)), int(round(y))
    if sw and sh:
        ix = max(0, min(sw - 1, ix))
        iy = max(0, min(sh - 1, iy))
    user32.SetCursorPos(ix, iy)

APP_VERSION = "10.2"
import sys as _sys
if getattr(_sys, "frozen", False):
    _BUNDLE_DIR = _sys._MEIPASS
else:
    _BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(os.path.abspath(_sys.executable)) if getattr(_sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
DEVICES_FILE = os.path.join(APP_DIR, "devices.json")
CONFIG_FILE = os.path.join(APP_DIR, "config.json")
PROXY_LOG_FILE = os.path.join(APP_DIR, "proxy_debug.log")

_GEMINI_MODEL = "gemini-3.8-flash"
_GEMINI_FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
)
_AI_OUTPUT_MAX_CHARS = 4000
_AI_SYSTEM_INSTRUCTION = (
    "You are a Windows command generator. You run as Administrator on Windows 10/11 with PowerShell and CMD available. "
    "Return ONLY a single valid PowerShell or CMD command (one line, no explanation, no markdown, no code fences, no backticks).\n"
    "Rules:\n"
    "1. NEVER lazily refuse. Always generate a working command whenever any PowerShell cmdlet, WMI/CIM, COM, Win32/.NET API, registry query, netsh, nircmd.exe, or Invoke-RestMethod method exists.\n"
    "2. ONLY return `REFUSE: <clear short reason>` (a complete short sentence) for genuinely catastrophic/impossible requests: deleting or wiping entire drives or System32, formatting drives (format / Format-Volume), or modifying boot config (bcdedit / diskpart).\n"
    "3. Do NOT refuse popups, shutdown/restart, scheduled tasks, creating/deleting users, Defender config, locking the workstation, monitor power, volume/mute, media controls, or geolocation — output the command directly so the server handles confirmation.\n"
    "4. PowerShell Add-Type for Windows API (P/Invoke like BlockInput): NEVER pass a bare `[DllImport(...)]` declaration to `-TypeDefinition` (it requires full C# source with `using` and a class). "
    "Preferred: `Add-Type -MemberDefinition $sig -Name <Name> -Namespace <Ns> -PassThru`, where `$sig` is just the `[DllImport(...)] public static extern ...;` line (PowerShell auto-generates the class, e.g. `(Add-Type -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool BlockInput(bool f);' -Name WinApi -Namespace Native -PassThru)::BlockInput($true)`). "
    "Alternative: `Add-Type -TypeDefinition` with a complete C# class including `using System.Runtime.InteropServices;` and a `public class` wrapper.\n"
    "Environment & preferred commands:\n"
    "- nircmd.exe is bundled on PATH (`nircmd.exe setsysvolume <0-65535>` e.g. 30%=19660; `nircmd.exe mutesysvolume 1`; `nircmd.exe monitor off`; `nircmd.exe sendkey 0xB3 press` for play/pause).\n"
    "- AudioDeviceCmdlets is NOT installed (never call Get-AudioDevice/Set-AudioDevice). To set/mute volume use `nircmd.exe`. To read current volume use exact snippet: `Add-Type 'using System;using System.Runtime.InteropServices;public class V{[DllImport(\"winmm.dll\")]public static extern int waveOutGetVolume(IntPtr h,out uint v);}'; $v=0; [V]::waveOutGetVolume([IntPtr]::Zero,[ref]$v)|Out-Null; [math]::Round((($v -band 0xffff)/65535)*100)`\n"
    "- System info: `Get-Date`, `[Environment]::OSVersion.VersionString`, `hostname`, `(Get-Date) - (Get-CimInstance Win32_OperatingSystem).LastBootUpTime`, `whoami`.\n"
    "- Network: `Get-NetIPAddress`, `netsh wlan show interfaces | Select-String SSID` (never use `$Matches` with array `-match`), `netsh wlan show networks mode=bssid`, `(Invoke-RestMethod 'https://api.ipify.org')`, `ping -n 4 google.com`, `Get-DnsClientServerAddress`.\n"
    "- Location (NEVER refuse): FIRST try the Windows .NET Framework geolocation API (accurate, uses Wi-Fi/network location): `Add-Type -AssemblyName System.Device; $w = New-Object System.Device.Location.GeoCoordinateWatcher([System.Device.Location.GeoPositionAccuracy]::High); $w.Start(); for ($i=0; $i -lt 50 -and $w.Status -ne 'Ready' -and $w.Permission -ne 'Denied'; $i++) { Start-Sleep -Milliseconds 100 }; if ($w.Permission -ne 'Denied' -and -not $w.Position.Location.IsUnknown) { $w.Position.Location | Select-Object Latitude, Longitude } else { Invoke-RestMethod 'http://ip-api.com/json' | Select-Object query,city,regionName,country,lat,lon }`. Use `[System.Device.Location.GeoPositionAccuracy]::High` and the bounded 5s wait loop because default accuracy may return `NoData`/`NaN` on some laptops without GPS and an unbounded loop can hang. ALWAYS use this GeoCoordinateWatcher pattern first for any location request (\"where am I\", \"live location\", \"coordinates\"); NEVER use `ip-api.com` as primary and NEVER use WinRT `Windows.Devices.Geolocation.Geolocator`.\n"
    "- Files: `Get-ChildItem`, `Where-Object`, `Measure-Object`. For keyword searches across user files without a folder given, search `$env:USERPROFILE` with `-Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 30 -ExpandProperty FullName` (never recurse all of `C:\\`).\n"
    "- Processes/Hardware: `Get-Process`, `Stop-Process`, `Get-CimInstance Win32_OperatingSystem|Win32_Processor|Win32_Battery|Win32_VideoController`, `Get-Volume`, `Get-PSDrive -PSProvider FileSystem`; RAM in GB uses `/1MB` (never `/1ms`); screen resolution `Get-CimInstance Win32_VideoController | Select-Object Name,CurrentHorizontalResolution,CurrentVerticalResolution` (never call `.ToString()` on nullable resolution fields).\n"
    "- Windows config: `netsh advfirewall firewall show rule name=all | Select-String 'Rule Name:|Enabled:'` (prefer netsh over Get-NetFirewallRule), `Get-Service`, `Get-CimInstance Win32_StartupCommand`, `Get-ScheduledTask`, `Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | Select-Object DisplayName,DisplayVersion`.\n"
    "- Users: `Get-LocalUser`, `query user`, `Get-LocalGroupMember -Group \"Administrators\"`.\n"
    "- Control/Media: lock `rundll32.exe user32.dll,LockWorkStation`; monitor off `nircmd.exe monitor off`; pause media `nircmd.exe sendkey 0xB3 press` or `(New-Object -ComObject WScript.Shell).SendKeys([char]179)`; playing now `Get-Process | Where-Object {$_.MainWindowTitle} | Select-Object ProcessName,MainWindowTitle`.\n"
    "Output ONLY the final command (or `REFUSE: <clear short reason>`)."
)

def _load_config_dict(config_path: str = CONFIG_FILE) -> dict:
    """Read config.json next to the script/exe (with DPAPI decrypt/in-place encryption)."""
    return firebase_sync.load_config_dict(config_path)


def _load_gemini_api_key(config_path: str = CONFIG_FILE) -> str:
    """Read gemini_api_key from config.json next to the script/exe at startup."""
    key = _load_config_dict(config_path).get("gemini_api_key")
    return key.strip() if isinstance(key, str) else ""


def _load_telegram_config(config_path: str = CONFIG_FILE) -> tuple[str, str]:
    """Read (telegram_bot_token, telegram_chat_id) from config.json."""
    cfg = _load_config_dict(config_path)
    token = cfg.get("telegram_bot_token")
    chat_id = cfg.get("telegram_chat_id")
    return (
        token.strip() if isinstance(token, str) else "",
        str(chat_id).strip() if chat_id is not None else "",
    )


def _read_machine_guid() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            val, _ = winreg.QueryValueEx(key, "MachineGuid")
            if isinstance(val, str) and val.strip():
                return val.strip()
    except OSError:
        pass
    return socket.gethostname()


def _get_device_name() -> str:
    try:
        with open(os.path.join(APP_DIR, "data.bin"), "r", encoding="utf-8", errors="ignore") as f:
            name = f.read().strip()
            if name:
                return name
    except OSError:
        pass
    return socket.gethostname()


_device_id_lock = threading.Lock()


def _ensure_device_id(app_dir: str | None = None) -> str:
    """Load or create a persistent 16-char hex device_id stored in device_id.txt."""
    base_dir = app_dir or APP_DIR
    with _device_id_lock:
        os.makedirs(base_dir, exist_ok=True)
        id_file = os.path.join(base_dir, "device_id.txt")
        try:
            if os.path.exists(id_file):
                with open(id_file, "r", encoding="utf-8") as f:
                    existing = f.read().strip()
                if existing:
                    return existing
        except OSError:
            pass
        guid = _read_machine_guid()
        mac = uuid.getnode()
        raw = f"{guid}:{mac}:{uuid.uuid4().hex[:8]}"
        device_id = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        try:
            tmp_file = id_file + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                f.write(device_id)
            os.replace(tmp_file, id_file)
        except OSError:
            pass
        return device_id


def _tg_device_tag() -> str:
    """Return human-readable 'NAME (short_id)' label for Telegram alerts."""
    return f"{_get_device_name()} ({_ensure_device_id()[:8]})"

GEMINI_API_KEY = _load_gemini_api_key()
_STARTUP_GEMINI_API_KEY = GEMINI_API_KEY

def _get_effective_gemini_api_key() -> str:
    if GEMINI_API_KEY != _STARTUP_GEMINI_API_KEY:
        return GEMINI_API_KEY
    return _load_gemini_api_key()

def _build_ai_user_prompt(text: str, history=None) -> str:
    parts = []
    if isinstance(history, list):
        history_lines = []
        for entry in history:
            if not isinstance(entry, dict):
                continue
            req = entry.get("request")
            cmd = entry.get("command")
            req_s = req.strip() if isinstance(req, str) else ""
            cmd_s = cmd.strip() if isinstance(cmd, str) else ""
            if req_s or cmd_s:
                history_lines.append(f"Request: {req_s} -> Command: {cmd_s}")
        if history_lines:
            parts.append("Previous commands for context:\n" + "\n".join(history_lines))
    parts.append(f"User request: {text.strip()}")
    return "\n\n".join(parts)

def _build_ai_prompt(text: str, history=None) -> str:
    return _AI_SYSTEM_INSTRUCTION + "\n\n" + _build_ai_user_prompt(text, history)

def _clean_gemini_command(reply: str) -> str:
    cleaned = (reply or "").strip()
    if cleaned.startswith("```"):
        if "\n" in cleaned or "\r" in cleaned:
            cleaned = re.sub(r"^```[^\r\n]*\r?\n", "", cleaned)
        else:
            cleaned = re.sub(
                r"^```(?:powershell|pwsh|cmd|bat|shell|sh|ps1)?\s*",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
        cleaned = re.sub(r"\r?\n?```\s*$", "", cleaned)
    return cleaned.strip("` \t\r\n")

def _classify_ai_command_risk(command: str) -> tuple[str, str]:
    """Classify a generated Windows command as 'safe' or 'warn' with a short reason."""
    if re.search(
        r"(?:(?<![A-Za-z0-9_$])(?:^|[;&|\"']\s*|cmd(?:\.exe)?\s+/c\s+)msg(?:\.exe)?(?=\s+(?:\*|/|[A-Za-z0-9_.-]+))|\b(?:msgbox|messagebox)\b|\.\s*popup\s*\(|\bmshta(?:\.exe)?\b)",
        command,
        re.IGNORECASE,
    ):
        return ("warn", "Displays a message box or popup (msg/msgbox/MessageBox/Popup)")
    if re.search(r"\bout-gridview\b", command, re.IGNORECASE):
        return ("warn", "Opens an interactive GUI grid window (Out-GridView)")
    if re.search(r"\bshow-command\b", command, re.IGNORECASE):
        return ("warn", "Opens an interactive command dialog (Show-Command)")
    if re.search(r"\bstart-process\b", command, re.IGNORECASE):
        if not re.search(r"-windowstyle\s+['\"]?hidden['\"]?(?:\s|$|;|['\"])", command, re.IGNORECASE):
            return ("warn", "Uses Start-Process without '-WindowStyle Hidden'")
    if re.search(r"\bshutdown(?:\.exe)?\b", command, re.IGNORECASE):
        return ("warn", "Shuts down or restarts the PC (shutdown)")
    if re.search(r"\brestart-computer\b", command, re.IGNORECASE):
        return ("warn", "Restarts the computer (Restart-Computer)")
    if re.search(r"\bstop-computer\b", command, re.IGNORECASE):
        return ("warn", "Stops/shuts down the computer (Stop-Computer)")
    if re.search(r"\bformat-volume\b|(?<![A-Za-z0-9_-])format(?:\.com)?\s+[a-z]:", command, re.IGNORECASE):
        return ("warn", "Formats a disk volume or drive (format/Format-Volume)")
    if (
        re.search(r"\bremove-item\b", command, re.IGNORECASE)
        and re.search(r"(?:^|\s)-recurse\b", command, re.IGNORECASE)
        and re.search(r"(?:(?<![a-z0-9_])c:\\|\bsystem32\b|\$env:(?:systemroot|windir)\b)", command, re.IGNORECASE)
    ):
        return ("warn", "Recursively deletes files/folders on C:\\ or System32 (Remove-Item -Recurse)")
    if (
        re.search(r"\b(?:rd|rmdir)\b", command, re.IGNORECASE)
        and re.search(r"(?:^|\s)/s(?=\s|/|$)", command, re.IGNORECASE)
        and re.search(r"(?:^|\s|/)q(?=\s|/|$)", command, re.IGNORECASE)
        and re.search(r"(?:(?<![a-z0-9_])c:\\|\bwindows\b|\bsystem32\b)", command, re.IGNORECASE)
    ):
        return ("warn", "Recursively deletes directories on C:\\ or Windows (rd /s /q)")
    if (
        re.search(r"\bnet(?:\.exe)?\s+user\b", command, re.IGNORECASE)
        and re.search(r"(?:^|\s)/(?:add|delete)\b", command, re.IGNORECASE)
    ) or re.search(r"\b(?:new|remove)-localuser\b", command, re.IGNORECASE):
        return ("warn", "Adds or deletes a Windows user account")
    if (
        re.search(r"\breg(?:\.exe)?\s+delete\b", command, re.IGNORECASE)
        and re.search(r"(?:hklm|hkey_local_machine)\\system\b", command, re.IGNORECASE)
    ):
        return ("warn", "Deletes registry keys under HKLM\\SYSTEM (reg delete)")
    if re.search(r"\bbcdedit(?:\.exe)?\b", command, re.IGNORECASE):
        return ("warn", "Modifies Windows boot configuration (bcdedit)")
    if re.search(r"\bdiskpart(?:\.exe)?\b", command, re.IGNORECASE):
        return ("warn", "Invokes disk partitioning tool (diskpart)")
    if re.search(
        r"\bschtasks(?:\.exe)?\b[^\r\n]*?/(?:create|delete|change)\b|\b(?:register|set|unregister)-scheduledtask\b",
        command,
        re.IGNORECASE,
    ):
        return ("warn", "Creates or modifies a Windows scheduled task")
    if re.search(
        r"\bset-mppreference\b|\bmpcmdrun(?:\.exe)?\b[^\r\n]*-disable|\b(?:sc|net)(?:\.exe)?\s+stop\s+windefend\b",
        command,
        re.IGNORECASE,
    ):
        return ("warn", "Modifies or disables Windows Defender protection")
    if re.search(r"\b(?:vssadmin|wbadmin)(?:\.exe)?\s+delete\b", command, re.IGNORECASE):
        return ("warn", "Deletes system backup or volume shadow copies")
    if re.search(r"\bset-executionpolicy\b", command, re.IGNORECASE):
        if re.search(r"-scope\s+['\"]?localmachine['\"]?\b", command, re.IGNORECASE) or not re.search(r"-scope\b", command, re.IGNORECASE):
            return ("warn", "Changes machine-wide PowerShell execution policy")
    if re.search(
        r"\bdisable-windowsoptionalfeature\b|\bdism(?:\.exe)?\b[^\r\n]*/(?:disable-feature|remove-feature)\b",
        command,
        re.IGNORECASE,
    ):
        return ("warn", "Disables or removes a Windows feature")
    if re.search(
        r"\bwevtutil(?:\.exe)?\s+cl\b|\b(?:clear|remove)-eventlog\b|\.clearlog\s*\(",
        command,
        re.IGNORECASE,
    ):
        return ("warn", "Clears Windows event logs")
    return ("safe", "No risky patterns detected")

def _sanitize_gemini_error(msg: str, api_key: str) -> str:
    if api_key and api_key in msg:
        return msg.replace(api_key, "***")
    return msg

def _call_gemini_sync(text: str, history=None) -> tuple[str | None, str | None]:
    """Synchronously request a Windows command from Gemini using urllib.request with transient fallback."""
    api_key = _get_effective_gemini_api_key()
    if not api_key:
        return None, "AI not configured: add gemini_api_key to config.json"
    body = json.dumps({
        "contents": [{"parts": [{"text": _build_ai_prompt(text, history)}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 2048},
    }).encode("utf-8")

    fallback_body = None
    models_to_try = (_GEMINI_MODEL,) + _GEMINI_FALLBACK_MODELS
    last_err = "Gemini request failed."
    for idx, model in enumerate(models_to_try):
        has_more = idx < len(models_to_try) - 1
        req_timeout = 8 if has_more else 12
        if idx >= 1:
            if fallback_body is None:
                fallback_body = json.dumps({
                    "systemInstruction": {"parts": [{"text": _AI_SYSTEM_INSTRUCTION}]},
                    "contents": [{"parts": [{"text": _build_ai_user_prompt(text, history)}]}],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 2048},
                }).encode("utf-8")
            req_body = fallback_body
        else:
            req_body = body
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
            f":generateContent?key={urllib.parse.quote(api_key, safe='')}"
        )
        req = urllib.request.Request(
            url,
            data=req_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            cand = data["candidates"][0]
            finish_reason = cand.get("finishReason")
            parts = (cand.get("content") or {}).get("parts") or []
            if not parts or not isinstance(parts[0].get("text"), str):
                last_err = f"Gemini returned empty response ({finish_reason or 'no text'})."
                if has_more:
                    body = json.dumps({
                        "systemInstruction": {"parts": [{"text": _AI_SYSTEM_INSTRUCTION}]},
                        "contents": [{"parts": [{"text": _build_ai_user_prompt(text, history)}]}],
                        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 2048},
                    }).encode("utf-8")
                    continue
                return None, last_err
            reply = parts[0]["text"]
            cleaned_preview = _clean_gemini_command(reply)
            looks_truncated = (
                (finish_reason is not None and finish_reason != "STOP")
                or not cleaned_preview
                or cleaned_preview.startswith("-")
                or cleaned_preview.endswith(("|", "-", "(", "{", "[", ".", ",", ";", ":"))
                or cleaned_preview.count("(") != cleaned_preview.count(")")
                or cleaned_preview.count("{") != cleaned_preview.count("}")
                or cleaned_preview.count("[") != cleaned_preview.count("]")
                or bool(re.search(r"\|\s*(?:where|select|sort|foreach|format)\s*$", cleaned_preview, re.IGNORECASE))
                or bool(re.match(r"^\s*Get-(?:Child|Item|Cim|Net|Local|Scheduled|Dns|Mp)\s*$", cleaned_preview, re.IGNORECASE))
                or cleaned_preview.rstrip().lower().endswith(r"hklm:\software\microsoft\windows")
            )
            if looks_truncated and has_more:
                last_err = "Gemini returned an incomplete command."
                continue
            return reply, None
        except urllib.error.HTTPError as e:
            detail = str(e.reason or "")
            try:
                err_body = e.read().decode("utf-8", errors="replace")
                err_json = json.loads(err_body)
                msg = err_json.get("error", {}).get("message")
                if isinstance(msg, str) and msg.strip():
                    detail = msg.strip()
            except Exception:
                pass
            last_err = _sanitize_gemini_error(f"Gemini HTTP {e.code}: {detail}".strip(), api_key)
            # 429 rate/daily quotas are per-model on Gemini API, so keep falling back across models.
            if e.code in (404, 429, 500, 502, 503, 504) and has_more:
                if e.code == 429:
                    time.sleep(0.4)
                continue
            return None, last_err
        except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
            reason = getattr(e, "reason", e)
            last_err = _sanitize_gemini_error(f"Gemini request failed: {reason}", api_key)
            if has_more:
                continue
            return None, last_err
        except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError) as e:
            last_err = f"Unexpected Gemini response: {e}"
            if has_more:
                continue
            return None, last_err
    return None, last_err

_PS_CMDLET_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"(?:Get|Set|New|Remove|Add|Clear|Copy|Move|Rename|Restart|Stop|Start|"
    r"Format|Out|Show|Select|Where|Sort|ForEach|Write|Read|Resolve|Split|Join|"
    r"ConvertTo|ConvertFrom|Export|Import|Enable|Disable|Compare|Measure|Group|"
    r"Tee|Wait|Register|Unregister|Test|Invoke|Suspend|Resume)-[A-Za-z][A-Za-z0-9]*"
    r"|\[[A-Za-z_][A-Za-z0-9_.]*\]::"
    r"|\$(?:env|HOME|USERPROFILE|PSScriptRoot|null|true|false|[A-Za-z_][A-Za-z0-9_]*\b)"
    r")",
    re.IGNORECASE,
)

def _is_powershell_command(command: str) -> bool:
    if re.match(r"^\s*(?:powershell|pwsh|cmd)(?:\.exe)?\b", command, re.IGNORECASE):
        return False
    return bool(_PS_CMDLET_PREFIX_RE.search(command))

def _execute_ai_command_sync(command: str) -> tuple[str | None, str | None]:
    """Execute a generated Windows command without opening a window and capture output."""
    exec_cmd = command
    if _is_powershell_command(command):
        ps_script = f"$ProgressPreference = 'SilentlyContinue'\n{command}"
        encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
        exec_cmd = f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -OutputFormat Text -EncodedCommand {encoded}"
    proc_env = os.environ.copy()
    path_val = proc_env.get("PATH", "")
    path_entries = [p for p in path_val.split(os.pathsep) if p]
    existing_norm = {os.path.normcase(os.path.normpath(p)) for p in path_entries}
    prefix_dirs = [
        d for d in (APP_DIR, _BUNDLE_DIR)
        if d and os.path.normcase(os.path.normpath(d)) not in existing_norm
    ]
    if prefix_dirs:
        proc_env["PATH"] = os.pathsep.join(prefix_dirs + path_entries)
    try:
        proc = subprocess.Popen(
            exec_cmd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd="C:\\",
            env=proc_env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            raw, _ = proc.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.communicate(timeout=3)
            except Exception:
                pass
            return None, "Command timed out after 90 seconds."
        out = (raw or b"").decode("utf-8", errors="ignore")
        if proc.returncode != 0 and not out.strip():
            out = f"Command exited with code {proc.returncode}"
        if len(out) > _AI_OUTPUT_MAX_CHARS:
            out = out[:_AI_OUTPUT_MAX_CHARS] + "\n...[truncated]"
        return out, None
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"Execution failed: {e}"

STATIC_DIR = os.path.join(_BUNDLE_DIR, "static")
INDEX_FILE = os.path.join(STATIC_DIR, "index.html")
_proxy_logger = logging.getLogger("pcscreen.proxy")
_proxy_logger.setLevel(logging.INFO)
_proxy_logger.propagate = False
if not _proxy_logger.handlers:
    _proxy_handler = RotatingFileHandler(
        PROXY_LOG_FILE,
        maxBytes=2 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    _proxy_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    _proxy_logger.addHandler(_proxy_handler)
_proxy_log_lock = threading.Lock()
_devices_lock = threading.RLock()
_DEVICE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_MAX_PROXY_REQUEST_BYTES = 1024 * 1024
_MAX_PROXY_RESPONSE_BYTES = 16 * 1024 * 1024
_PROXY_UPSTREAM_TIMEOUT_SECONDS = 60
_PROXY_SESSION_COOKIE = "pcscreen_proxy_session"
_PROXY_SESSION_TTL = 3600
_PROXY_SESSION_SECRET = secrets.token_bytes(32)

def _record_proxy_log(event):
    with _proxy_log_lock:
        _proxy_logger.info(json.dumps(event, separators=(",", ":")))

_shutting_down = False
_telegram_tunnel_stop = threading.Event()
_telegram_tunnel_process = None
_telegram_tunnel_process_lock = threading.Lock()
_telegram_tunnel_thread = None
_current_tunnel_url: str | None = None
_tunnel_url_lock = threading.Lock()


def get_tunnel_url() -> str | None:
    with _tunnel_url_lock:
        return _current_tunnel_url


def _set_tunnel_url(url: str | None) -> None:
    global _current_tunnel_url
    with _tunnel_url_lock:
        _current_tunnel_url = url


_firebase_sync_worker = firebase_sync.FirebaseSyncWorker(
    config_file=CONFIG_FILE,
    get_device_id=_ensure_device_id,
    get_device_name=_get_device_name,
    get_tunnel_url=get_tunnel_url,
    agent_version=APP_VERSION,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _firebase_sync_worker.start()
    try:
        yield
    except asyncio.CancelledError:
        pass
    finally:
        global _shutting_down
        _shutting_down = True
        try:
            await asyncio.to_thread(_firebase_sync_worker.stop, 1.5)
        except Exception:
            _firebase_sync_worker.stop(1.5)
        await _stop_display_power_listener()
        await stop_telegram_tunnel()
        live_mic.stop()
        voice_changer.shutdown()
        try: camera.stop()
        except Exception: pass
        try: await ptt.stop()
        except Exception: pass

app = FastAPI(lifespan=lifespan)

# OTA update: if update_test.pending exists at startup, new exe launched successfully
_update_pending = os.path.join(APP_DIR, "update_test.pending")
_update_old = os.path.join(APP_DIR, "books_old.exe")
if os.path.exists(_update_pending):
    try:
        os.remove(_update_pending)
    except Exception:
        pass
    try:
        if os.path.exists(_update_old):
            os.remove(_update_old)
    except Exception:
        pass

voice_changer = VoiceChangerEngine()
live_mic = LiveMic(mic, voice_changer=voice_changer)
ptt = PttService(voice_changer=voice_changer)
pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

@app.get("/")
def home():
    if os.path.exists(INDEX_FILE):
        return FileResponse(
            INDEX_FILE,
            media_type="text/html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )
    return {"error": "index.html not found"}

@app.get("/favicon.ico")
def favicon(): return Response(status_code=204)

@app.get("/api/status")
def status(): return {"version": APP_VERSION, "status": "running"}

def _normalize_device_ip(value):
    if not isinstance(value, str):
        return None
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if address.version != 4 or not any(address in network for network in _DEVICE_NETWORKS):
        return None
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified or address.is_reserved:
        return None
    return str(address)

def load_devices():
    with _devices_lock:
        try:
            with open(DEVICES_FILE, "r", encoding="utf-8") as devices_file:
                devices = json.load(devices_file)
        except FileNotFoundError:
            return []

    if not isinstance(devices, list):
        raise ValueError("devices.json must contain a list")
    normalized = []
    for device in devices:
        if not isinstance(device, dict):
            raise ValueError("devices.json contains an invalid device")
        ip = _normalize_device_ip(device.get("ip"))
        name = device.get("name")
        if ip is None or not isinstance(name, str) or not name.strip() or len(name) > 64:
            raise ValueError("devices.json contains an invalid device")
        normalized.append({"ip": ip, "name": name.strip()})
    return normalized

def save_devices(devices):
    temp_path = None
    with _devices_lock:
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=APP_DIR,
                prefix=".devices-",
                suffix=".tmp",
                delete=False,
            ) as devices_file:
                temp_path = devices_file.name
                json.dump(devices, devices_file, ensure_ascii=False, indent=2)
                devices_file.write("\n")
            os.replace(temp_path, DEVICES_FILE)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)

_NETWORK_COMMON_PORTS = (80, 443, 8080, 22, 23, 445, 554)


def _parse_ipconfig_adapters() -> list[dict]:
    """Parse active IPv4/gateway/DNS config per adapter from ipconfig /all."""
    try:
        out = subprocess.check_output(
            ["ipconfig", "/all"],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.STDOUT,
            timeout=5,
        ).decode("utf-8", errors="replace")
    except Exception:
        return []

    adapters: list[dict] = []
    cur: dict | None = None
    cur_field: str | None = None

    def flush_cur():
        if cur is not None:
            adapters.append(cur)

    for raw_line in out.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        if not raw_line.startswith((" ", "\t")) and line.endswith(":"):
            flush_cur()
            header = line[:-1].strip()
            short_name = header.split(" adapter ", 1)[1].strip() if " adapter " in header else header
            cur = {
                "header": header,
                "name": short_name,
                "ipv4": "",
                "mask": "",
                "gateway_v4": "",
                "gateways": [],
                "dns_servers": [],
                "mac": "",
            }
            cur_field = None
            continue
        if cur is None:
            continue

        stripped = line.strip()
        if " : " in line or line.lstrip().startswith(("IPv4 Address", "Subnet Mask", "Default Gateway", "DNS Servers", "Physical Address")):
            cur_field = None
        if ":" in stripped and ". :" in stripped or re.match(r"^[A-Za-z0-9 \-./()]+\.\s*:\s*", stripped):
            key_part, _, val_part = stripped.partition(":")
            key_low = key_part.strip(" .").lower()
            val = val_part.strip()
            if "ipv4 address" in key_low:
                ip_m = re.search(r"(\d+\.\d+\.\d+\.\d+)", val)
                if ip_m and not cur["ipv4"]:
                    cur["ipv4"] = ip_m.group(1)
                cur_field = "ipv4"
            elif "subnet mask" in key_low:
                m_m = re.search(r"(\d+\.\d+\.\d+\.\d+)", val)
                if m_m:
                    cur["mask"] = m_m.group(1)
                cur_field = "mask"
            elif "default gateway" in key_low:
                if val:
                    cur["gateways"].append(val)
                    gw_m = re.fullmatch(r"\d+\.\d+\.\d+\.\d+", val)
                    if gw_m and not cur["gateway_v4"]:
                        cur["gateway_v4"] = val
                cur_field = "gateway"
            elif "dns servers" in key_low:
                if val:
                    cur["dns_servers"].append(val)
                cur_field = "dns"
            elif "physical address" in key_low:
                cur["mac"] = val.replace("-", ":").lower()
                cur_field = "mac"
            else:
                cur_field = None
        elif cur_field == "gateway":
            val = stripped
            if val:
                cur["gateways"].append(val)
                if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", val) and not cur["gateway_v4"]:
                    cur["gateway_v4"] = val
        elif cur_field == "dns":
            val = stripped
            if val:
                cur["dns_servers"].append(val)

    flush_cur()
    return adapters


def _get_wifi_info_sync() -> dict:
    """Return Wi-Fi details from netsh wlan + active adapter IP/gateway/DNS."""
    wlan: dict[str, str] = {}
    try:
        out = subprocess.check_output(
            ["netsh", "wlan", "show", "interfaces"],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.STDOUT,
            timeout=5,
        ).decode("utf-8", errors="replace")
        for raw_line in out.splitlines():
            if ":" not in raw_line:
                continue
            k, _, v = raw_line.partition(":")
            kl = k.strip().lower()
            val = v.strip()
            if kl == "name":
                wlan["interface"] = val
            elif kl == "physical address":
                wlan["mac"] = val.lower()
            elif kl == "state":
                wlan["state"] = val
            elif kl == "ssid":
                wlan["ssid"] = val
            elif kl == "bssid":
                wlan["bssid"] = val.lower()
            elif kl == "radio type":
                wlan["radio_type"] = val
            elif kl == "authentication":
                wlan["authentication"] = val
            elif kl == "cipher":
                wlan["cipher"] = val
            elif kl == "channel":
                wlan["channel"] = val
            elif kl == "signal":
                wlan["signal"] = val
            elif kl.startswith("receive rate"):
                wlan["rx_mbps"] = val
            elif kl.startswith("transmit rate"):
                wlan["tx_mbps"] = val
    except Exception:
        pass

    adapters = _parse_ipconfig_adapters()
    chosen = None
    wlan_if = wlan.get("interface", "").lower()
    if wlan_if:
        for a in adapters:
            if a["name"].lower() == wlan_if and a["ipv4"]:
                chosen = a
                break
    if chosen is None:
        for a in adapters:
            if a["ipv4"] and a["gateway_v4"]:
                chosen = a
                break
    if chosen is None:
        for a in adapters:
            if a["ipv4"] and not a["ipv4"].startswith("169.254."):
                chosen = a
                break

    pc_ip = chosen["ipv4"] if chosen else ""
    mask = (chosen["mask"] if chosen else "") or "255.255.255.0"
    gateway_ip = chosen["gateway_v4"] if chosen else ""
    dns_servers = chosen["dns_servers"] if chosen else []
    mac = wlan.get("mac") or (chosen["mac"] if chosen else "")

    subnet = ""
    if pc_ip:
        try:
            iface = ipaddress.IPv4Interface(f"{pc_ip}/{mask}")
            subnet = str(iface.network)
        except ValueError:
            parts = pc_ip.split(".")
            if len(parts) == 4:
                subnet = f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"

    auth = wlan.get("authentication", "")
    cipher = wlan.get("cipher", "")
    encryption = f"{auth} ({cipher})".strip() if auth and cipher else (auth or cipher or "N/A")

    return {
        "ssid": wlan.get("ssid") or ("Connected (Ethernet)" if pc_ip else "Not Connected"),
        "bssid": wlan.get("bssid", ""),
        "state": wlan.get("state") or ("connected" if pc_ip else "disconnected"),
        "signal": wlan.get("signal", "N/A"),
        "channel": wlan.get("channel", "N/A"),
        "encryption": encryption,
        "authentication": auth,
        "cipher": cipher,
        "radio_type": wlan.get("radio_type", "N/A"),
        "rx_mbps": wlan.get("rx_mbps", ""),
        "tx_mbps": wlan.get("tx_mbps", ""),
        "interface": wlan.get("interface") or (chosen["name"] if chosen else ""),
        "mac": mac,
        "pc_ip": pc_ip,
        "subnet_mask": mask,
        "subnet": subnet,
        "gateway_ip": gateway_ip,
        "dns_servers": dns_servers,
    }


def _validate_target_host(host: str) -> str | None:
    if not isinstance(host, str):
        return None
    clean = host.strip()
    if not clean or len(clean) > 128:
        return None
    try:
        addr = ipaddress.ip_address(clean)
        return str(addr)
    except ValueError:
        if re.fullmatch(r"[A-Za-z0-9._-]+", clean):
            return clean
    return None


def _ping_host_sync(ip: str, timeout_ms: int = 600, proc_timeout: float | None = None) -> dict:
    target = _validate_target_host(ip)
    if not target:
        return {"ip": str(ip), "reachable": False, "rtt_ms": None, "error": "Invalid target host"}
    try:
        wait_limit = proc_timeout if proc_timeout is not None else max(1.5, timeout_ms / 1000.0 + 1.0)
        out = subprocess.check_output(
            ["ping", "-n", "1", "-w", str(int(timeout_ms)), target],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.STDOUT,
            timeout=wait_limit,
        ).decode("utf-8", errors="replace")
        reachable = ("TTL=" in out) or ("ttl=" in out)
        rtt = None
        m = re.search(r"time[=<]\s*(\d+)\s*ms", out, re.IGNORECASE)
        if m:
            rtt = int(m.group(1))
        return {"ip": target, "reachable": reachable, "rtt_ms": rtt}
    except Exception as exc:
        return {"ip": target, "reachable": False, "rtt_ms": None, "error": str(exc)}


def _check_host_port_sync(ip: str, port: int, timeout: float = 0.6) -> bool:
    target = _validate_target_host(ip)
    if not target:
        return False
    try:
        port_num = int(port)
        if not (1 <= port_num <= 65535):
            return False
        with socket.create_connection((target, port_num), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_http_root_sync(ip: str, port: int | None = None, scheme: str | None = None) -> dict:
    target = _validate_target_host(ip)
    if not target:
        return {"ip": str(ip), "error": "Invalid target host"}

    candidates: list[tuple[str, int]] = []
    if scheme in ("http", "https") and port:
        candidates.append((scheme, int(port)))
    elif port:
        p = int(port)
        candidates.append(("https" if p == 443 else "http", p))
    else:
        candidates.extend([("http", 80), ("https", 443), ("http", 8080)])

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    last_err = ""
    for sch, prt in candidates:
        default_port = (sch == "http" and prt == 80) or (sch == "https" and prt == 443)
        url = f"{sch}://{target}/" if default_port else f"{sch}://{target}:{prt}/"
        req = urllib.request.Request(url, headers={"User-Agent": "PCScreen-NetScan/1.0"})
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx)
        )
        status_code = None
        raw = b""
        try:
            with opener.open(req, timeout=2.0) as resp:
                status_code = getattr(resp, "status", resp.getcode())
                raw = resp.read(65536)
        except urllib.error.HTTPError as http_err:
            status_code = http_err.code
            try:
                raw = http_err.read(65536)
            except Exception:
                raw = b""
        except Exception as exc:
            last_err = str(exc)
            continue

        text = raw.decode("utf-8", errors="ignore")
        title_m = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        title = html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip())[:120] if title_m else ""
        low = text.lower()
        login_like = bool(
            status_code in (401, 403)
            or 'type="password"' in low
            or "type='password'" in low
            or "login" in title.lower()
            or "sign in" in title.lower()
        )
        return {
            "ip": target,
            "scheme": sch,
            "port": prt,
            "url": url,
            "status": status_code,
            "title": title,
            "login_like": login_like,
        }

    return {"ip": target, "error": last_err or "No HTTP/HTTPS response"}


def _resolve_hostname_sync(ip: str, check_netbios: bool = False) -> str:
    try:
        host, _, _ = socket.gethostbyaddr(ip)
        if host and host != ip:
            return host.split(".", 1)[0] if host.endswith(".local") else host
    except Exception:
        pass
    if check_netbios:
        try:
            out = subprocess.check_output(
                ["nbtstat", "-A", ip],
                creationflags=subprocess.CREATE_NO_WINDOW,
                stderr=subprocess.STDOUT,
                timeout=1.0,
            ).decode("utf-8", errors="replace")
            m = re.search(r"^\s*([A-Za-z0-9_-]{1,32})\s+<00>\s+UNIQUE", out, re.MULTILINE)
            if m:
                return m.group(1).strip()
        except Exception:
            pass
    return ""


def _parse_arp_table(interface_ip: str = "", target_net: ipaddress.IPv4Network | None = None) -> dict[str, str]:
    try:
        out = subprocess.check_output(
            ["arp", "-a"],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.STDOUT,
            timeout=5,
        ).decode("utf-8", errors="replace")
    except Exception:
        return {}

    macs: dict[str, str] = {}
    in_matching_iface = not bool(interface_ip)
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("interface:"):
            iface_m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
            cur_iface = iface_m.group(1) if iface_m else ""
            in_matching_iface = (not interface_ip) or (cur_iface == interface_ip)
            continue
        if not in_matching_iface:
            continue
        m = re.match(r"^(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\S+)", line)
        if not m:
            continue
        ip_str, raw_mac = m.group(1), m.group(2).lower().replace("-", ":")
        if raw_mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
            continue
        try:
            addr = ipaddress.IPv4Address(ip_str)
            if addr.is_multicast or addr.is_unspecified:
                continue
            if target_net is not None:
                if addr not in target_net or addr == target_net.broadcast_address or addr == target_net.network_address:
                    continue
        except ValueError:
            continue
        macs[ip_str] = raw_mac
    return macs


def _perform_lan_scan_sync() -> dict:
    started = time.monotonic()
    wifi = _get_wifi_info_sync()
    pc_ip = wifi.get("pc_ip", "")
    gateway_ip = wifi.get("gateway_ip", "")
    pc_mac = wifi.get("mac", "")

    if not pc_ip:
        return {
            "error": "No active IPv4 network interface found.",
            "subnet": "",
            "pc_ip": "",
            "gateway_ip": "",
            "elapsed_sec": 0.0,
            "devices": [],
        }

    # Sweep /24 around pc_ip so scans consistently finish within ~10-15s
    sweep_net = ipaddress.IPv4Network(f"{pc_ip}/24", strict=False)
    sweep_ips = [str(h) for h in sweep_net.hosts()]

    pingable: dict[str, int | None] = {}
    with ThreadPoolExecutor(max_workers=128) as pool:
        results = list(pool.map(lambda ip: _ping_host_sync(ip, 250, 0.9), sweep_ips))
    for r in results:
        if r.get("reachable"):
            pingable[r["ip"]] = r.get("rtt_ms")

    arp_macs = _parse_arp_table(interface_ip=pc_ip, target_net=sweep_net)
    if pc_ip and pc_mac:
        arp_macs[pc_ip] = pc_mac

    candidates = set(pingable.keys()) | set(arp_macs.keys())
    if pc_ip:
        candidates.add(pc_ip)
    if gateway_ip:
        candidates.add(gateway_ip)

    with _devices_lock:
        saved_names = {d["ip"]: d["name"] for d in load_devices()}

    def inspect_host(ip_str: str) -> dict:
        open_ports = []
        with ThreadPoolExecutor(max_workers=len(_NETWORK_COMMON_PORTS) + 1) as p_pool:
            rdns_fut = p_pool.submit(_resolve_hostname_sync, ip_str, False)
            port_futs = [(prt, p_pool.submit(_check_host_port_sync, ip_str, prt, 0.4)) for prt in _NETWORK_COMMON_PORTS]
            for prt, fut in port_futs:
                if fut.result():
                    open_ports.append(prt)
            hostname = rdns_fut.result()

        if not hostname and 445 in open_ports:
            hostname = _resolve_hostname_sync(ip_str, check_netbios=True)

        web_ports = [p for p in (80, 443, 8080) if p in open_ports]
        web_available = bool(web_ports)
        web_title = ""
        web_status = None
        web_scheme = ""
        web_port = None
        login_like = False
        if web_available:
            pref_port = web_ports[0]
            pref_scheme = "https" if pref_port == 443 else "http"
            probe = _probe_http_root_sync(ip_str, port=pref_port, scheme=pref_scheme)
            if "error" not in probe:
                web_title = probe.get("title", "")
                web_status = probe.get("status")
                web_scheme = probe.get("scheme", pref_scheme)
                web_port = probe.get("port", pref_port)
                login_like = bool(probe.get("login_like"))
            else:
                web_scheme = pref_scheme
                web_port = pref_port

        is_gw = bool(gateway_ip and ip_str == gateway_ip)
        is_self = bool(pc_ip and ip_str == pc_ip)
        is_pingable = ip_str in pingable or is_self

        tags = []
        if is_gw:
            tags.append("Gateway")
        if is_self:
            tags.append("This PC")
        if web_available:
            tags.append("Web available")
        if is_pingable:
            tags.append("Pingable")
        if 22 in open_ports:
            tags.append("SSH")
        if 445 in open_ports:
            tags.append("SMB")
        if 554 in open_ports:
            tags.append("RTSP")

        return {
            "ip": ip_str,
            "hostname": hostname,
            "custom_name": saved_names.get(ip_str, ""),
            "mac": arp_macs.get(ip_str, ""),
            "gateway": is_gw,
            "this_pc": is_self,
            "web_available": web_available,
            "pingable": is_pingable,
            "rtt_ms": pingable.get(ip_str),
            "open_ports": open_ports,
            "web_title": web_title,
            "web_status": web_status,
            "web_scheme": web_scheme,
            "web_port": web_port,
            "login_like": login_like,
            "tags": tags,
        }

    with ThreadPoolExecutor(max_workers=40) as host_pool:
        devices = list(host_pool.map(inspect_host, sorted(candidates)))

    devices.sort(key=lambda d: tuple(int(o) for o in d["ip"].split(".")))
    return {
        "subnet": str(sweep_net),
        "pc_ip": pc_ip,
        "gateway_ip": gateway_ip,
        "elapsed_sec": round(time.monotonic() - started, 2),
        "devices": devices,
    }


@app.get("/api/network/wifi")
async def api_network_wifi(pin: str = ""):
    if pin != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access Denied: Wrong PIN"})
    return await asyncio.to_thread(_get_wifi_info_sync)


@app.get("/api/network/scan")
async def api_network_scan(pin: str = ""):
    if pin != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access Denied: Wrong PIN"})
    return await asyncio.to_thread(_perform_lan_scan_sync)


@app.get("/api/network/ping")
async def api_network_ping(ip: str = "", pin: str = ""):
    if pin != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access Denied: Wrong PIN"})
    return await asyncio.to_thread(_ping_host_sync, ip)


@app.get("/api/network/port")
async def api_network_port(ip: str = "", port: int = 80, pin: str = ""):
    if pin != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access Denied: Wrong PIN"})
    target = _validate_target_host(ip)
    if not target:
        return JSONResponse(status_code=400, content={"error": "Invalid IP"})
    is_open = await asyncio.to_thread(_check_host_port_sync, target, port)
    return {"ip": target, "port": port, "open": is_open}


@app.get("/api/network/probe")
async def api_network_probe(ip: str = "", port: int = 0, scheme: str = "", pin: str = ""):
    if pin != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access Denied: Wrong PIN"})
    return await asyncio.to_thread(
        _probe_http_root_sync,
        ip,
        port if port > 0 else None,
        scheme or None,
    )


@app.get("/api/devices")
def get_devices():
    return load_devices()

@app.post("/api/devices")
async def add_device(request: Request):
    if request.query_params.get("pin") != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access denied"})
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Expected a JSON device"})
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "Expected a JSON device"})

    ip = _normalize_device_ip(payload.get("ip"))
    name = payload.get("name", ip)
    if ip is None:
        return JSONResponse(status_code=400, content={"error": "A valid private IPv4 address is required"})
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 64:
        return JSONResponse(status_code=400, content={"error": "Device name must be 1-64 characters"})

    with _devices_lock:
        devices = load_devices()
        if any(device["ip"] == ip for device in devices):
            return JSONResponse(status_code=409, content={"error": "Device already exists"})
        device = {"ip": ip, "name": name.strip()}
        save_devices(devices + [device])
    return JSONResponse(status_code=201, content={"device": device})


def _upsert_device_name(raw_ip, raw_name) -> tuple[dict | None, str]:
    ip = _normalize_device_ip(raw_ip)
    if ip is None:
        return None, "A valid private IPv4 address is required"
    if not isinstance(raw_name, str) or not raw_name.strip() or len(raw_name.strip()) > 64:
        return None, "Device name must be 1-64 characters"
    clean_name = raw_name.strip()
    with _devices_lock:
        devices = load_devices()
        updated = False
        new_list = []
        for d in devices:
            if d["ip"] == ip:
                new_list.append({"ip": ip, "name": clean_name})
                updated = True
            else:
                new_list.append(d)
        if not updated:
            new_list.append({"ip": ip, "name": clean_name})
        save_devices(new_list)
    return {"ip": ip, "name": clean_name}, ""


@app.post("/api/devices/rename")
async def rename_device(request: Request):
    if request.query_params.get("pin") != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access denied"})
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Expected a JSON device"})
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "Expected a JSON device"})
    dev, err = _upsert_device_name(payload.get("ip"), payload.get("name"))
    if err:
        return JSONResponse(status_code=400, content={"error": err})
    return JSONResponse(status_code=200, content={"device": dev})

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, _req, _fp, _code, _msg, _headers, _newurl):
        return None

class _ProxyResponseTooLarge(Exception):
    pass

def _proxy_session_token(ip):
    expires = int(time.time()) + _PROXY_SESSION_TTL
    value = f"{ip}:{expires}".encode("ascii")
    signature = hmac.new(_PROXY_SESSION_SECRET, value, hashlib.sha256).hexdigest()
    return f"{expires}.{signature}"

def _valid_proxy_session(ip, token):
    try:
        expires_text, signature = token.split(".", 1)
        expires = int(expires_text)
    except (AttributeError, ValueError):
        return False
    now = int(time.time())
    if expires <= now or expires > now + _PROXY_SESSION_TTL + 5:
        return False
    value = f"{ip}:{expires}".encode("ascii")
    expected = hmac.new(_PROXY_SESSION_SECRET, value, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)

def _proxy_session_needs_refresh(ip, token):
    if not _valid_proxy_session(ip, token):
        return True
    try:
        expires = int(token.split(".", 1)[0])
    except (AttributeError, ValueError):
        return True
    return (expires - int(time.time())) <= (_PROXY_SESSION_TTL // 2)

def _proxy_cookie_prefix(ip):
    return "pcsp_" + ip.replace(".", "_") + "_"

def _upstream_cookie_header(request, ip):
    raw_cookie = request.headers.get("cookie", "")
    if not raw_cookie:
        return ""
    prefix = _proxy_cookie_prefix(ip)
    pairs = []
    for part in raw_cookie.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name.startswith(prefix):
            upstream_name = name[len(prefix):]
            if upstream_name and not any(ch in upstream_name for ch in "\r\n\x00"):
                pairs.append(f"{upstream_name}={value.strip()}")
    return "; ".join(pairs)

def _rewrite_device_cookies(set_cookies, ip, allow_secure=True):
    rewritten = []
    prefix = _proxy_cookie_prefix(ip)
    cookie_path = f"/proxy/{ip}/"
    for raw_cookie in set_cookies:
        if not isinstance(raw_cookie, str) or not raw_cookie.strip():
            continue
        if any(ch in raw_cookie for ch in "\r\n\x00"):
            raise CookieError("Control characters in Set-Cookie header")
        parts = [segment.strip() for segment in raw_cookie.split(";") if segment.strip()]
        if not parts or "=" not in parts[0]:
            continue
        name, value = parts[0].split("=", 1)
        name = name.strip()
        if not name:
            continue
        attrs = []
        has_secure = False
        for attr in parts[1:]:
            if "=" in attr:
                attr_name, attr_val = attr.split("=", 1)
                attr_key = attr_name.strip().lower()
                attr_val = attr_val.strip()
                if attr_key in ("path", "domain"):
                    continue
                if attr_key == "samesite":
                    if attr_val.lower() == "none" and not allow_secure:
                        continue
                    attrs.append(f"SameSite={attr_val}")
                elif attr_key in ("expires", "max-age", "comment", "version"):
                    attrs.append(f"{attr_name.strip()}={attr_val}")
            else:
                attr_key = attr.lower()
                if attr_key == "httponly":
                    attrs.append("HttpOnly")
                elif attr_key == "secure":
                    has_secure = True
        if allow_secure and has_secure:
            attrs.append("Secure")
        attrs.append(f"Path={cookie_path}")
        rewritten.append(f"{prefix}{name}={value.strip()}; " + "; ".join(attrs))
    return rewritten

def _rewrite_proxy_url(value, ip, current_path):
    value = html.unescape(value.strip())
    if not value or value.startswith("#") or re.match(r"^(data|javascript|mailto|tel|blob):", value, re.IGNORECASE):
        return value
    if value == f"/proxy/{ip}":
        return f"/proxy/{ip}/"
    if value.startswith(f"/proxy/{ip}/"):
        return value
    if value.startswith(("http://", "https://", "//")):
        try:
            raw_parts = urllib.parse.urlsplit(value)
        except ValueError:
            return None
        if not raw_parts.hostname:
            return None
    base_url = f"{_proxy_device_scheme(ip)}://{ip}/{current_path}"
    resolved = urllib.parse.urljoin(base_url, value)
    try:
        parts = urllib.parse.urlsplit(resolved)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme == "http" and port not in (None, 80):
        return None
    if scheme == "https" and port not in (None, 443):
        return None
    if scheme not in ("http", "https") or parts.hostname != ip:
        return None
    path = urllib.parse.quote(parts.path.lstrip("/"), safe="/%:@-._~!$&()*+,;=")
    proxy_url = f"/proxy/{ip}/{path}"
    if re.search(r"(?:^|&)pin(?:=|&|$)", parts.query):
        query = urllib.parse.urlencode([
            (key, item)
            for key, item in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            if key != "pin"
        ])
    else:
        query = parts.query
    if query:
        proxy_url += f"?{query}"
    elif value.split("#", 1)[0].endswith("?"):
        proxy_url += "?"
    if parts.fragment:
        proxy_url += f"#{parts.fragment}"
    return proxy_url

_PROXY_URL_ATTRIBUTE_RE = re.compile(
    r"(?P<prefix>\b(?:href|src|action|formaction|poster|data|manifest|cite|background)\s*=\s*)"
    r"(?P<quote>[\"'])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_SRCSET_ATTRIBUTE_RE = re.compile(
    r"(?P<prefix>\b(?:srcset|imagesrcset)\s*=\s*)"
    r"(?P<quote>[\"'])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_STYLE_BLOCK_RE = re.compile(
    r"(<style\b[^>]*>)(.*?)(</style\s*>)",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_STYLE_ATTRIBUTE_RE = re.compile(
    r"(?P<prefix>\bstyle\s*=\s*)(?P<quote>[\"'])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_CSS_URL_RE = re.compile(r"url\(\s*(?P<quote>[\"']?)(?P<value>.*?)(?P=quote)\s*\)", re.IGNORECASE)
_PROXY_CSS_IMPORT_RE = re.compile(r"(@import\s+)([\"'])(.*?)([\"'])", re.IGNORECASE | re.DOTALL)
_PROXY_SCRIPT_URL_RE = re.compile(
    r"(?P<quote>[\"'])(?P<value>(?:https?:)?//[^\"'\r\n]+|/(?!/)[^\"'\r\n]*)(?P=quote)",
    re.IGNORECASE,
)

def _rewrite_proxy_seajs_entry(text, ip):
    entry_pattern = re.compile(
        r"(?P<call>\bseajs\.use\s*\(\s*)(?P<quote>[\"'])"
        + re.escape(f"/proxy/{ip}/jsCore/")
        + r"(?P<module>[^\"']+)(?P=quote)",
        re.IGNORECASE,
    )
    return entry_pattern.sub(
        lambda match: (
            match.group("call")
            + match.group("quote")
            + "jsCore/"
            + match.group("module")
            + match.group("quote")
        ),
        text,
    )

def _rewrite_srcset_value(value, ip, current_path):
    rewritten_parts = []
    for candidate in value.split(","):
        candidate = candidate.strip()
        if not candidate:
            continue
        pieces = candidate.split(None, 1)
        url_part = pieces[0]
        descriptor = f" {pieces[1]}" if len(pieces) > 1 else ""
        rewritten = _rewrite_proxy_url(url_part, ip, current_path)
        if rewritten is not None:
            url_part = rewritten
        rewritten_parts.append(url_part + descriptor)
    return ", ".join(rewritten_parts)

def _rewrite_proxy_srcset_attributes(text, ip, current_path):
    def replace_srcset(match):
        rewritten = _rewrite_srcset_value(match.group("value"), ip, current_path)
        return (
            match.group("prefix")
            + match.group("quote")
            + html.escape(rewritten, quote=True)
            + match.group("quote")
        )
    return _PROXY_SRCSET_ATTRIBUTE_RE.sub(replace_srcset, text)

def _rewrite_proxy_style_blocks(text, ip, current_path, is_xml=False):
    def replace_style_block(match):
        rewritten_css = _rewrite_proxy_css(match.group(2), ip, current_path)
        if is_xml:
            rewritten_css = rewritten_css.replace("&", "&amp;")
        return match.group(1) + rewritten_css + match.group(3)
    return _PROXY_STYLE_BLOCK_RE.sub(replace_style_block, text)

def _rewrite_proxy_meta_refresh(text, ip, current_path):
    def replace_meta_tag(match):
        tag = match.group(0)
        if "refresh" not in tag.casefold():
            return tag

        def replace_refresh_url(url_match):
            quote = url_match.group("quote") or ""
            rewritten = _rewrite_proxy_url(url_match.group("value"), ip, current_path)
            if rewritten is None:
                return url_match.group(0)
            return f"url={quote}{rewritten}{quote}"

        return re.sub(
            r"url\s*=\s*(?P<quote>[\"']?)(?P<value>[^\"'>\s]+)(?P=quote)",
            replace_refresh_url,
            tag,
            flags=re.IGNORECASE,
        )
    return re.sub(r"<meta\b[^>]*>", replace_meta_tag, text, flags=re.IGNORECASE)

_PROXY_EXT_CONTENT_TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".xhtml": "application/xhtml+xml",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".less": "text/css",
    ".wasm": "application/wasm",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".eot": "application/vnd.ms-fontobject",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".m3u8": "application/vnd.apple.mpegurl",
    ".ts": "video/mp2t",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".txt": "text/plain",
    ".xml": "text/xml",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
}
_PROXY_LOOSE_CONTENT_TYPES = {
    "", "application/octet-stream", "application/binary",
    "binary/octet-stream", "text/plain",
}
_PROXY_SCRIPT_CONTENT_TYPES = {
    "application/javascript", "application/x-javascript", "text/javascript",
    "application/ecmascript", "text/ecmascript",
}


def _looks_like_html(content):
    sample = content[:512].lstrip()
    if sample.startswith(b"\xef\xbb\xbf"):
        sample = sample[3:].lstrip()
    lowered = sample[:256].lower()
    return (
        lowered.startswith((b"<!doctype", b"<html", b"<head", b"<body", b"<?xml"))
        or b"<html" in lowered
    )


def _looks_like_javascript(content):
    sample = content.lstrip()[:512]
    if not sample:
        return False
    head = sample.decode("ascii", errors="ignore").lstrip()
    while head.startswith(("/*", "//")):
        if head.startswith("/*"):
            end = head.find("*/", 2)
            if end == -1:
                break
            head = head[end + 2:].lstrip()
        else:
            nl = head.find("\n")
            if nl == -1:
                head = ""
                break
            head = head[nl + 1:].lstrip()
    head_lower = head.lower()
    return head_lower.startswith((
        "var ", "function", "const ", "let ", "import", "export",
        "window.", "document.", "self.", "globalthis.", "!function", "(function",
        '"use strict"', "'use strict'", "use strict", "define(", "require(",
    ))


def _normalize_proxy_content_type(content_type, path, content):
    extension = os.path.splitext(urllib.parse.urlsplit(path).path)[1].lower()
    declared = ""
    if content_type:
        declared = content_type.split(";", 1)[0].strip().lower()
    corrected = None
    if declared in _PROXY_LOOSE_CONTENT_TYPES:
        if extension in _PROXY_EXT_CONTENT_TYPES:
            corrected = _PROXY_EXT_CONTENT_TYPES[extension]
        elif _looks_like_html(content):
            corrected = "text/html"
        elif _looks_like_javascript(content):
            corrected = "application/javascript"
    elif extension in (".js", ".mjs") and declared not in _PROXY_SCRIPT_CONTENT_TYPES:
        corrected = "application/javascript"
    elif extension in (".css", ".less") and declared != "text/css":
        corrected = "text/css"
    elif extension in (".html", ".htm") and declared not in ("text/html", "application/xhtml+xml"):
        corrected = "text/html"
    if corrected is not None:
        return corrected, True
    return (content_type or declared or None), False


def _proxy_device_scheme(ip):
    return "https" if _PROXY_DEVICE_HTTPS_ONLY.get(ip) else "http"

_PROXY_BOOTSTRAP_JS = r"""(function(){
if(window.__PCSCREEN_PROXY_INIT__)return;
window.__PCSCREEN_PROXY_INIT__=1;
var P="__P__", HOST="__HOST__";
function okHost(h){return h===HOST||h===HOST+":80"||h===HOST+":443";}
function isProxied(p){return p&&(p.indexOf(P)===0||/^\/proxy\/\d+\.\d+\.\d+\.\d+(?:\/|$)/.test(p));}
function fixProxyEsc(p){if(p&&p.indexOf("/proxy/")===0&&!isProxied(p)){return P.slice(0,-1)+p.slice(6);}if(p==="/proxy"){return P;}return p;}
function map(p,s,h){if(p&&(p.indexOf(P)===0||p===P.slice(0,-1))){return (p===P.slice(0,-1)?P:p)+(s||"")+(h||"");}return P.slice(0,-1)+p+(s||"")+(h||"");}
function rw(u){
  try{
    if(u==null)return u;
    u=String(u).trim();
    if(!u)return u;
    var c=u.charAt(0);
    if(c==="#")return u;
    if(/^(data|blob|javascript|mailto|tel|about|intent|sms|geo):/i.test(u))return u;
    if(isProxied(u))return u;
    if(u.indexOf("/proxy/")===0||u==="/proxy")return fixProxyEsc(u);
    if(c==="/"){
      if(u.charAt(1)==="/"){
        var pr=new URL("http:"+u);
        if(okHost(pr.hostname)&&(!pr.port||pr.port==="80"||pr.port==="443"))return map(pr.pathname,pr.search,pr.hash);
        return u;
      }
      return P.slice(0,-1)+u;
    }
    if(/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(u)){
      var a=new URL(u,document.baseURI);
      var sch=a.protocol.replace(":","");
      if(sch==="http"||sch==="https"||sch==="ws"||sch==="wss"){
        if(okHost(a.hostname)&&(!a.port||a.port==="80"||a.port==="443"))return map(a.pathname,a.search,a.hash);
        if(a.hostname===location.hostname&&(a.port||"")===(location.port||"")){
          if(isProxied(a.pathname))return a.pathname+a.search+a.hash;
          if(a.pathname.indexOf("/proxy/")===0||a.pathname==="/proxy")return fixProxyEsc(a.pathname)+a.search+a.hash;
          if(location.pathname.indexOf(P)===0)return map(a.pathname,a.search,a.hash);
        }
      }
      return u;
    }
    var r=new URL(u,document.baseURI);
    if(isProxied(r.pathname))return r.pathname+r.search+r.hash;
    if(r.pathname.indexOf("/proxy/")===0||r.pathname==="/proxy")return fixProxyEsc(r.pathname)+r.search+r.hash;
    return map(r.pathname,r.search,r.hash);
  }catch(e){return u;}
}
function rwSS(v){try{return String(v).split(",").map(function(x){x=x.trim();if(!x)return x;var i=x.search(/\s/);var u=(i<0)?x:x.slice(0,i);var d=(i<0)?"":x.slice(i);return rw(u)+d;}).join(", ");}catch(e){return v;}}
try{
  var CP="pcsp_"+HOST.replace(/\./g,"_")+"_";
  var dcDesc=Object.getOwnPropertyDescriptor(Document.prototype,"cookie")||(window.HTMLDocument&&Object.getOwnPropertyDescriptor(HTMLDocument.prototype,"cookie"));
  if(dcDesc&&dcDesc.get&&dcDesc.set){
    Object.defineProperty(document,"cookie",{
      configurable:true,
      get:function(){
        var raw=dcDesc.get.call(document);
        if(!raw)return "";
        return raw.split(";").map(function(c){return c.trim();}).filter(function(c){return c.indexOf(CP)===0;}).map(function(c){return c.slice(CP.length);}).join("; ");
      },
      set:function(v){
        v=String(v);
        var parts=v.split(";");
        var nv=parts[0].trim();
        var eq=nv.indexOf("=");
        if(eq>0){
          var name=nv.slice(0,eq).trim();
          if(name.indexOf(CP)!==0)nv=CP+name+"="+nv.slice(eq+1);
        }
        var attrs=[];
        for(var i=1;i<parts.length;i++){
          var a=parts[i].trim();
          if(!a)continue;
          var al=a.toLowerCase();
          if(al.indexOf("path=")===0||al.indexOf("domain=")===0)continue;
          attrs.push(a);
        }
        attrs.push("path="+P);
        dcDesc.set.call(document,nv+"; "+attrs.join("; "));
      }
    });
  }
}catch(e){}
var OF=window.fetch;
if(OF){window.fetch=function(i,n){try{if(typeof i==="string"||(window.URL&&i instanceof URL)){i=rw(i);}else if(i&&window.Request&&i instanceof Request){var r=rw(i.url);if(r&&r!==i.url){i=new Request(r,i);}}}catch(e){}return OF.call(window,i,n);};}
if(window.XMLHttpRequest&&XMLHttpRequest.prototype&&XMLHttpRequest.prototype.open){var OX=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(){var a=Array.prototype.slice.call(arguments);try{if(a.length>1){a[1]=rw(a[1]);}}catch(e){}return OX.apply(this,a);};}
if(window.EventSource){var OE=window.EventSource;var NE=function(u,c){try{u=rw(u);}catch(e){}return new OE(u,c);};NE.prototype=OE.prototype;NE.CONNECTING=0;NE.OPEN=1;NE.CLOSED=2;window.EventSource=NE;}
if(window.Worker){var OWk=window.Worker;var NWk=function(u,o){try{u=rw(u);}catch(e){}return o===undefined?new OWk(u):new OWk(u,o);};NWk.prototype=OWk.prototype;window.Worker=NWk;}
if(window.WebSocket){var OW=window.WebSocket;var NW=function(u,p){try{var r=rw(u);if(r&&r.charAt(0)==="/"){r=(location.protocol==="https:"?"wss://":"ws://")+location.host+r;}u=r;}catch(e){}return p===undefined?new OW(u):new OW(u,p);};NW.prototype=OW.prototype;NW.CONNECTING=0;NW.OPEN=1;NW.CLOSING=2;NW.CLOSED=3;window.WebSocket=NW;}
var OO=window.open;
window.open=function(u,n,f){try{u=rw(u);}catch(e){}return OO.call(window,u,n,f);};
if(navigator.sendBeacon){var OB=navigator.sendBeacon.bind(navigator);navigator.sendBeacon=function(u,d){try{u=rw(u);}catch(e){}return OB(u,d);};}
["pushState","replaceState"].forEach(function(m){var o=history[m];if(!o)return;history[m]=function(s,t,u){try{if(typeof u==="string"){u=rw(u);}}catch(e){}return o.call(history,s,t,u);};});
try{
  var _sjVal;
  function normBase(v){
    try{
      if(typeof v!=="string")return v;
      var u=new URL(v,document.baseURI);
      if(u.hostname===location.hostname&&!isProxied(u.pathname)){
        var nb=location.origin+rw(u.pathname);
        if(nb.slice(-1)!=="/")nb+="/";
        return nb;
      }
    }catch(e){}
    return v;
  }
  function hookData(d){
    if(!d||typeof d!=="object"||d.__pcspData)return d;
    d.__pcspData=1;
    try{
      var _b=normBase(d.base);
      Object.defineProperty(d,"base",{
        configurable:true,
        enumerable:true,
        get:function(){return _b;},
        set:function(v){_b=normBase(v);}
      });
    }catch(e){}
    return d;
  }
  function wrapSea(sj){
    if(!sj||typeof sj!=="object"||sj.__pcspSea)return sj;
    sj.__pcspSea=1;
    try{
      var _d=hookData(sj.data);
      Object.defineProperty(sj,"data",{
        configurable:true,
        enumerable:true,
        get:function(){return _d;},
        set:function(v){_d=hookData(v);}
      });
    }catch(e){}
    ["config","use","resolve"].forEach(function(k){
      try{
        var _fn;
        function wrapFn(fn){
          if(typeof fn!=="function")return fn;
          if(k==="resolve"){
            return function(){
              if(sj.data&&sj.data.base)sj.data.base=normBase(sj.data.base);
              var res=fn.apply(this,arguments);
              try{
                if(typeof res==="string"){
                  var ru=new URL(res,document.baseURI);
                  if(ru.hostname===location.hostname&&!isProxied(ru.pathname)){
                    return location.origin+rw(res);
                  }
                }
              }catch(e){}
              return res;
            };
          }
          return function(){
            if(sj.data&&sj.data.base)sj.data.base=normBase(sj.data.base);
            var res=fn.apply(this,arguments);
            if(sj.data&&sj.data.base)sj.data.base=normBase(sj.data.base);
            return res;
          };
        }
        _fn=wrapFn(sj[k]);
        Object.defineProperty(sj,k,{
          configurable:true,
          enumerable:true,
          get:function(){return _fn;},
          set:function(fn){_fn=wrapFn(fn);}
        });
      }catch(e){}
    });
    return sj;
  }
  Object.defineProperty(window,"seajs",{
    configurable:true,
    enumerable:true,
    get:function(){return _sjVal;},
    set:function(v){_sjVal=wrapSea(v);}
  });
}catch(e){}
var ATTRS=["src","href","action","formaction","poster","background","data","manifest","cite","srcset","imagesrcset"];
var ATTR_MAP={};for(var ai=0;ai<ATTRS.length;ai++){ATTR_MAP[ATTRS[ai]]=1;}
if(window.Element&&Element.prototype&&Element.prototype.setAttribute){
  var OSA=Element.prototype.setAttribute;
  Element.prototype.setAttribute=function(k,v){
    try{var kl=String(k).toLowerCase();if((ATTR_MAP[kl]||kl==="xlink:href")&&v!=null){v=(kl==="srcset"||kl==="imagesrcset")?rwSS(v):rw(v);}}catch(e){}
    return OSA.call(this,k,v);
  };
}
if(window.Element&&Element.prototype&&Element.prototype.setAttributeNS){
  var OSAN=Element.prototype.setAttributeNS;
  Element.prototype.setAttributeNS=function(ns,k,v){
    try{var kl=String(k).toLowerCase();if((kl==="href"||kl==="xlink:href")&&v!=null){v=rw(v);}}catch(e){}
    return OSAN.call(this,ns,k,v);
  };
}
function hookProp(ctor,prop,isSS){
  try{
    if(!ctor||!ctor.prototype)return;
    var d=Object.getOwnPropertyDescriptor(ctor.prototype,prop);
    if(!d||!d.set||!d.get)return;
    Object.defineProperty(ctor.prototype,prop,{configurable:true,enumerable:d.enumerable,get:d.get,set:function(v){return d.set.call(this,v==null?v:(isSS?rwSS(v):rw(v)));}});
  }catch(e){}
}
hookProp(window.HTMLScriptElement,"src");
hookProp(window.HTMLImageElement,"src");
hookProp(window.HTMLImageElement,"srcset",true);
hookProp(window.HTMLLinkElement,"href");
hookProp(window.HTMLIFrameElement,"src");
hookProp(window.HTMLFormElement,"action");
hookProp(window.HTMLAnchorElement,"href");
hookProp(window.HTMLMediaElement,"src");
hookProp(window.HTMLSourceElement,"src");
hookProp(window.HTMLSourceElement,"srcset",true);
var SEL="["+ATTRS.join("],[")+"]";
function fixEl(el){for(var i=0;i<ATTRS.length;i++){var a=ATTRS[i];try{if(!el.hasAttribute(a))continue;var v=el.getAttribute(a);if(!v)continue;var n=(a==="srcset"||a==="imagesrcset")?rwSS(v):rw(v);if(n&&n!==v){el.setAttribute(a,n);}}catch(e){}}}
function scan(root){try{if(!root||root.nodeType!==1)return;if(root.matches&&root.matches(SEL)){fixEl(root);}var list=root.querySelectorAll(SEL);for(var i=0;i<list.length;i++){fixEl(list[i]);}}catch(e){}}
try{
  var mo=new MutationObserver(function(ms){
    for(var i=0;i<ms.length;i++){var m=ms[i];
      if(m.type==="attributes"){fixEl(m.target);}
      else if(m.type==="childList"){for(var j=0;j<m.addedNodes.length;j++){var nd=m.addedNodes[j];if(nd&&nd.nodeType===1){scan(nd);}}}
    }
  });
  var startObs=function(){try{mo.observe(document.documentElement||document,{childList:true,subtree:true,attributes:true,attributeFilter:ATTRS});}catch(e){}};
  if(document.documentElement){startObs();}else{document.addEventListener("DOMContentLoaded",startObs);}
}catch(e){}
function boot(){try{scan(document.documentElement);}catch(e){}}
if(document.readyState==="loading"){document.addEventListener("DOMContentLoaded",boot);}else{boot();}
})();"""

_PROXY_UNQUOTED_URL_ATTRIBUTE_RE = re.compile(
    r"(?P<prefix>\b(?:href|src|action|formaction|poster|data|manifest|cite|background)\s*=\s*)"
    r"(?P<value>(?!['\"])[^\s\"'=<>`]+)",
    re.IGNORECASE,
)
_PROXY_INTEGRITY_ATTR_RE = re.compile(
    r"\s+\bintegrity\s*=\s*(?:([\"']).*?\1|[^\s\"'=<>`]+)",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_CSP_META_RE = re.compile(
    r"<meta\b[^>]*\bhttp-equiv\s*=\s*[\"']?\s*content-security-policy\b[^>]*>",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_EVENT_HANDLER_RE = re.compile(
    r"(?P<prefix>\bon[a-z]+\s*=\s*)(?P<quote>[\"'])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_PROXY_HTML_BLOCK_RE = re.compile(
    r"(<script\b[^>]*>)(.*?)(</script\s*>)|(<style\b[^>]*>)(.*?)(</style\s*>)",
    re.IGNORECASE | re.DOTALL,
)

def _render_proxy_bootstrap_js(ip):
    proxy_prefix = f"/proxy/{ip}/"
    return (
        _PROXY_BOOTSTRAP_JS
        .replace("__P__", json.dumps(proxy_prefix)[1:-1])
        .replace("__HOST__", json.dumps(ip)[1:-1])
    )

_PROXY_HTML_DOCUMENT_RE = re.compile(
    r"<!doctype\b|<html\b|<head\b|<body\b",
    re.IGNORECASE,
)

def _is_proxy_html_document(text):
    return bool(_PROXY_HTML_DOCUMENT_RE.search(text[:8192]))

def _inject_proxy_bootstrap(text, ip, current_path, is_xml=False):
    if not _is_proxy_html_document(text):
        return text
    base_href = f"/proxy/{ip}/{current_path}" if current_path else f"/proxy/{ip}/"
    if is_xml:
        script_open, script_close = "<script>//<![CDATA[", "//]]></script>"
    else:
        script_open, script_close = "<script>", "</script>"
    bootstrap = (
        f'<base href="{html.escape(base_href, quote=True)}" />'
        + script_open
        + _render_proxy_bootstrap_js(ip)
        + script_close
    )
    head_match = re.search(r"<head\b[^>]*>", text, re.IGNORECASE)
    if head_match:
        pos = head_match.end()
        charset_match = re.search(
            r"<meta\b[^>]*(?:\bcharset\s*=|\bhttp-equiv\s*=\s*[\"']?\s*content-type\b)[^>]*>",
            text[pos:pos + 1024],
            re.IGNORECASE,
        )
        if charset_match:
            pos += charset_match.end()
    else:
        html_match = re.search(r"<html\b[^>]*>", text, re.IGNORECASE)
        if html_match:
            pos = html_match.end()
        else:
            prolog_match = re.match(r"\s*(?:<\?xml\b[^>]*\?>\s*)?(?:<!doctype\b[^>]*>\s*)?", text, re.IGNORECASE)
            pos = prolog_match.end() if prolog_match else 0
    return text[:pos] + bootstrap + text[pos:]

def _rewrite_proxy_css(text, ip, current_path):
    def replace_url(match):
        value = match.group("value").strip()
        rewritten = _rewrite_proxy_url(value, ip, current_path)
        if rewritten is None:
            return match.group(0)
        if "@{" in value:
            rewritten = rewritten.replace("%7B", "{").replace("%7D", "}")
        quote = match.group("quote")
        return f"url({quote}{rewritten}{quote})"

    text = _PROXY_CSS_URL_RE.sub(replace_url, text)

    def replace_import(match):
        rewritten = _rewrite_proxy_url(match.group(3), ip, current_path)
        if rewritten is None:
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}{rewritten}{match.group(4)}"

    return _PROXY_CSS_IMPORT_RE.sub(replace_import, text)

_JS_REGEX_PREV_KEYWORDS = {
    "return", "throw", "case", "delete", "void", "typeof",
    "instanceof", "in", "of", "new", "else", "do", "yield", "await",
}
_JS_URL_DISALLOWED_RE = re.compile(r"[\\\s\[\]{}<>^]")
_JS_HTML_ATTR_RE = re.compile(
    r"""(?P<prefix>\b(?:xlink:href|href|src|action|poster)\s*=\s*)(?P<quote>["'])(?P<val>/[^"'\s>\\{}\[\]^]+)(?P=quote)""",
    re.IGNORECASE,
)
_JS_POSIX_PATH_PREFIXES = (
    "/dev", "/tmp", "/home", "/proc", "/sys", "/etc",
    "/usr", "/var", "/bin", "/sbin", "/mnt", "/opt", "/root",
)


def _is_js_posix_virtual_path(value):
    if value in ("/.", "/..", "/./", "/../") or value.startswith(("/./", "/../")):
        return True
    return any(value == prefix or value.startswith(prefix + "/") for prefix in _JS_POSIX_PATH_PREFIXES)


_JS_WS_TUNNEL_STREAM_PREFIXES = (
    "/live/realmonitor",
    "/vod/playback",
    "/cam/realmonitor",
)


def _is_js_non_proxy_path(value):
    if _is_js_posix_virtual_path(value):
        return True
    if not value.startswith("/") or value.startswith("//"):
        return False
    if value == "/index" or value.startswith(("/index/", "/index?")):
        return True
    if value.startswith(_JS_WS_TUNNEL_STREAM_PREFIXES):
        return True
    if ":" in value.split("?", 1)[0]:
        return True
    if len(value) <= 4 and value != "/web" and "?" not in value and "." not in value:
        return True
    return False


def _scan_js_template_literal(text, start):
    n = len(text)
    j = start + 1
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
        elif ch == "`":
            return j + 1
        elif ch == "$" and j + 1 < n and text[j + 1] == "{":
            j += 2
            depth = 1
            while j < n and depth > 0:
                tc = text[j]
                if tc == "{":
                    depth += 1
                    j += 1
                elif tc == "}":
                    depth -= 1
                    j += 1
                elif tc in ("'", '"'):
                    q = tc
                    j += 1
                    while j < n:
                        if text[j] == "\\":
                            j += 2
                        elif text[j] == q or text[j] in "\r\n":
                            j += 1
                            break
                        else:
                            j += 1
                elif tc == "`":
                    j = _scan_js_template_literal(text, j)
                elif tc == "/" and j + 1 < n and text[j + 1] == "/":
                    nl = text.find("\n", j + 2)
                    j = n if nl == -1 else nl + 1
                elif tc == "/" and j + 1 < n and text[j + 1] == "*":
                    end = text.find("*/", j + 2)
                    j = n if end == -1 else end + 2
                else:
                    j += 1
        else:
            j += 1
    return n


def _rewrite_proxy_script(text, ip, current_path):
    is_emscripten_runtime = (
        '"/dev/null"' in text
        or "'/dev/null'" in text
        or '"/dev/tty"' in text
        or "'/dev/tty'" in text
    )
    out = []
    n = len(text)
    i = 0
    can_be_regex = True
    prev_was_dot = False

    while i < n:
        ch = text[i]

        if ch in " \t\r\n\f\v":
            j = i + 1
            while j < n and text[j] in " \t\r\n\f\v":
                j += 1
            out.append(text[i:j])
            i = j
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            j = n if nl == -1 else nl + 1
            out.append(text[i:j])
            i = j
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            j = n if end == -1 else end + 2
            out.append(text[i:j])
            i = j
            continue

        if ch in ("'", '"'):
            j = i + 1
            closed = False
            while j < n:
                sc = text[j]
                if sc == "\\":
                    j += 2
                elif sc in "\r\n":
                    break
                elif sc == ch:
                    j += 1
                    closed = True
                    break
                else:
                    j += 1
            token = text[i:j]
            if closed:
                inner = text[i + 1 : j - 1]
                if (
                    inner
                    and inner != "/"
                    and not (inner.startswith("/") and len(inner) <= 2 and "?" not in inner and "." not in inner)
                    and not _is_js_non_proxy_path(inner)
                    and not _JS_URL_DISALLOWED_RE.search(inner)
                    and (
                        inner.startswith(("http://", "https://", "//"))
                        or (not is_emscripten_runtime and inner.startswith("/") and not inner.startswith("//"))
                    )
                ):
                    rewritten = _rewrite_proxy_url(inner, ip, current_path)
                    if rewritten is not None and rewritten != inner:
                        token = ch + rewritten + ch
                elif not is_emscripten_runtime and "<" in inner and ">" in inner and "/" in inner:
                    def _rw_js_html_attr(m):
                        val = m.group("val")
                        if _is_js_non_proxy_path(val) or val.startswith("//"):
                            return m.group(0)
                        rw_val = _rewrite_proxy_url(val, ip, current_path)
                        if rw_val is None or rw_val == val:
                            return m.group(0)
                        return m.group("prefix") + m.group("quote") + rw_val + m.group("quote")
                    new_inner = _JS_HTML_ATTR_RE.sub(_rw_js_html_attr, inner)
                    if new_inner != inner:
                        token = ch + new_inner + ch
            out.append(token)
            i = j
            can_be_regex = False
            prev_was_dot = False
            continue

        if ch == "`":
            j = _scan_js_template_literal(text, i)
            out.append(text[i:j])
            i = j
            can_be_regex = False
            prev_was_dot = False
            continue

        if ch == "/":
            if can_be_regex:
                j = i + 1
                in_class = False
                while j < n:
                    rc = text[j]
                    if rc == "\\":
                        j += 2
                        continue
                    if rc in "\r\n":
                        break
                    if rc == "[":
                        in_class = True
                    elif rc == "]" and in_class:
                        in_class = False
                    elif rc == "/" and not in_class:
                        j += 1
                        while j < n and text[j].isalpha():
                            j += 1
                        break
                    j += 1
                out.append(text[i:j])
                i = j
                can_be_regex = False
                prev_was_dot = False
                continue
            if i + 1 < n and text[i + 1] == "=":
                out.append("/=")
                i += 2
            else:
                out.append("/")
                i += 1
            can_be_regex = True
            prev_was_dot = False
            continue

        if ch.isalpha() or ch in "$_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "$_"):
                j += 1
            word = text[i:j]
            out.append(word)
            i = j
            can_be_regex = (not prev_was_dot) and (word in _JS_REGEX_PREV_KEYWORDS)
            prev_was_dot = False
            continue

        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1
            while j < n:
                nc = text[j]
                if nc.isalnum() or nc in "._":
                    if nc in "eE" and j + 1 < n and text[j + 1] in "+-":
                        j += 2
                    else:
                        j += 1
                else:
                    break
            out.append(text[i:j])
            i = j
            can_be_regex = False
            prev_was_dot = False
            continue

        if ch in ")]":
            out.append(ch)
            i += 1
            can_be_regex = False
            prev_was_dot = False
            continue

        if ch in "+-" and i + 1 < n and text[i + 1] == ch:
            out.append(text[i : i + 2])
            i += 2
            can_be_regex = False
            prev_was_dot = False
            continue

        out.append(ch)
        i += 1
        can_be_regex = True
        prev_was_dot = ch == "."

    return "".join(out)

def _rewrite_proxy_content(content, content_type, ip, current_path, inject_bootstrap=True):
    if not content_type:
        return content, content_type
    content_kind = content_type.split(";", 1)[0].strip().lower()
    if content_kind not in (
        "text/html",
        "application/xhtml+xml",
        "text/css",
        "application/javascript",
        "application/x-javascript",
        "application/ecmascript",
        "text/javascript",
        "text/ecmascript",
    ):
        return content, content_type

    charset_match = re.search(r"charset\s*=\s*[\"']?([^;\"'\s]+)", content_type, re.IGNORECASE)
    encoding = charset_match.group(1) if charset_match else "utf-8"
    try:
        text = content.decode(encoding, errors="replace")
    except LookupError:
        encoding = "utf-8"
        text = content.decode(encoding, errors="replace")

    if content_kind in ("text/html", "application/xhtml+xml"):
        is_xml = content_kind == "application/xhtml+xml" or text.lstrip().startswith("<?xml")

        def replace_url_attribute(match):
            rewritten = _rewrite_proxy_url(match.group("value"), ip, current_path)
            if rewritten is None:
                return match.group(0)
            return (
                match.group("prefix")
                + match.group("quote")
                + html.escape(rewritten, quote=True)
                + match.group("quote")
            )

        def replace_unquoted_url_attribute(match):
            rewritten = _rewrite_proxy_url(match.group("value"), ip, current_path)
            if rewritten is None:
                return match.group(0)
            return (
                match.group("prefix")
                + '"'
                + html.escape(rewritten, quote=True)
                + '"'
            )

        def replace_style_attribute(match):
            style = _rewrite_proxy_css(match.group("value"), ip, current_path)
            return (
                match.group("prefix")
                + match.group("quote")
                + html.escape(style, quote=True)
                + match.group("quote")
            )

        def replace_event_handler(match):
            rewritten_js = _rewrite_proxy_script(html.unescape(match.group("value")), ip, current_path)
            return (
                match.group("prefix")
                + match.group("quote")
                + html.escape(rewritten_js, quote=True)
                + match.group("quote")
            )

        def rewrite_html_fragment(fragment):
            fragment = _PROXY_CSP_META_RE.sub("", fragment)
            fragment = re.sub(
                r"<(?:link|script)\b[^>]*>",
                lambda m: _PROXY_INTEGRITY_ATTR_RE.sub("", m.group(0)),
                fragment,
                flags=re.IGNORECASE | re.DOTALL,
            )
            fragment = _PROXY_SRCSET_ATTRIBUTE_RE.sub(
                lambda m: (
                    m.group("prefix")
                    + m.group("quote")
                    + html.escape(_rewrite_srcset_value(m.group("value"), ip, current_path), quote=True)
                    + m.group("quote")
                ),
                fragment,
            )
            fragment = _PROXY_URL_ATTRIBUTE_RE.sub(replace_url_attribute, fragment)
            fragment = _PROXY_UNQUOTED_URL_ATTRIBUTE_RE.sub(replace_unquoted_url_attribute, fragment)
            fragment = _PROXY_STYLE_ATTRIBUTE_RE.sub(replace_style_attribute, fragment)
            fragment = _PROXY_EVENT_HANDLER_RE.sub(replace_event_handler, fragment)
            return _rewrite_proxy_meta_refresh(fragment, ip, current_path)

        out_parts = []
        last_pos = 0
        for block in _PROXY_HTML_BLOCK_RE.finditer(text):
            if block.start() > last_pos:
                out_parts.append(rewrite_html_fragment(text[last_pos:block.start()]))
            if block.group(1) is not None:
                open_tag, body, close_tag = block.group(1), block.group(2), block.group(3)
                open_tag = _PROXY_INTEGRITY_ATTR_RE.sub("", open_tag)
                open_tag = _PROXY_URL_ATTRIBUTE_RE.sub(replace_url_attribute, open_tag)
                open_tag = _PROXY_UNQUOTED_URL_ATTRIBUTE_RE.sub(replace_unquoted_url_attribute, open_tag)
                body = _rewrite_proxy_script(body, ip, current_path)
                body = _rewrite_proxy_seajs_entry(body, ip)
                out_parts.append(open_tag + body + close_tag)
            else:
                open_tag, body, close_tag = block.group(4), block.group(5), block.group(6)
                open_tag = _PROXY_STYLE_ATTRIBUTE_RE.sub(replace_style_attribute, open_tag)
                rewritten_css = _rewrite_proxy_css(body, ip, current_path)
                if is_xml:
                    rewritten_css = rewritten_css.replace("&", "&amp;")
                out_parts.append(open_tag + rewritten_css + close_tag)
            last_pos = block.end()
        if last_pos < len(text):
            out_parts.append(rewrite_html_fragment(text[last_pos:]))
        text = "".join(out_parts)
        if inject_bootstrap:
            text = _inject_proxy_bootstrap(text, ip, current_path, is_xml)
    elif content_kind == "text/css":
        text = _rewrite_proxy_css(text, ip, current_path)
    else:
        text = _rewrite_proxy_script(text, ip, current_path)

    if charset_match and charset_match.group(1).lower() != encoding.lower():
        content_type = f"{content_kind}; charset={encoding}"
    return text.encode(encoding, errors="replace"), content_type

def _proxy_cache_control(path, status_code, set_cookies):
    extension = os.path.splitext(urllib.parse.urlsplit(path).path)[1].lower()
    if status_code == 200 and not set_cookies and extension in (
        ".css",
        ".less",
        ".js",
        ".wasm",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
    ):
        return "private, max-age=300"
    return "no-store"

def _upstream_referer(request, ip):
    referer = request.headers.get("referer")
    if not referer:
        return None
    try:
        parts = urllib.parse.urlsplit(referer)
    except ValueError:
        return None
    prefix = f"/proxy/{ip}/"
    if not parts.path.startswith(prefix):
        return None
    path = parts.path[len(prefix):]
    query = urllib.parse.urlencode([
        (key, value)
        for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if key != "pin"
    ])
    url = f"{_proxy_device_scheme(ip)}://{ip}/{path}"
    if query:
        url += f"?{query}"
    return url

def _request_is_https(request):
    if request.url.scheme == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    return forwarded_proto.split(",")[0].strip().lower() == "https"

def _add_proxy_session_cookie(response, ip, request):
    response.set_cookie(
        _PROXY_SESSION_COOKIE,
        _proxy_session_token(ip),
        max_age=_PROXY_SESSION_TTL,
        path=f"/proxy/{ip}/",
        secure=_request_is_https(request),
        httponly=True,
        samesite="lax",
    )

_PROXY_DEVICE_HTTPS_ONLY = {}
_PROXY_DEVICE_SEMAPHORES = {}
_PROXY_STATIC_CACHE = OrderedDict()
_PROXY_STATIC_CACHE_LOCK = threading.Lock()
_PROXY_STATIC_CACHE_TTL = 600
_PROXY_STATIC_CACHE_MAX_ENTRIES = 64
_PROXY_STATIC_CACHE_EXTENSIONS = {".js", ".mjs", ".css", ".less", ".wasm"}
_PROXY_INSECURE_SSL_CONTEXT = ssl.create_default_context()
_PROXY_INSECURE_SSL_CONTEXT.check_hostname = False
_PROXY_INSECURE_SSL_CONTEXT.verify_mode = ssl.CERT_NONE
_PROXY_FOLLOWABLE_REDIRECT_CODES = {301, 302, 303, 307, 308}
_PROXY_SKIP_RESPONSE_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
    "content-length", "content-encoding", "content-type",
    "set-cookie", "location", "cache-control", "x-content-type-options",
    "content-security-policy", "content-security-policy-report-only",
    "x-frame-options", "strict-transport-security",
    "cross-origin-embedder-policy", "cross-origin-opener-policy", "cross-origin-resource-policy",
}
_PROXY_SKIP_REQUEST_HEADERS = {
    "host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
    "accept-encoding", "cookie", "origin", "referer", "forwarded",
    "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port",
    "x-real-ip", "cf-connecting-ip", "cf-ipcountry", "cf-ray", "cf-visitor",
    "cf-ew-via", "cdn-loop", "true-client-ip",
}
_PROXY_BINARY_STREAM_EXTENSIONS = {
    ".bin", ".img", ".iso", ".exe", ".msi", ".apk", ".dmg",
    ".mp4", ".webm", ".mkv", ".avi", ".mov", ".m4s", ".ts",
    ".mp3", ".wav", ".ogg", ".flac", ".aac",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".pdf", ".zip", ".gz", ".tar", ".7z", ".rar",
}


def _build_proxy_opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler,
        urllib.request.HTTPSHandler(context=_PROXY_INSECURE_SSL_CONTEXT),
    )


def _open_proxy_upstream(url, method, body, headers, _redirect_hops=0, _allow_scheme_retry=True, _allow_transient_retry=True):
    request_headers = dict(headers)
    request_headers.setdefault("Accept-Encoding", "identity")
    upstream_request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        upstream = _build_proxy_opener().open(upstream_request, timeout=_PROXY_UPSTREAM_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as error:
        upstream = error
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        if _allow_transient_retry and method in ("GET", "HEAD"):
            time.sleep(0.06)
            return _open_proxy_upstream(
                url, method, body, headers, _redirect_hops, _allow_scheme_retry, False
            )
        hostname = urllib.parse.urlsplit(url).hostname or ""
        if url.startswith("https://"):
            _PROXY_DEVICE_HTTPS_ONLY.pop(hostname, None)
            if _allow_scheme_retry:
                return _open_proxy_upstream(
                    "http://" + url[8:], method, body, headers, _redirect_hops, False, False
                )
            raise
        if url.startswith("http://") and _redirect_hops == 0:
            return _open_proxy_upstream(
                "https://" + url[7:], method, body, headers, _redirect_hops + 1, False, False
            )
        raise

    if url.startswith("https://"):
        hostname = urllib.parse.urlsplit(url).hostname or ""
        if hostname:
            _PROXY_DEVICE_HTTPS_ONLY[hostname] = True

    location = upstream.headers.get("Location")
    if (
        _redirect_hops < 2
        and upstream.status in _PROXY_FOLLOWABLE_REDIRECT_CODES
        and location
        and location.startswith("https://")
    ):
        target = urllib.parse.urljoin(url, location)
        target_parts = urllib.parse.urlsplit(target)
        src_parts = urllib.parse.urlsplit(url)
        if target_parts.hostname == src_parts.hostname:
            if target_parts.hostname:
                _PROXY_DEVICE_HTTPS_ONLY[target_parts.hostname] = True
            if target_parts.path == src_parts.path and target_parts.query == src_parts.query:
                upstream.close()
                follow_method = "GET" if upstream.status == 303 else method
                follow_body = None if upstream.status == 303 else body
                return _open_proxy_upstream(
                    target, follow_method, follow_body, headers, _redirect_hops + 1, _allow_scheme_retry
                )

    return upstream


def _read_proxy_upstream_body(upstream):
    with upstream:
        content = upstream.read(_MAX_PROXY_RESPONSE_BYTES + 1)
        if len(content) > _MAX_PROXY_RESPONSE_BYTES:
            raise _ProxyResponseTooLarge
        content_encoding = (upstream.headers.get("Content-Encoding") or "").strip().lower()
        if content_encoding in ("gzip", "x-gzip") or content[:2] == b"\x1f\x8b":
            try:
                content = gzip.decompress(content)
            except (OSError, EOFError, zlib.error):
                pass
        elif content_encoding in ("deflate", "x-deflate"):
            try:
                try:
                    content = zlib.decompress(content)
                except zlib.error:
                    content = zlib.decompress(content, -zlib.MAX_WBITS)
            except zlib.error:
                pass
        if len(content) > _MAX_PROXY_RESPONSE_BYTES:
            raise _ProxyResponseTooLarge
        extra_headers = {}
        for header_name, value in upstream.headers.items():
            if header_name.lower() in _PROXY_SKIP_RESPONSE_HEADERS:
                continue
            if value:
                extra_headers[header_name] = value
        return (
            upstream.status,
            content,
            upstream.headers.get("Content-Type"),
            upstream.headers.get("Location"),
            upstream.headers.get_all("Set-Cookie", []),
            extra_headers,
        )


def _fetch_proxy_response(url, method, body, headers, _redirect_hops=0, _allow_scheme_retry=True):
    upstream = _open_proxy_upstream(url, method, body, headers, _redirect_hops, _allow_scheme_retry)
    return _read_proxy_upstream_body(upstream)


def _should_stream_proxy_response(status_code, content_type, content_length_header, path, location):
    if 300 <= status_code < 400 and location:
        return False
    declared = (content_type or "").split(";", 1)[0].strip().lower()
    if declared in ("text/event-stream", "multipart/x-mixed-replace"):
        return True
    if declared.startswith(("video/", "audio/", "font/")):
        return True
    if declared.startswith("image/") and declared != "image/svg+xml":
        return True
    if declared in ("application/pdf", "application/zip", "application/x-tar", "application/x-gzip"):
        return True
    extension = os.path.splitext(urllib.parse.urlsplit(path).path)[1].lower()
    if declared in _PROXY_LOOSE_CONTENT_TYPES and extension in _PROXY_BINARY_STREAM_EXTENSIONS:
        return True
    if content_length_header and extension not in (".html", ".htm", ".xhtml", ".js", ".mjs", ".css", ".svg"):
        try:
            if int(content_length_header) > _MAX_PROXY_RESPONSE_BYTES:
                return True
        except ValueError:
            pass
    return False


def _referer_proxy_device_ip(request):
    referer = request.headers.get("referer")
    if not referer:
        return None
    try:
        parts = urllib.parse.urlsplit(referer)
    except ValueError:
        return None
    match = re.match(r"^/proxy/([^/]+)/", parts.path)
    if not match:
        return None
    candidate_ip = _normalize_device_ip(match.group(1))
    if candidate_ip is None:
        return None
    if not any(device["ip"] == candidate_ip for device in load_devices()):
        return None
    return candidate_ip


@app.api_route("/proxy/{ip}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def proxy_device_root_redirect(ip: str, request: Request):
    normalized_ip = _normalize_device_ip(ip)
    if normalized_ip is None:
        referer_ip = _referer_proxy_device_ip(request)
        if referer_ip is not None:
            escaped_target = urllib.parse.quote(ip, safe="/%:@-._~!$&()*+,;=")
            target = f"/proxy/{referer_ip}/{escaped_target}"
            if request.url.query:
                target += f"?{request.url.query}"
            return Response(status_code=307, headers={"Location": target, "Cache-Control": "no-store"})
        return JSONResponse(status_code=400, content={"error": "A valid private IPv4 address is required"})
    if not any(device["ip"] == normalized_ip for device in load_devices()):
        return JSONResponse(status_code=403, content={"error": "Device is not enrolled"})
    target = f"/proxy/{normalized_ip}/"
    if request.url.query:
        target += f"?{request.url.query}"
    return Response(status_code=307, headers={"Location": target, "Cache-Control": "no-store"})


@app.api_route("/proxy/{ip}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def proxy_device(ip: str, path: str, request: Request):
    started_at = time.monotonic()
    request_path = request.url.path[:300]

    def log_result(outcome, status_code, upstream_status=None, content_type=None, byte_count=None, detail=None):
        event = {
            "event": "proxy_request",
            "device_ip": ip,
            "method": request.method,
            "path": request_path,
            "outcome": outcome,
            "status": status_code,
            "elapsed_ms": round((time.monotonic() - started_at) * 1000),
        }
        if upstream_status is not None:
            event["upstream_status"] = upstream_status
        if content_type:
            event["content_type"] = content_type[:100]
        if byte_count is not None:
            event["response_bytes"] = byte_count
        if detail:
            event["detail"] = detail
        _record_proxy_log(event)

    normalized_ip = _normalize_device_ip(ip)
    if normalized_ip is None:
        referer_ip = _referer_proxy_device_ip(request)
        if referer_ip is not None:
            escaped_target = urllib.parse.quote(f"{ip}/{path}" if path else ip, safe="/%:@-._~!$&()*+,;=")
            target_url = f"/proxy/{referer_ip}/{escaped_target}"
            if request.url.query:
                target_url += f"?{request.url.query}"
            log_result("referer_path_recovered", 307)
            return Response(status_code=307, headers={"Location": target_url, "Cache-Control": "no-store"})
        log_result("invalid_device_ip", 400)
        return JSONResponse(status_code=400, content={"error": "A valid private IPv4 address is required"})
    if not any(device["ip"] == normalized_ip for device in load_devices()):
        log_result("device_not_enrolled", 403)
        return JSONResponse(status_code=403, content={"error": "Device is not enrolled"})

    session_cookie = request.cookies.get(_PROXY_SESSION_COOKIE, "")
    pin_valid = request.query_params.get("pin") == SECRET_PIN
    session_valid = _valid_proxy_session(normalized_ip, session_cookie)
    if not pin_valid and not session_valid:
        log_result("authentication_denied", 403)
        return JSONResponse(status_code=403, content={"error": "Access denied"})
    if pin_valid:
        clean_query = urllib.parse.urlencode([
            (key, value)
            for key, value in request.query_params.multi_items()
            if key != "pin"
        ])
        clean_encoded_path = urllib.parse.quote(path, safe="/@:%-._~!$&()*+,;=")
        clean_path = f"/proxy/{normalized_ip}/{clean_encoded_path}"
        if clean_query:
            clean_path += f"?{clean_query}"
        response = Response(status_code=303, headers={"Location": clean_path, "Cache-Control": "no-store"})
        _add_proxy_session_cookie(response, normalized_ip, request)
        log_result("session_created", 303)
        return response

    body = None
    upstream_headers = {}
    for header_name, header_value in request.headers.items():
        if header_name.lower() in _PROXY_SKIP_REQUEST_HEADERS:
            continue
        upstream_headers[header_name] = header_value
    if request.headers.get("origin"):
        upstream_headers["Origin"] = f"{_proxy_device_scheme(normalized_ip)}://{normalized_ip}"

    content_length_raw = request.headers.get("content-length")
    body_expected = request.method not in ("GET", "HEAD", "OPTIONS")
    if body_expected or content_length_raw:
        if content_length_raw:
            try:
                content_length = int(content_length_raw)
            except ValueError:
                log_result("invalid_content_length", 400)
                return JSONResponse(status_code=400, content={"error": "Invalid content length"})
            if content_length > _MAX_PROXY_REQUEST_BYTES:
                log_result("request_too_large", 413)
                return JSONResponse(status_code=413, content={"error": "Request body is too large"})
        body_buffer = bytearray()
        async for chunk in request.stream():
            if chunk:
                body_buffer.extend(chunk)
                if len(body_buffer) > _MAX_PROXY_REQUEST_BYTES:
                    log_result("request_too_large", 413)
                    return JSONResponse(status_code=413, content={"error": "Request body is too large"})
        if body_expected or body_buffer:
            body = bytes(body_buffer)
            if request.headers.get("content-type"):
                upstream_headers["Content-Type"] = request.headers["content-type"]

    encoded_path = urllib.parse.quote(path, safe="/%:@-._~!$&()*+,;=")
    query = urllib.parse.urlencode([
        (key, value)
        for key, value in request.query_params.multi_items()
        if key != "pin"
    ])
    url = f"{_proxy_device_scheme(normalized_ip)}://{normalized_ip}/{encoded_path}"
    if query:
        url += f"?{query}"
    referer = _upstream_referer(request, normalized_ip)
    if referer:
        upstream_headers["Referer"] = referer
    try:
        cookie_header = _upstream_cookie_header(request, normalized_ip)
    except ValueError as error:
        log_result("invalid_browser_cookies", 400)
        return JSONResponse(status_code=400, content={"error": str(error)})
    if cookie_header:
        upstream_headers["Cookie"] = cookie_header

    cache_ext = os.path.splitext(urllib.parse.urlsplit(path).path)[1].lower()
    cache_bypass = "no-cache" in (request.headers.get("cache-control") or "").lower()
    cache_eligible = (
        request.method == "GET"
        and cache_ext in _PROXY_STATIC_CACHE_EXTENSIONS
        and not request.headers.get("range")
        and not cache_bypass
    )
    cache_key = (normalized_ip, path, query)
    if cache_eligible:
        now_ts = time.monotonic()
        with _PROXY_STATIC_CACHE_LOCK:
            cached = _PROXY_STATIC_CACHE.get(cache_key)
            if cached is not None:
                cached_ts, cached_content, cached_headers = cached
                if now_ts - cached_ts <= _PROXY_STATIC_CACHE_TTL:
                    _PROXY_STATIC_CACHE.move_to_end(cache_key)
                    resp = Response(content=cached_content, status_code=200, headers=dict(cached_headers))
                    if _proxy_session_needs_refresh(normalized_ip, session_cookie):
                        _add_proxy_session_cookie(resp, normalized_ip, request)
                    log_result("static_cache_hit", 200, 200, cached_headers.get("Content-Type"), len(cached_content))
                    return resp
                _PROXY_STATIC_CACHE.pop(cache_key, None)

    sem_key = (id(asyncio.get_running_loop()), normalized_ip)
    sem = _PROXY_DEVICE_SEMAPHORES.get(sem_key)
    if sem is None:
        sem = asyncio.Semaphore(6)
        _PROXY_DEVICE_SEMAPHORES[sem_key] = sem

    await sem.acquire()
    sem_released = False
    try:
        try:
            upstream = await asyncio.to_thread(
                _open_proxy_upstream,
                url,
                request.method,
                body,
                upstream_headers,
            )
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as error:
            log_result("upstream_connection_failed", 502, detail=type(error).__name__)
            return JSONResponse(status_code=502, content={"error": "Could not reach the enrolled device"})

        upstream_status = upstream.status
        raw_content_type = upstream.headers.get("Content-Type")
        location = upstream.headers.get("Location")
        set_cookies = upstream.headers.get_all("Set-Cookie", [])

        if _should_stream_proxy_response(
            upstream_status,
            raw_content_type,
            upstream.headers.get("Content-Length"),
            path,
            location,
        ):
            response_headers = {
                "Cache-Control": _proxy_cache_control(path, upstream_status, set_cookies),
            }
            if raw_content_type:
                response_headers["Content-Type"] = raw_content_type
            for header_name, value in upstream.headers.items():
                if header_name.lower() in _PROXY_SKIP_RESPONSE_HEADERS:
                    continue
                if value:
                    response_headers[header_name] = value
            try:
                rewritten_cookies = _rewrite_device_cookies(set_cookies, normalized_ip, _request_is_https(request))
            except CookieError:
                upstream.close()
                log_result("invalid_upstream_cookie", 502, upstream_status, raw_content_type)
                return JSONResponse(status_code=502, content={"error": "Device returned an invalid session cookie"})

            sem.release()
            sem_released = True

            def iter_upstream():
                try:
                    while True:
                        chunk = upstream.read(65536)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    upstream.close()

            response = StreamingResponse(
                iter_upstream(),
                status_code=upstream_status,
                headers=response_headers,
                media_type=raw_content_type,
            )
            for cookie in rewritten_cookies:
                response.headers.append("set-cookie", cookie)
            if _proxy_session_needs_refresh(normalized_ip, session_cookie):
                _add_proxy_session_cookie(response, normalized_ip, request)
            log_result("upstream_stream", upstream_status, upstream_status, raw_content_type)
            return response

        try:
            upstream_status, content, content_type, location, set_cookies, extra_headers = await asyncio.to_thread(
                _read_proxy_upstream_body,
                upstream,
            )
        except _ProxyResponseTooLarge:
            log_result("upstream_response_too_large", 502, detail="response_limit_exceeded")
            return JSONResponse(status_code=502, content={"error": "Device response is too large"})
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as error:
            log_result("upstream_connection_failed", 502, detail=type(error).__name__)
            return JSONResponse(status_code=502, content={"error": "Could not reach the enrolled device"})
    finally:
        if not sem_released:
            sem.release()

    if 300 <= upstream_status < 400 and location:
        proxy_location = _rewrite_proxy_url(location, normalized_ip, path)
        if proxy_location is None:
            log_result("external_redirect_blocked", 502, upstream_status, content_type, len(content))
            return JSONResponse(status_code=502, content={"error": "External device redirects are blocked"})
        response = Response(
            status_code=upstream_status,
            headers={
                "Location": proxy_location,
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    else:
        content_type, _ = _normalize_proxy_content_type(content_type, path, content)
        if content and request.method != "HEAD" and upstream_status not in (204, 304):
            sec_dest = (request.headers.get("sec-fetch-dest") or "").strip().lower()
            is_xhr = request.headers.get("x-requested-with", "").strip().lower() == "xmlhttprequest"
            inject_bootstrap = (not is_xhr) and (sec_dest in ("", "document", "iframe", "frame"))
            content, content_type = await asyncio.to_thread(
                _rewrite_proxy_content,
                content,
                content_type,
                normalized_ip,
                path,
                inject_bootstrap=inject_bootstrap,
            )
        response_headers = {
            "Cache-Control": _proxy_cache_control(path, upstream_status, set_cookies),
        }
        if content_type:
            response_headers["Content-Type"] = content_type
        if (content_type or "").split(";", 1)[0].strip().lower() == "text/html":
            response_headers["X-Content-Type-Options"] = "nosniff"
        response_headers.update(extra_headers)
        response = Response(content=content, status_code=upstream_status, headers=response_headers)
        if (
            cache_eligible
            and upstream_status == 200
            and not set_cookies
            and 4096 <= len(content) <= 8 * 1024 * 1024
        ):
            with _PROXY_STATIC_CACHE_LOCK:
                _PROXY_STATIC_CACHE[cache_key] = (time.monotonic(), content, dict(response_headers))
                _PROXY_STATIC_CACHE.move_to_end(cache_key)
                while len(_PROXY_STATIC_CACHE) > _PROXY_STATIC_CACHE_MAX_ENTRIES:
                    _PROXY_STATIC_CACHE.popitem(last=False)

    try:
        rewritten_cookies = _rewrite_device_cookies(set_cookies, normalized_ip, _request_is_https(request))
    except CookieError:
        log_result("invalid_upstream_cookie", 502, upstream_status, content_type, len(content))
        return JSONResponse(status_code=502, content={"error": "Device returned an invalid session cookie"})
    for cookie in rewritten_cookies:
        response.headers.append("set-cookie", cookie)
    if _proxy_session_needs_refresh(normalized_ip, session_cookie):
        _add_proxy_session_cookie(response, normalized_ip, request)
    log_result("upstream_response", response.status_code, upstream_status, content_type, len(content))
    return response

@app.websocket("/proxy/{ip}/{path:path}")
async def proxy_device_websocket(websocket: WebSocket, ip: str, path: str):
    normalized_ip = _normalize_device_ip(ip)
    if normalized_ip is None or not any(device["ip"] == normalized_ip for device in load_devices()):
        _record_proxy_log({
            "event": "proxy_request",
            "device_ip": ip,
            "method": "WEBSOCKET",
            "path": websocket.url.path[:300],
            "outcome": "websocket_device_not_allowed",
            "status": 403,
        })
        await websocket.close(code=1008, reason="Device access denied")
        return

    pin_valid = websocket.query_params.get("pin") == SECRET_PIN
    session_valid = _valid_proxy_session(
        normalized_ip,
        websocket.cookies.get(_PROXY_SESSION_COOKIE, ""),
    )
    if not pin_valid and not session_valid:
        _record_proxy_log({
            "event": "proxy_request",
            "device_ip": ip,
            "method": "WEBSOCKET",
            "path": websocket.url.path[:300],
            "outcome": "websocket_authentication_denied",
            "status": 403,
        })
        await websocket.close(code=1008, reason="Device access denied")
        return

    if websockets is None:
        _record_proxy_log({
            "event": "proxy_request",
            "device_ip": ip,
            "method": "WEBSOCKET",
            "path": websocket.url.path[:300],
            "outcome": "websocket_not_supported",
            "status": 501,
            "detail": "websockets package unavailable",
        })
        await websocket.accept()
        await websocket.close(code=1011, reason="PCScreen device WebSocket proxy is not available")
        return

    encoded_path = urllib.parse.quote(path, safe="/%:@-._~!$&()*+,;=")
    query = urllib.parse.urlencode([
        (key, value)
        for key, value in websocket.query_params.multi_items()
        if key != "pin"
    ])
    suffix = f"/{encoded_path}" + (f"?{query}" if query else "")
    ws_headers = {}
    cookie_header = _upstream_cookie_header(websocket, normalized_ip)
    if cookie_header:
        ws_headers["Cookie"] = cookie_header
    if websocket.headers.get("accept-language"):
        ws_headers["Accept-Language"] = websocket.headers["accept-language"]
    user_agent = websocket.headers.get("user-agent")
    raw_protocols = websocket.headers.get("sec-websocket-protocol", "")
    subprotocols = [p.strip() for p in raw_protocols.split(",") if p.strip()] or None

    primary_scheme = _proxy_device_scheme(normalized_ip)
    schemes = [primary_scheme, "http" if primary_scheme == "https" else "https"]
    upstream_ws = None
    last_error = None
    for scheme in schemes:
        ws_scheme = "wss" if scheme == "https" else "ws"
        target_url = f"{ws_scheme}://{normalized_ip}{suffix}"
        connect_kwargs = {
            "origin": f"{scheme}://{normalized_ip}",
            "additional_headers": ws_headers or None,
            "subprotocols": subprotocols,
            "proxy": None,
            "open_timeout": 15,
            "max_size": _MAX_PROXY_RESPONSE_BYTES,
        }
        if user_agent:
            connect_kwargs["user_agent_header"] = user_agent
        if ws_scheme == "wss":
            connect_kwargs["ssl"] = _PROXY_INSECURE_SSL_CONTEXT
        try:
            upstream_ws = await websockets.connect(target_url, **connect_kwargs)
            if scheme == "https":
                _PROXY_DEVICE_HTTPS_ONLY[normalized_ip] = True
            else:
                _PROXY_DEVICE_HTTPS_ONLY.pop(normalized_ip, None)
            break
        except Exception as exc:
            last_error = exc

    if upstream_ws is None:
        _record_proxy_log({
            "event": "proxy_request",
            "device_ip": ip,
            "method": "WEBSOCKET",
            "path": websocket.url.path[:300],
            "outcome": "websocket_upstream_failed",
            "status": 502,
            "detail": type(last_error).__name__ if last_error else "connect_failed",
        })
        await websocket.close(code=1011, reason="Could not reach enrolled device WebSocket")
        return

    await websocket.accept(subprotocol=getattr(upstream_ws, "subprotocol", None))
    _record_proxy_log({
        "event": "proxy_request",
        "device_ip": ip,
        "method": "WEBSOCKET",
        "path": websocket.url.path[:300],
        "outcome": "websocket_connected",
        "status": 101,
    })

    _WS_TUNNEL_METHODS = (
        b"GET ", b"POST ", b"HEAD ", b"PUT ", b"DELETE ", b"OPTIONS ",
        b"DESCRIBE ", b"SETUP ", b"PLAY ", b"PAUSE ", b"TEARDOWN ",
        b"ANNOUNCE ", b"GET_PARAMETER ", b"SET_PARAMETER ",
    )
    proxy_prefix_b = f"/proxy/{normalized_ip}/".encode("ascii")

    def normalize_ws_payload(payload):
        is_str = isinstance(payload, str)
        raw = payload.encode("utf-8") if is_str else payload
        if not raw.startswith(_WS_TUNNEL_METHODS) or proxy_prefix_b not in raw[:2048]:
            return payload
        nl_idx = raw.find(b"\r\n")
        if nl_idx == -1:
            nl_idx = raw.find(b"\n")
        if nl_idx == -1:
            nl_idx = len(raw)
        first_line = raw[:nl_idx].replace(proxy_prefix_b, b"/")
        normalized = first_line + raw[nl_idx:]
        return normalized.decode("utf-8", errors="surrogateescape") if is_str else normalized

    async def client_to_upstream():
        try:
            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("text") is not None:
                    await upstream_ws.send(normalize_ws_payload(msg["text"]))
                elif msg.get("bytes") is not None:
                    await upstream_ws.send(normalize_ws_payload(msg["bytes"]))
        except (WebSocketDisconnect, Exception):
            pass

    async def upstream_to_client():
        try:
            async for payload in upstream_ws:
                if isinstance(payload, str):
                    await websocket.send_text(payload)
                else:
                    await websocket.send_bytes(payload)
        except Exception:
            pass

    c2u = asyncio.create_task(client_to_upstream())
    u2c = asyncio.create_task(upstream_to_client())
    try:
        _, pending = await asyncio.wait({c2u, u2c}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        try:
            await upstream_ws.close()
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass

@app.get("/api/proxy/diagnostics")
def download_proxy_diagnostics(request: Request):
    if request.query_params.get("pin") != SECRET_PIN:
        return JSONResponse(status_code=403, content={"error": "Access denied"})
    if not os.path.isfile(PROXY_LOG_FILE):
        return Response(
            content="No proxy diagnostics have been recorded yet.",
            media_type="text/plain",
        )
    return FileResponse(
        PROXY_LOG_FILE,
        media_type="text/plain",
        filename="proxy_debug.log",
    )

@app.get("/camera/start")
def camera_start(): return {"result": camera.start(), "camera_on": camera.is_on}

@app.get("/camera/stop")
def camera_stop(): return {"result": camera.stop(), "camera_on": camera.is_on}

@app.get("/ptt/stop")
async def ptt_stop():
    await ptt.stop()
    return {"result": "stopped"}

@app.get("/webrtc/stop")
def webrtc_stop(): return {"result": "stopped"}

def _webcam_width(quality):
    if quality >= 55: return 640
    if quality >= 40: return 480
    return 320

@app.get("/camera/snapshot")
def camera_snapshot():
    if not camera.is_on: camera.start()
    ok, frame = camera.read()
    if not ok or frame is None: return Response(status_code=503)
    h, w = frame.shape[:2]
    tw = _webcam_width(85)
    if tw < w:
        th = max(1, int(round(tw * h / w)))
        frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok: return Response(status_code=500)
    return Response(content=buf.tobytes(), media_type="image/jpeg")

@app.websocket("/ws/video")
async def video_websocket(websocket: WebSocket):
    await websocket.accept()
    if not camera.is_on: await asyncio.to_thread(camera.start)
    quality, fps_delay = 60, 0.033
    async def listen_client():
        nonlocal quality, fps_delay
        while True:
            try:
                msg = await websocket.receive_json()
                if "q" in msg: quality = msg["q"]
                if "fps" in msg: fps_delay = msg["fps"]
            except Exception: break
    task = asyncio.create_task(listen_client())
    try:
        while camera.is_on:
            ok, frame = await asyncio.to_thread(camera.read)
            if not ok or frame is None:
                await asyncio.sleep(fps_delay)
                continue
            tw = _webcam_width(quality)
            h, w = frame.shape[:2]
            if tw < w:
                th = max(1, int(round(tw * h / w)))
                frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)
            success, buf = await asyncio.to_thread(cv2.imencode, ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
            if success: await websocket.send_bytes(buf.tobytes())
            await asyncio.sleep(fps_delay)
    except (WebSocketDisconnect, asyncio.CancelledError): pass
    finally: task.cancel()

PRESET_CONFIG = {
    "hd": (84, 0.025),
    "balanced": (74, 0.030),
    "fast": (58, 0.033),
}

@app.websocket("/ws/screen")
async def screen_websocket(websocket: WebSocket):
    await websocket.accept()
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_screen_executor, screen.reset_session)
    codec, preset, quality, fps_delay, force_full, reset_needed = "jpeg", "auto", 78, 0.025, True, False
    in_flight = {}
    ack_event = asyncio.Event()
    hello_event = asyncio.Event()
    last_rtt_adjust = 0.0

    async def listen_client():
        nonlocal codec, preset, quality, fps_delay, force_full, reset_needed, last_rtt_adjust
        while True:
            try: msg = await websocket.receive_json()
            except Exception: break
            if "ack" in msg:
                fid = msg["ack"]
                sent_at = in_flight.pop(fid, None)
                ack_event.set()
                if sent_at is not None and preset == "auto":
                    now = time.monotonic()
                    rtt_ms = (now - sent_at) * 1000.0
                    if now - last_rtt_adjust > 0.4:
                        if rtt_ms > 420: quality = max(28, quality - 8); fps_delay = 0.080; last_rtt_adjust = now
                        elif rtt_ms > 220: quality = max(38, quality - 4); fps_delay = 0.050; last_rtt_adjust = now
                        elif rtt_ms >= 110: quality = max(68, quality - 2); fps_delay = 0.032; last_rtt_adjust = now
                        elif quality < 82: quality = min(82, quality + 2); fps_delay = 0.025; last_rtt_adjust = now
                        else: fps_delay = 0.025
            if "codec" in msg:
                new_codec = "h264" if str(msg["codec"]).lower() == "h264" else "jpeg"
                if new_codec != codec: codec = new_codec; reset_needed = True; force_full = True
                hello_event.set()
            if "preset" in msg:
                p = str(msg["preset"]).lower()
                if p in PRESET_CONFIG: preset = p; quality, fps_delay = PRESET_CONFIG[p]
                else: preset = "auto"; quality, fps_delay = 78, 0.025
                force_full = True; hello_event.set()
            if "force_full" in msg: force_full = True

    task = asyncio.create_task(listen_client())
    last_heartbeat = time.monotonic()
    try:
        try: await asyncio.wait_for(hello_event.wait(), timeout=0.5)
        except asyncio.TimeoutError: pass
        while not _shutting_down:
            now = time.monotonic()
            stale = [k for k, t in in_flight.items() if now - t > 1.5]
            for k in stale: in_flight.pop(k, None)
            max_in_flight = 3 if codec == "h264" else 2
            if len(in_flight) >= max_in_flight:
                ack_event.clear()
                try: await asyncio.wait_for(ack_event.wait(), timeout=0.35)
                except asyncio.TimeoutError: in_flight.clear()
            if reset_needed: reset_needed = False; await loop.run_in_executor(_screen_executor, screen.reset_session)
            want_full = force_full; force_full = False
            capture_fn = screen.get_h264_packet if codec == "h264" else screen.get_packet
            res = await loop.run_in_executor(_screen_executor, capture_fn, quality, want_full)
            if res is not None:
                fid, packet = res
                in_flight[fid] = time.monotonic()
                await websocket.send_bytes(packet)
                last_heartbeat = time.monotonic()
            else:
                now = time.monotonic()
                if now - last_heartbeat > 1.0: await websocket.send_text("1"); last_heartbeat = now
            await asyncio.sleep(fps_delay)
    except (WebSocketDisconnect, asyncio.CancelledError): pass
    finally: task.cancel()

@app.websocket("/ws/control")
async def control_websocket(websocket: WebSocket):
    await websocket.accept()
    screen_w, screen_h = pyautogui.size()
    terminal_cwd = "C:\\"
    await websocket.send_text(json.dumps({
        "sw": screen_w,
        "sh": screen_h,
        "screen_powered_off": _screen_powered_off,
        "terminal_cwd": terminal_cwd,
    }))
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    held_keys = set()
    recent_ai_commands = deque(maxlen=5)

    async def push_cursor():
        last_handle, last_pos, sent_any = None, None, False
        last_powered_off = _screen_powered_off
        while not stop.is_set():
            try:
                if last_powered_off != _screen_powered_off:
                    last_powered_off = _screen_powered_off
                    await websocket.send_text(json.dumps({
                        "screen_powered_off": last_powered_off,
                    }))
                try: handle = await loop.run_in_executor(_cursor_executor, screen.get_cursor_handle)
                except Exception: handle = None
                if handle is not None and (handle != last_handle or not sent_any):
                    cur = await loop.run_in_executor(_cursor_executor, screen.get_cursor_png)
                    if cur:
                        b64, hx, hy, cw, ch = cur
                        await websocket.send_text(json.dumps({"cursor_img": b64, "hx": hx, "hy": hy, "cw": cw, "ch": ch}))
                        last_handle = handle; sent_any = True
                x, y = get_cursor_pos()
                if (x, y) != last_pos:
                    last_pos = (x, y)
                    await websocket.send_text(json.dumps({"cx": int(x), "cy": int(y)}))
            except Exception: return
            await asyncio.sleep(0.025)

    pusher = asyncio.create_task(push_cursor())
    try:
        while True:
            msg = await websocket.receive_json()
            action = msg.get("action")
            if action == "move_relative":
                mx, my = get_cursor_pos()
                raw_move_pixel(mx + float(msg.get("dx", 0)), my + float(msg.get("dy", 0)), screen_w, screen_h)
            elif action == "move_absolute":
                nx = max(0.0, min(1.0, float(msg.get("nx", 0)))); ny = max(0.0, min(1.0, float(msg.get("ny", 0))))
                raw_move_absolute_norm(nx, ny)
            elif action == "click_at":
                nx = max(0.0, min(1.0, float(msg.get("nx", 0)))); ny = max(0.0, min(1.0, float(msg.get("ny", 0))))
                raw_move_absolute_norm(nx, ny); raw_click()
            elif action == "dblclick_at":
                nx = max(0.0, min(1.0, float(msg.get("nx", 0)))); ny = max(0.0, min(1.0, float(msg.get("ny", 0))))
                raw_move_absolute_norm(nx, ny); raw_doubleclick()
            elif action == "right_click_at":
                nx = max(0.0, min(1.0, float(msg.get("nx", 0)))); ny = max(0.0, min(1.0, float(msg.get("ny", 0))))
                raw_move_absolute_norm(nx, ny); raw_rightclick()
            elif action == "click": raw_click()
            elif action == "doubleclick": raw_doubleclick()
            elif action == "right_click": raw_rightclick()
            elif action == "middle_click": raw_middleclick()
            elif action == "scroll_up": raw_scroll(300)
            elif action == "scroll_down": raw_scroll(-300)
            elif action == "scroll":
                amount = int(msg.get("amount", 0))
                if amount: raw_scroll(amount)
            elif action == "type":
                text = msg.get("text", "")
                if text:
                    _perform_type_text(text)
            elif action == "key":
                k = str(msg.get("key", "")).strip()
                if k:
                    _perform_press_key(k)
            elif action == "key_down":
                k = str(msg.get("key", "")).strip()
                if k: pyautogui.keyDown(k); held_keys.add(k)
            elif action == "key_up":
                k = str(msg.get("key", "")).strip()
                if k: pyautogui.keyUp(k); held_keys.discard(k)
            elif action == "hotkey":
                keys = msg.get("keys")
                if isinstance(keys, list) and keys:
                    _perform_hotkey(keys)
            elif action == "mouse_down": raw_mouse_down()
            elif action == "mouse_up": raw_mouse_up()
            elif action in ("screen_off", "screen_on"):
                try:
                    await _set_monitor_power(action == "screen_off")
                    await websocket.send_text(json.dumps({"screen_powered_off": _screen_powered_off}))
                except (OSError, subprocess.SubprocessError) as e:
                    print(f"Display power command failed for {action}: {e}")
                    await websocket.send_text(json.dumps({
                        "screen_powered_off": _screen_powered_off,
                    }))
            elif action == "disable_input":
                res = _perform_set_block_input(True)
                await websocket.send_text(json.dumps({"terminal_out": res["message"]}))
            elif action == "enable_input":
                res = _perform_set_block_input(False)
                await websocket.send_text(json.dumps({"terminal_out": res["message"]}))
            elif action == "popup":
                text = msg.get("text", "")
                if text:
                    import tempfile
                    import html
                    try:
                        safe_text = html.escape(text)
                        html_content = f"""<!DOCTYPE html><html><head><title>Message</title><style>
                        body {{ margin: 0; background: #000; display: flex; align-items: center; justify-content: center; height: 100vh; font-family: monospace; }}
                        #box {{ background: #04070a; border: 2px solid #34d399; border-radius: 10px; padding: 16px 24px; color: #e1ebe5; box-shadow: 0 0 30px rgba(52,211,153,0.4); text-align: center; max-width: 80vw; }}
                        #title {{ color: #34d399; font-size: 14px; font-weight: bold; letter-spacing: 2px; text-transform: uppercase; margin-bottom: 10px; border-bottom: 1px solid rgba(52,211,153,0.3); padding-bottom: 10px; }}
                        #msg {{ font-size: 18px; line-height: 1.4; word-wrap: break-word; }}
                        </style></head><body><div id="box"><div id="title">Message</div><div id="msg">{safe_text}</div></div>
                        <script>setTimeout(() => window.close(), 10000);</script></body></html>"""

                        with tempfile.NamedTemporaryFile(delete=False, suffix=".html", mode="w", encoding="utf-8") as tmp:
                            tmp.write(html_content)
                        popup_url = Path(tmp.name).resolve().as_uri()
                        popup_width, popup_height = 520, 180
                        screen_width, screen_height = pyautogui.size()
                        popup_x = max(0, (screen_width - popup_width) // 2)
                        popup_y = max(0, (screen_height - popup_height) // 2)
                        popup_command = (
                            f'start "" msedge --app="{popup_url}" '
                            f'--window-size={popup_width},{popup_height} '
                            f'--window-position={popup_x},{popup_y} --no-first-run'
                        )
                        subprocess.Popen(
                            popup_command,
                            shell=True,
                            cwd=APP_DIR,
                            creationflags=subprocess.CREATE_NO_WINDOW
                        )
                    except Exception as e:
                        print("Popup error:", e, flush=True)
                        await websocket.send_text(json.dumps({"popup_error": f"Could not open the PC popup: {e}"}))
            elif action == "open_file_on_pc":
                if msg.get("pin") == SECRET_PIN:
                    file_path = msg.get("path", "")
                    if file_path and os.path.isfile(file_path):
                        _perform_open_file(file_path)
            elif action == "terminal":
                if msg.get("pin") == SECRET_PIN:
                    cmd = msg.get("cmd", "echo Hello")
                    fullscreen_cmd = msg.get("fullscreen_cmd") is True
                    change_dir = re.match(r"^\s*(?:cd|chdir)\b", cmd, re.IGNORECASE) if fullscreen_cmd else None
                    command_to_run = f"{cmd} & cd" if change_dir and cmd.strip().lower() not in ("cd", "chdir") else cmd
                    try:
                        cwd = terminal_cwd if fullscreen_cmd else "C:\\"
                        out = subprocess.check_output(
                            command_to_run,
                            shell=True,
                            stderr=subprocess.STDOUT,
                            timeout=10,
                            cwd=cwd,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        ).decode('utf-8', errors='ignore')
                    except Exception as e:
                        out = str(e)
                    if change_dir and cmd.strip().lower() not in ("cd", "chdir") and out:
                        output_lines = out.rstrip().splitlines()
                        if output_lines and os.path.isdir(output_lines[-1].strip()):
                            terminal_cwd = os.path.abspath(output_lines.pop().strip())
                            out = "\n".join(output_lines)
                    response = {"terminal_out": out}
                    if fullscreen_cmd:
                        response["terminal_cwd"] = terminal_cwd
                    await websocket.send_text(json.dumps(response))
                else:
                    await websocket.send_text(json.dumps({"terminal_out": "Access Denied: Wrong PIN"}))
            elif action == "list_files":
                if msg.get("pin") == SECRET_PIN:
                    path = msg.get("path", "C:\\")
                    await websocket.send_text(json.dumps({"files": _perform_list_files(path)}))
                else:
                    await websocket.send_text(json.dumps({"files": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "list_processes":
                if msg.get("pin") == SECRET_PIN:
                    try:
                        processes = await asyncio.to_thread(_list_processes)
                        await websocket.send_text(json.dumps({"processes": processes}))
                    except Exception as e:
                        await websocket.send_text(json.dumps({"processes": {"error": str(e)}}))
                else:
                    await websocket.send_text(json.dumps({"processes": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "kill_process":
                if msg.get("pin") == SECRET_PIN:
                    result = await asyncio.to_thread(_kill_process, msg.get("pid"))
                    await websocket.send_text(json.dumps({"process_result": result}))
                else:
                    await websocket.send_text(json.dumps({
                        "process_result": {
                            "success": False,
                            "pid": msg.get("pid"),
                            "message": "Access Denied: Wrong PIN",
                        }
                    }))
            elif action == "ai_command":
                if msg.get("pin") == SECRET_PIN:
                    req_text = msg.get("text")
                    history = msg.get("history")
                    if not isinstance(req_text, str) or not req_text.strip():
                        await websocket.send_text(json.dumps({"ai_result": {"error": "Empty AI request."}}))
                        continue
                    reply, err = await asyncio.to_thread(_call_gemini_sync, req_text, history)
                    if err:
                        await websocket.send_text(json.dumps({"ai_result": {"error": err}}))
                        continue
                    cmd = _clean_gemini_command(reply)
                    refuse_match = re.match(r"^REFUSE:\s*(.*)$", cmd, re.IGNORECASE | re.DOTALL)
                    if refuse_match:
                        refuse_reason = refuse_match.group(1).strip() or "Request refused."
                        await websocket.send_text(json.dumps({"ai_result": {"error": f"REFUSE: {refuse_reason}"}}))
                        continue
                    if not cmd:
                        await websocket.send_text(json.dumps({"ai_result": {"error": "Gemini returned an empty command."}}))
                        continue
                    if cmd in recent_ai_commands:
                        recent_ai_commands.remove(cmd)
                    recent_ai_commands.append(cmd)
                    risk, reason = _classify_ai_command_risk(cmd)
                    if risk == "warn":
                        await websocket.send_text(json.dumps({
                            "ai_result": {
                                "command": cmd,
                                "risk": "warn",
                                "reason": reason,
                            }
                        }))
                    else:
                        out, exec_err = await asyncio.to_thread(_execute_ai_command_sync, cmd)
                        if exec_err:
                            await websocket.send_text(json.dumps({"ai_result": {"error": exec_err}}))
                        else:
                            await websocket.send_text(json.dumps({
                                "ai_result": {
                                    "command": cmd,
                                    "risk": "safe",
                                    "reason": reason,
                                    "output": out,
                                }
                            }))
                else:
                    await websocket.send_text(json.dumps({"ai_result": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "ai_command_execute":
                if msg.get("pin") == SECRET_PIN:
                    cmd = msg.get("command")
                    if not isinstance(cmd, str) or not cmd.strip():
                        await websocket.send_text(json.dumps({"ai_result": {"error": "Empty command."}}))
                        continue
                    if cmd not in recent_ai_commands:
                        await websocket.send_text(json.dumps({
                            "ai_result": {"error": "Command not approved or expired for this connection."}
                        }))
                        continue
                    out, exec_err = await asyncio.to_thread(_execute_ai_command_sync, cmd)
                    if exec_err:
                        await websocket.send_text(json.dumps({"ai_result": {"error": exec_err}}))
                    else:
                        await websocket.send_text(json.dumps({
                            "ai_result": {
                                "command": cmd,
                                "output": out,
                                "executed": True,
                            }
                        }))
                else:
                    await websocket.send_text(json.dumps({"ai_result": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "wifi_info":
                if msg.get("pin") == SECRET_PIN:
                    info = await asyncio.to_thread(_get_wifi_info_sync)
                    await websocket.send_text(json.dumps({"wifi_info": info}))
                else:
                    await websocket.send_text(json.dumps({"wifi_info": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "lan_scan":
                if msg.get("pin") == SECRET_PIN:
                    wifi_hint = await asyncio.to_thread(_get_wifi_info_sync)
                    pc_ip_hint = wifi_hint.get("pc_ip", "")
                    prefix_hint = ".".join(pc_ip_hint.split(".")[:3]) + ".x" if pc_ip_hint else "LAN"
                    await websocket.send_text(json.dumps({
                        "network_scan_progress": {
                            "subnet": wifi_hint.get("subnet", ""),
                            "message": f"Scanning {prefix_hint}...",
                        }
                    }))
                    scan_result = await asyncio.to_thread(_perform_lan_scan_sync)
                    await websocket.send_text(json.dumps({"network_scan": scan_result}))
                else:
                    await websocket.send_text(json.dumps({"network_scan": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "ping_host":
                if msg.get("pin") == SECRET_PIN:
                    res = await asyncio.to_thread(_ping_host_sync, str(msg.get("ip", "")))
                    await websocket.send_text(json.dumps({"ping_result": res}))
                else:
                    await websocket.send_text(json.dumps({"ping_result": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "port_check":
                if msg.get("pin") == SECRET_PIN:
                    target_ip = str(msg.get("ip", ""))
                    try:
                        target_port = int(msg.get("port", 80))
                    except (TypeError, ValueError):
                        target_port = 80
                    is_open = await asyncio.to_thread(_check_host_port_sync, target_ip, target_port)
                    await websocket.send_text(json.dumps({
                        "port_result": {"ip": target_ip, "port": target_port, "open": is_open}
                    }))
                else:
                    await websocket.send_text(json.dumps({"port_result": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "http_probe":
                if msg.get("pin") == SECRET_PIN:
                    target_ip = str(msg.get("ip", ""))
                    raw_port = msg.get("port")
                    try:
                        target_port = int(raw_port) if raw_port is not None else None
                    except (TypeError, ValueError):
                        target_port = None
                    raw_scheme = msg.get("scheme")
                    target_scheme = str(raw_scheme) if raw_scheme else None
                    res = await asyncio.to_thread(_probe_http_root_sync, target_ip, target_port, target_scheme)
                    await websocket.send_text(json.dumps({"http_probe_result": res}))
                else:
                    await websocket.send_text(json.dumps({"http_probe_result": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "rename_device":
                if msg.get("pin") == SECRET_PIN:
                    dev, err = await asyncio.to_thread(_upsert_device_name, msg.get("ip"), msg.get("name"))
                    if err:
                        await websocket.send_text(json.dumps({"device_renamed": {"error": err}}))
                    else:
                        await websocket.send_text(json.dumps({"device_renamed": dev}))
                else:
                    await websocket.send_text(json.dumps({"device_renamed": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "rename_pc":
                if msg.get("pin") == SECRET_PIN:
                    raw_name = msg.get("name", "")
                    clean_name = raw_name.strip() if isinstance(raw_name, str) else ""
                    if not clean_name or len(clean_name) > 64 or any(ord(c) < 32 for c in clean_name):
                        await websocket.send_text(json.dumps({"pc_renamed": {"error": "PC name must be 1-64 characters"}}))
                    else:
                        def _do_rename_pc(new_name: str) -> dict:
                            data_path = os.path.join(APP_DIR, "data.bin")
                            tmp_path = f"{data_path}.tmp"
                            with open(tmp_path, "w", encoding="utf-8") as f:
                                f.write(new_name)
                            os.replace(tmp_path, data_path)
                            fb_ok = False
                            fb_err = ""
                            try:
                                cfg = _load_config_dict()
                                api_key = str(cfg.get("firebase_web_api_key") or "").strip()
                                db_url = str(cfg.get("firebase_database_url") or "").strip().rstrip("/")
                                refresh_token = str(cfg.get("firebase_refresh_token") or "").strip()
                                if api_key and db_url and refresh_token:
                                    dev_id = _ensure_device_id()
                                    id_token, _ = _firebase_sync_worker._ensure_token(api_key, refresh_token, force=False)
                                    try:
                                        firebase_sync.put_rtdb_json(
                                            db_url,
                                            f"devices/{dev_id}/name",
                                            id_token,
                                            new_name,
                                            timeout=5.0,
                                            urlopen_fn=_firebase_sync_worker.urlopen_fn,
                                        )
                                    except urllib.error.HTTPError as exc:
                                        if exc.code == 401:
                                            id_token, _ = _firebase_sync_worker._ensure_token(api_key, refresh_token, force=True)
                                            firebase_sync.put_rtdb_json(
                                                db_url,
                                                f"devices/{dev_id}/name",
                                                id_token,
                                                new_name,
                                                timeout=5.0,
                                                urlopen_fn=_firebase_sync_worker.urlopen_fn,
                                            )
                                        else:
                                            raise
                                    fb_ok = True
                            except Exception as exc:
                                fb_err = str(exc)
                            res = {"name": new_name, "firebase_updated": fb_ok}
                            if fb_err:
                                res["firebase_error"] = fb_err
                            return res

                        rename_res = await asyncio.to_thread(_do_rename_pc, clean_name)
                        await websocket.send_text(json.dumps({"pc_renamed": rename_res}))
                else:
                    await websocket.send_text(json.dumps({"pc_renamed": {"error": "Access Denied: Wrong PIN"}}))
            elif action == "voice_get":
                await websocket.send_text(json.dumps({"voice_state": voice_changer.get_state()}))
            elif action == "voice_set":
                v_res = await asyncio.to_thread(
                    voice_changer.update_state,
                    normal_mode=msg.get("normal_mode"),
                    effect=msg.get("effect"),
                    system_sound=msg.get("system_sound"),
                )
                if getattr(websocket, "client_state", None) is None or websocket.client_state.name == "CONNECTED":
                    await websocket.send_text(json.dumps({"voice_state": v_res}))
    except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError): pass
    except Exception as exc:
        if "WebSocketDisconnect" not in type(exc).__name__:
            raise
    finally:
        stop.set()
        pusher.cancel()
        for k in list(held_keys):
            try: pyautogui.keyUp(k)
            except Exception: pass
        _perform_set_block_input(False)

_audio_session_id = 0

@app.get("/live/start")
async def live_start(source: str = "system"):
    ok = live_mic.start(source=source)
    if not ok: return {"error": f"Audio source '{source}' unavailable"}
    return {"rate": live_mic.rate, "source": live_mic.source, "start_seq": live_mic.next_seq}

@app.get("/live/audio")
async def live_audio_chunk(seq: int = 0):
    served, data = await live_mic.get_chunk(seq)
    if data is None: return Response(status_code=204)
    return Response(content=data, media_type="application/octet-stream", headers={"X-Seq": str(served)})

@app.get("/live/stop")
async def live_stop():
    global _audio_session_id
    _audio_session_id += 1
    live_mic.stop()
    return {"result": "stopped"}

@app.get("/download")
async def download_file(path: str = ""):
    if not path or not os.path.isfile(path):
        return Response(status_code=404)
    try:
        return FileResponse(path, media_type="application/octet-stream", filename=os.path.basename(path))
    except Exception:
        return Response(status_code=500)

BROWSER_VIEW_MIME_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".md": "text/plain",
    ".json": "application/json",
    ".xml": "text/plain",
    ".csv": "text/csv",
    ".html": "text/html",
    ".htm": "text/html",
    ".js": "text/plain",
    ".css": "text/plain",
}

@app.get("/view")
async def view_file(path: str = ""):
    if not path or not os.path.isfile(path):
        return Response(status_code=404)
    extension = os.path.splitext(path)[1].lower()
    media_type = BROWSER_VIEW_MIME_TYPES.get(extension)
    if not media_type:
        return Response(status_code=415)
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if extension in {".svg", ".html", ".htm"}:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; media-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'"
    return FileResponse(
        path,
        media_type=media_type,
        filename=os.path.basename(path),
        content_disposition_type="inline",
        headers=headers,
    )

@app.get("/download_zip")
async def download_zip(path: str = ""):
    if not path or not os.path.isdir(path):
        return Response(status_code=404)
    import zipfile, tempfile
    try:
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
        tmp.close()
        skipped = []
        with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            base = os.path.abspath(path)
            for root, dirs, files in os.walk(base):
                rel_root = os.path.relpath(root, base)
                if rel_root == ".":
                    rel_root = ""
                if not files and not dirs:
                    arc_dir = rel_root.replace(os.sep, "/") + "/"
                    try:
                        zf.writestr(arc_dir, "")
                    except Exception:
                        pass
                    continue
                for d in dirs:
                    arc_dir = (os.path.join(rel_root, d) if rel_root else d).replace(os.sep, "/") + "/"
                    try:
                        zf.writestr(arc_dir, "")
                    except Exception:
                        pass
                for f in files:
                    full = os.path.join(root, f)
                    arc = (os.path.join(rel_root, f) if rel_root else f).replace(os.sep, "/")
                    try:
                        zf.write(full, arc)
                    except Exception as e:
                        skipped.append(arc + " (" + str(e) + ")")
        folder_name = os.path.basename(os.path.normpath(path)) or "folder"
        return FileResponse(tmp.name, media_type="application/zip", filename=folder_name + ".zip")
    except Exception as e:
        return Response(status_code=500, content=str(e))

@app.post("/update/upload")
async def update_upload(request: Request):
    pin = request.query_params.get("pin", "")
    if pin != SECRET_PIN:
        return {"error": "Access Denied: Wrong PIN"}
    try:
        body = await request.body()
        if len(body) < 1024 * 1024:
            return {"error": "File too small — not a valid books.exe"}
        new_exe = os.path.join(APP_DIR, "books_new.exe")
        with open(new_exe, "wb") as f:
            f.write(body)
        swap_bat = os.path.join(APP_DIR, "update_swap.bat")
        if not os.path.exists(swap_bat):
            with open(swap_bat, "w") as f:
                f.write('@echo off\n')
                f.write(f'cd /d "{APP_DIR}"\n')
                f.write('set "_MEIPASS2="\n')
                f.write('set "_PYI_APPLICATION_HOME_DIR="\n')
                f.write('set "_PYI_PARENT_PROCESS_LEVEL="\n')
                f.write('set "_PYI_ARCHIVE_FILE="\n')
                f.write('timeout /t 3 /nobreak >nul\n')
                f.write('taskkill /IM books.exe /F /T >nul 2>&1\n')
                f.write('timeout /t 2 /nobreak >nul\n')
                f.write('if exist "books.exe" move /Y "books.exe" "books_old.exe" >nul 2>&1\n')
                f.write('if exist "books_new.exe" move /Y "books_new.exe" "books.exe" >nul 2>&1\n')
                f.write('echo pending > "update_test.pending"\n')
                f.write(f'start "" /D "{APP_DIR}" "{os.path.join(APP_DIR, "books.exe")}"\n')
        clean_env = os.environ.copy()
        for pyi_var in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_ARCHIVE_FILE"):
            clean_env.pop(pyi_var, None)
        subprocess.Popen(
            ["cmd", "/c", swap_bat],
            cwd=APP_DIR,
            env=clean_env,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        )
        return {"result": "Update received. PC will swap and restart in 3 seconds. Refresh phone in 15 seconds."}
    except Exception as e:
        return {"error": f"Update failed: {e}"}

@app.post("/upload")
async def upload_file(request: Request):
    if request.query_params.get("pin", "") != SECRET_PIN:
        return Response(
            status_code=403,
            content=json.dumps({"upload": {"success": False, "error": "Access Denied: Wrong PIN"}}),
            media_type="application/json",
        )

    folder = request.query_params.get("path", "").strip()
    name = request.query_params.get("name", "")
    if not folder:
        return {"upload": {"success": False, "error": "Destination folder is required."}}
    try:
        safe_name = _sanitize_upload_name(name)
    except ValueError as e:
        return {"upload": {"success": False, "error": str(e)}}

    upload_file = None
    temp_path = None
    total_size = 0
    try:
        upload_file = await asyncio.to_thread(_create_upload_temp_file, folder)
        temp_path = upload_file.name
        async for chunk in request.stream():
            if not chunk:
                continue
            await asyncio.to_thread(_write_upload_chunk, upload_file, chunk)
            total_size += len(chunk)
        await asyncio.to_thread(_close_upload_file, upload_file)
        upload_file = None

        final_path = os.path.join(folder, safe_name)
        await asyncio.to_thread(_finish_upload, temp_path, final_path)
        temp_path = None
    except (OSError, ClientDisconnect) as e:
        return {"upload": {"success": False, "error": f"Upload failed: {e}"}}
    finally:
        if upload_file is not None:
            try:
                await asyncio.to_thread(_close_upload_file, upload_file)
            except OSError:
                pass
        if temp_path is not None:
            try:
                await asyncio.to_thread(os.remove, temp_path)
            except OSError:
                pass

    size_mb = round(total_size / (1024 * 1024), 2)
    response = {
        "success": True,
        "message": f"Uploaded '{safe_name}' successfully.",
        "path": os.path.join(folder, safe_name),
        "size_mb": size_mb,
    }
    if total_size > 100 * 1024 * 1024:
        response["warning"] = "Large upload completed (over 100 MB)."
    return {"upload": response}

@app.websocket("/ws/audio")
async def audio_websocket(websocket: WebSocket, source: str = "system"):
    global _audio_session_id
    await websocket.accept()
    _audio_session_id += 1
    my_id = _audio_session_id
    if not live_mic.start(source=source):
        await websocket.send_text(json.dumps({"error": f"Audio source '{source}' unavailable"}))
        await websocket.close()
        return
    await websocket.send_text(json.dumps({"rate": live_mic.rate, "source": live_mic.source}))
    seq = live_mic.next_seq
    try:
        while my_id == _audio_session_id and not _shutting_down:
            served, data = await live_mic.get_chunk(seq, timeout=0.5)
            if my_id != _audio_session_id or _shutting_down: break
            if data is not None: seq = served + 1; await websocket.send_bytes(data)
    except (WebSocketDisconnect, asyncio.CancelledError): pass
    finally:
        if my_id == _audio_session_id: live_mic.stop()

@app.post("/ptt/audio")
async def ptt_audio(request: Request):
    data = await request.body()
    rate = int(request.query_params.get("rate", "16000"))
    if len(data) > 0: await ptt.handle_audio(data, rate)
    return {"ok": True}

import threading
import socket
import re
import ssl
import urllib.request
import urllib.parse

_SERVER_START_MONO = time.perf_counter()
_TUNNEL_TARGET_PORT = 8000
_QUICK_TUNNEL_URL_RE = re.compile(r"https://(?!api\.trycloudflare\.com\b)[a-zA-Z0-9-]+\.trycloudflare\.com")


def _cleanup_orphan_cloudflared(cloudflared_path: str, log_fn=None) -> int:
    """Terminate any lingering orphan cloudflared.exe left running from this APP_DIR."""
    killed = 0
    try:
        import psutil
        target_norm = os.path.normcase(os.path.abspath(cloudflared_path))
        for p in psutil.process_iter(["pid", "name", "exe"]):
            try:
                pname = (p.info.get("name") or "").lower()
                pexe = p.info.get("exe") or ""
                if pname == "cloudflared.exe" and pexe and os.path.normcase(os.path.abspath(pexe)) == target_norm:
                    p.terminate()
                    try:
                        p.wait(timeout=3)
                    except psutil.TimeoutExpired:
                        p.kill()
                    killed += 1
                    if log_fn:
                        log_fn(f"[TUNNEL-TIMING] cleaned_orphan_cloudflared pid={p.info.get('pid')}")
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
    except Exception:
        pass
    return killed


def run_telegram_tunnel():
    global _telegram_tunnel_process
    if _telegram_tunnel_stop.wait(0.3):
        return

    log_path = os.path.join(APP_DIR, "tunnel_log.txt")
    try:
        if os.path.exists(log_path) and os.path.getsize(log_path) > 2 * 1024 * 1024:
            bak_path = log_path + ".1"
            try:
                if os.path.exists(bak_path):
                    os.remove(bak_path)
            except OSError:
                pass
            try:
                os.replace(log_path, bak_path)
            except OSError:
                pass
    except OSError:
        pass

    log_file = open(log_path, "a", buffering=1, encoding="utf-8", errors="ignore")
    log_lock = threading.Lock()
    TOKEN, CHAT_ID = _load_telegram_config()
    CLOUDFLARED = os.path.join(APP_DIR, "cloudflared.exe")
    URL_RE = _QUICK_TUNNEL_URL_RE

    TG_CONTEXT = ssl.create_default_context()
    TG_CONTEXT.check_hostname = False
    TG_CONTEXT.verify_mode = ssl.CERT_NONE
    NO_WINDOW = subprocess.CREATE_NO_WINDOW

    def _tlog(msg: str) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        dt = time.perf_counter() - _SERVER_START_MONO
        with log_lock:
            try:
                log_file.write(f"[{ts}] [+{dt:.2f}s] {msg}\n")
                log_file.flush()
            except OSError:
                pass

    def send_telegram(text, label="tg", retries=4):
        if not TOKEN or not CHAT_ID:
            return
        data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text}).encode()
        for attempt_idx in range(1, retries + 1):
            if _telegram_tunnel_stop.is_set() and label != "tg_missing":
                return
            t0 = time.perf_counter()
            try:
                urllib.request.urlopen(
                    f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    data=data, timeout=20, context=TG_CONTEXT
                )
                ms = int((time.perf_counter() - t0) * 1000)
                _tlog(f"[TUNNEL-TIMING] {label}_sent ok ({ms} ms, attempt={attempt_idx})")
                return
            except Exception as exc:
                ms = int((time.perf_counter() - t0) * 1000)
                _tlog(f"[TUNNEL-TIMING] {label}_failed ({ms} ms, attempt={attempt_idx}/{retries}): {type(exc).__name__}: {exc}")
                if attempt_idx < retries:
                    wait_s = min(8.0, 2.0 * attempt_idx)
                    if _telegram_tunnel_stop.wait(wait_s):
                        return

    def send_telegram_async(text, label="tg"):
        threading.Thread(target=send_telegram, args=(text, label), daemon=True).start()

    try:
        if not os.path.exists(CLOUDFLARED):
            _tlog("[TUNNEL-TIMING] cloudflared.exe missing!")
            send_telegram(f"❌ [{_tg_device_tag()}] error: cloudflared.exe is missing!", label="tg_missing")
            return

        _cleanup_orphan_cloudflared(CLOUDFLARED, log_fn=_tlog)

        _tlog(f"Waiting for local server on port {_TUNNEL_TARGET_PORT} to be ready...")
        server_ready = False
        while not server_ready and not _telegram_tunnel_stop.is_set():
            try:
                with socket.create_connection(("127.0.0.1", _TUNNEL_TARGET_PORT), timeout=1):
                    server_ready = True
            except (OSError, ConnectionRefusedError):
                _telegram_tunnel_stop.wait(0.25)

        if _telegram_tunnel_stop.is_set():
            return
        _tlog(f"[TUNNEL-TIMING] port_{_TUNNEL_TARGET_PORT}_ready; starting Cloudflare tunnel (--protocol http2)...")
        send_telegram_async(f"🔄 [{_tg_device_tag()}] restarted - tunnel starting...", label="tg_start")

        attempt = 0
        use_ipv4_only = True
        while not _telegram_tunnel_stop.is_set():
            attempt += 1
            spawn_t0 = time.perf_counter()
            edge_ver = "4" if use_ipv4_only else "auto"
            cmd = [
                CLOUDFLARED, "tunnel",
                "--no-prechecks",
                "--protocol", "http2",
                "--edge-ip-version", edge_ver,
                "--retries", "5",
                "--url", f"https://127.0.0.1:{_TUNNEL_TARGET_PORT}",
                "--no-tls-verify",
            ]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                    encoding="utf-8", errors="ignore", creationflags=NO_WINDOW,
                )
            except OSError as exc:
                _tlog(f"Could not start cloudflared: {type(exc).__name__}: {exc}")
                _telegram_tunnel_stop.wait(5)
                continue

            with _telegram_tunnel_process_lock:
                _telegram_tunnel_process = proc
                stopping = _telegram_tunnel_stop.is_set()
            if stopping:
                proc.terminate()

            _tlog(f"[TUNNEL-TIMING] cloudflared_started pid={proc.pid} attempt={attempt} protocol=http2 edge_ip={edge_ver}")
            url = None
            reg_logged = False
            ever_registered = False
            consec_conn_errs = 0
            start_time = time.time()
            for line in proc.stdout:
                with log_lock:
                    try:
                        log_file.write(line)
                    except OSError:
                        pass
                if url is None:
                    m = URL_RE.search(line)
                    if m:
                        url = m.group(0)
                        spawn_dt = time.perf_counter() - spawn_t0
                        _tlog(f"[TUNNEL-TIMING] url_detected={url} (spawn_to_url={spawn_dt:.2f}s)")
                        _set_tunnel_url(url)
                        send_telegram_async(
                            f"✅ PCScreen is ONLINE on [{_tg_device_tag()}]!\n\nOpen this link from anywhere:\n{url}",
                            label="tg_online",
                        )
                if "Registered tunnel connection" in line:
                    ever_registered = True
                    consec_conn_errs = 0
                    if not reg_logged:
                        reg_logged = True
                        spawn_dt = time.perf_counter() - spawn_t0
                        _tlog(f"[TUNNEL-TIMING] tunnel_registered (spawn_to_reg={spawn_dt:.2f}s)")
                elif "Unauthorized: Tunnel not found" in line:
                    _tlog(f"[TUNNEL-RECOVERY] Quick tunnel invalidated by edge (Unauthorized: Tunnel not found); terminating pid={proc.pid} for fresh tunnel...")
                    _set_tunnel_url(None)
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    break
                elif ("DialContext error" in line or "Unable to establish connection with Cloudflare edge" in line or "Register tunnel error from server side" in line):
                    consec_conn_errs += 1
                    if consec_conn_errs >= 4:
                        _tlog(f"[TUNNEL-RECOVERY] {consec_conn_errs} consecutive edge connection errors on pid={proc.pid}; restarting for fresh edge connection...")
                        _set_tunnel_url(None)
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                        break

                if url is None and time.time() - start_time > 120:
                    send_telegram_async(f"⚠️ [{_tg_device_tag()}] no link yet - checking...", label="tg_slow")
                    start_time = time.time()

            try:
                exit_code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                exit_code = proc.wait()
            run_dur = time.perf_counter() - spawn_t0
            _set_tunnel_url(None)
            with _telegram_tunnel_process_lock:
                if _telegram_tunnel_process is proc:
                    _telegram_tunnel_process = None
            if _telegram_tunnel_stop.is_set():
                _tlog(f"cloudflared process pid={proc.pid} stopped during server shutdown (code {exit_code}, uptime={run_dur:.1f}s)")
                return
            if not ever_registered:
                # Toggle IPv4-only vs auto if an attempt fails before registering (supports IPv6-only networks)
                use_ipv4_only = not use_ipv4_only
            _tlog(
                f"cloudflared process pid={proc.pid} exited (code {exit_code} / "
                f"0x{exit_code & 0xFFFFFFFF:08X}, uptime={run_dur:.1f}s, next_edge_ip={'4' if use_ipv4_only else 'auto'}); restarting in 3 seconds..."
            )
            _telegram_tunnel_stop.wait(3)
    finally:
        try:
            log_file.close()
        except OSError:
            pass


async def stop_telegram_tunnel():
    _telegram_tunnel_stop.set()
    with _telegram_tunnel_process_lock:
        proc = _telegram_tunnel_process
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError as exc:
            print(f"Could not stop cloudflared process pid={proc.pid}: {exc}")

    thread = _telegram_tunnel_thread
    if thread is not None and thread.is_alive():
        await asyncio.to_thread(thread.join, 5)


_telegram_tunnel_thread = threading.Thread(target=run_telegram_tunnel, daemon=True)
_telegram_tunnel_thread.start()
_display_power_listener_thread = threading.Thread(
    target=_listen_for_display_power_changes, daemon=True
)
_display_power_listener_thread.start()

if __name__ == "__main__":
    import uvicorn
    cert_path = os.path.join(APP_DIR, "cert.pem")
    key_path = os.path.join(APP_DIR, "key.pem")
    kwargs = {"host": "0.0.0.0", "port": 8000, "timeout_graceful_shutdown": 1}
    if os.path.exists(cert_path) and os.path.exists(key_path):
        kwargs["ssl_certfile"] = cert_path
        kwargs["ssl_keyfile"] = key_path
    try:
        uvicorn.run(app, **kwargs)
    except (KeyboardInterrupt, asyncio.CancelledError): pass