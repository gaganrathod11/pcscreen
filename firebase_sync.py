import base64
import ctypes
from ctypes import wintypes
import json
import os
import platform
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_DPAPI_ENVELOPE_KEY = "__dpapi__"
_DPAPI_VERSION = 1
_DPAPI_BLOB_KEY = "blob"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_config_io_lock = threading.RLock()


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_available() -> bool:
    return os.name == "nt"


def _dpapi_protect(plaintext: bytes) -> bytes:
    """Encrypt bytes using Windows DPAPI in CurrentUser scope."""
    if not _dpapi_available():
        raise OSError("Windows DPAPI is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = (ctypes.c_ubyte * max(1, len(plaintext))).from_buffer_copy(plaintext or b"\x00")
    in_blob = _DATA_BLOB(len(plaintext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(cipher_blob: bytes) -> bytes:
    """Decrypt CurrentUser-scoped Windows DPAPI bytes in memory."""
    if not _dpapi_available():
        raise OSError("Windows DPAPI is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = (ctypes.c_ubyte * max(1, len(cipher_blob))).from_buffer_copy(cipher_blob or b"\x00")
    in_blob = _DATA_BLOB(len(cipher_blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _is_dpapi_envelope(data: object) -> bool:
    return (
        isinstance(data, dict)
        and data.get(_DPAPI_ENVELOPE_KEY) == _DPAPI_VERSION
        and isinstance(data.get(_DPAPI_BLOB_KEY), str)
    )


def _write_json_atomic_raw(path: str, data: dict) -> None:
    target_dir = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(target_dir, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
            prefix=".config-",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(data, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
        os.replace(tmp_path, path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def save_config_dict_atomic(path: str, data: dict, *, encrypt: bool = True) -> None:
    """Atomically write config dict, encrypting with CurrentUser DPAPI when available."""
    with _config_io_lock:
        payload = data
        if encrypt and _dpapi_available():
            try:
                raw_json = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
                protected = _dpapi_protect(raw_json)
                payload = {
                    _DPAPI_ENVELOPE_KEY: _DPAPI_VERSION,
                    _DPAPI_BLOB_KEY: base64.b64encode(protected).decode("ascii"),
                }
            except Exception as exc:
                print(f"Warning: DPAPI encryption failed; keeping plaintext fallback ({exc}).")
                payload = data
        _write_json_atomic_raw(path, payload)


def load_config_dict(path: str, *, encrypt_plaintext: bool = True) -> dict:
    """Load config.json, decrypting DPAPI or migrating plaintext in-place on first load."""
    with _config_io_lock:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError, ValueError):
            return {}

        if not isinstance(data, dict):
            return {}

        if _is_dpapi_envelope(data):
            try:
                cipher_bytes = base64.b64decode(data[_DPAPI_BLOB_KEY].encode("ascii"), validate=True)
                plain_bytes = _dpapi_unprotect(cipher_bytes)
                inner = json.loads(plain_bytes.decode("utf-8"))
                if isinstance(inner, dict):
                    return inner
            except Exception as exc:
                print(f"Warning: could not decrypt DPAPI config '{path}': {exc}")
            return {}

        if encrypt_plaintext and _dpapi_available():
            try:
                save_config_dict_atomic(path, data, encrypt=True)
            except Exception as exc:
                print(f"Warning: could not encrypt '{path}' in-place ({exc}); using plaintext fallback.")
        return data


def _load_json_dict(path: str) -> dict:
    return load_config_dict(path)


def _save_json_dict_atomic(path: str, data: dict) -> None:
    save_config_dict_atomic(path, data)


def exchange_refresh_token(
    web_api_key: str,
    refresh_token: str,
    *,
    timeout: float = 5.0,
    urlopen_fn=None,
) -> tuple[str, str, str, int]:
    """Exchange a Firebase refresh_token for (id_token, user_id, rotated_refresh_token, expires_in)."""
    url = (
        "https://securetoken.googleapis.com/v1/token"
        f"?key={urllib.parse.quote(web_api_key.strip(), safe='')}"
    )
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token.strip(),
    }).encode("ascii")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    opener = urlopen_fn or urllib.request.urlopen
    with opener(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    id_token = str(data.get("access_token") or data.get("id_token") or "").strip()
    user_id = str(data.get("user_id") or "").strip()
    rotated = str(data.get("refresh_token") or refresh_token).strip()
    try:
        expires_in = int(data.get("expires_in") or 3600)
    except (TypeError, ValueError):
        expires_in = 3600
    if not id_token or not user_id:
        raise ValueError("Firebase token response missing access_token or user_id.")
    return id_token, user_id, rotated, expires_in


def get_rtdb_json(
    db_url: str,
    rel_path: str,
    id_token: str,
    *,
    timeout: float = 5.0,
    urlopen_fn=None,
):
    """GET JSON value from Firebase Realtime Database REST endpoint (returns None on 404/null)."""
    base = db_url.rstrip("/")
    rel = rel_path.lstrip("/")
    url = f"{base}/{rel}.json?auth={urllib.parse.quote(id_token, safe='')}"
    req = urllib.request.Request(url, method="GET")
    opener = urlopen_fn or urllib.request.urlopen
    try:
        with opener(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def put_rtdb_json(
    db_url: str,
    rel_path: str,
    id_token: str,
    payload,
    *,
    timeout: float = 5.0,
    urlopen_fn=None,
) -> None:
    """PUT JSON payload to Firebase Realtime Database REST endpoint."""
    base = db_url.rstrip("/")
    rel = rel_path.lstrip("/")
    url = f"{base}/{rel}.json?auth={urllib.parse.quote(id_token, safe='')}"
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    opener = urlopen_fn or urllib.request.urlopen
    with opener(req, timeout=timeout) as resp:
        resp.read()


class FirebaseSyncWorker:
    """Background daemon that registers this PC device in Firebase RTDB and sends heartbeats."""

    def __init__(
        self,
        *,
        config_file: str,
        get_device_id,
        get_device_name,
        get_tunnel_url,
        agent_version: str,
        heartbeat_seconds: float = 60.0,
        retry_seconds: float = 30.0,
        poll_seconds: float = 5.0,
        urlopen_fn=None,
    ):
        self.config_file = config_file
        self.get_device_id = get_device_id
        self.get_device_name = get_device_name
        self.get_tunnel_url = get_tunnel_url
        self.agent_version = agent_version
        self.heartbeat_seconds = heartbeat_seconds
        self.retry_seconds = retry_seconds
        self.poll_seconds = poll_seconds
        self.urlopen_fn = urlopen_fn
        self.data_file = os.path.join(os.path.dirname(os.path.abspath(config_file)), "data.bin")

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._id_token: str = ""
        self._token_expires_at: float = 0.0
        self._agent_uid: str = ""
        self._db_url: str = ""
        self._device_id: str = ""

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="firebase-sync", daemon=True)
        self._thread.start()

    def _read_firebase_config(self) -> tuple[str, str, str]:
        cfg = _load_json_dict(self.config_file)
        api_key = str(cfg.get("firebase_web_api_key") or "").strip()
        db_url = str(cfg.get("firebase_database_url") or "").strip().rstrip("/")
        refresh_token = str(cfg.get("firebase_refresh_token") or "").strip()
        return api_key, db_url, refresh_token

    def _ensure_token(self, api_key: str, refresh_token: str, force: bool = False) -> tuple[str, str]:
        now = time.monotonic()
        with self._state_lock:
            if not force and self._id_token and self._agent_uid and now < self._token_expires_at - 600:
                return self._id_token, self._agent_uid

        id_token, uid, rotated, expires_in = exchange_refresh_token(
            api_key,
            refresh_token,
            timeout=5.0,
            urlopen_fn=self.urlopen_fn,
        )
        if rotated and rotated != refresh_token:
            cfg = _load_json_dict(self.config_file)
            cfg["firebase_refresh_token"] = rotated
            try:
                _save_json_dict_atomic(self.config_file, cfg)
            except OSError as exc:
                print(f"Firebase sync: could not persist rotated refresh_token: {exc}")

        with self._state_lock:
            self._id_token = id_token
            self._agent_uid = uid
            self._token_expires_at = time.monotonic() + max(120, expires_in)
        return id_token, uid

    def _heartbeat_once(self) -> tuple[bool, str | None]:
        api_key, db_url, refresh_token = self._read_firebase_config()
        if not (api_key and db_url and refresh_token):
            return False, "missing_config"

        tunnel_url = self.get_tunnel_url()
        if not tunnel_url:
            return False, "no_tunnel"

        device_id = self.get_device_id()
        device_name = self.get_device_name()
        with self._state_lock:
            self._db_url = db_url
            self._device_id = device_id

        id_token, uid = self._ensure_token(api_key, refresh_token, force=False)
        try:
            remote_name = None
            try:
                remote_name = get_rtdb_json(
                    db_url,
                    f"devices/{device_id}/name",
                    id_token,
                    timeout=5.0,
                    urlopen_fn=self.urlopen_fn,
                )
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    id_token, uid = self._ensure_token(api_key, refresh_token, force=True)
                    remote_name = get_rtdb_json(
                        db_url,
                        f"devices/{device_id}/name",
                        id_token,
                        timeout=5.0,
                        urlopen_fn=self.urlopen_fn,
                    )
            if isinstance(remote_name, str):
                clean_remote = remote_name.strip()
                if clean_remote and len(clean_remote) <= 64 and not any(ord(c) < 32 for c in clean_remote):
                    if clean_remote != device_name:
                        try:
                            target_dir = os.path.dirname(os.path.abspath(self.data_file)) or "."
                            os.makedirs(target_dir, exist_ok=True)
                            tmp_name_path = f"{self.data_file}.tmp"
                            with open(tmp_name_path, "w", encoding="utf-8") as nf:
                                nf.write(clean_remote)
                            os.replace(tmp_name_path, self.data_file)
                            device_name = clean_remote
                        except OSError as exc:
                            print(f"Firebase sync: could not update data.bin from remote name: {exc}")
        except Exception as exc:
            print(f"Firebase sync: remote name check skipped: {exc}")

        payload = {
            "name": device_name,
            "agent_uid": uid,
            "tunnel_url": tunnel_url,
            "last_seen": int(time.time()),
            "online": True,
            "agent_version": self.agent_version,
            "platform": f"{platform.system()} {platform.release()}".strip(),
        }
        try:
            put_rtdb_json(
                db_url,
                f"devices/{device_id}",
                id_token,
                payload,
                timeout=5.0,
                urlopen_fn=self.urlopen_fn,
            )
            return True, tunnel_url
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                id_token, uid = self._ensure_token(api_key, refresh_token, force=True)
                payload["agent_uid"] = uid
                put_rtdb_json(
                    db_url,
                    f"devices/{device_id}",
                    id_token,
                    payload,
                    timeout=5.0,
                    urlopen_fn=self.urlopen_fn,
                )
                return True, tunnel_url
            raise

    def _run(self) -> None:
        api_key, db_url, refresh_token = self._read_firebase_config()
        if not (api_key and db_url and refresh_token):
            print("Firebase sync disabled: add firebase_web_api_key, firebase_database_url, and firebase_refresh_token to config.json.")
            return

        last_sent_url: str | None = None
        last_sent_at: float = 0.0

        while not self._stop_event.is_set():
            try:
                cur_url = self.get_tunnel_url()
                now = time.monotonic()
                url_changed = bool(cur_url and cur_url != last_sent_url)
                due = cur_url and (url_changed or (now - last_sent_at >= self.heartbeat_seconds))
                if not cur_url:
                    last_sent_url = None
                    self._stop_event.wait(self.poll_seconds)
                    continue
                if due:
                    ok, sent_url = self._heartbeat_once()
                    if ok:
                        last_sent_url = sent_url
                        last_sent_at = time.monotonic()
                    else:
                        if sent_url == "missing_config":
                            print("Firebase sync disabled: Firebase configuration removed.")
                            return
                self._stop_event.wait(self.poll_seconds)
            except Exception as exc:
                print(f"Firebase sync error (retrying in {self.retry_seconds:.0f}s): {exc}")
                self._stop_event.wait(self.retry_seconds)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        with self._state_lock:
            db_url = self._db_url
            device_id = self._device_id
            id_token = self._id_token
        if db_url and device_id and id_token:
            try:
                put_rtdb_json(
                    db_url,
                    f"devices/{device_id}/online",
                    id_token,
                    False,
                    timeout=1.5,
                    urlopen_fn=self.urlopen_fn,
                )
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout)
