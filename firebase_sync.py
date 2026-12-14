import json
import os
import platform
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def _load_json_dict(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return {}


def _save_json_dict_atomic(path: str, data: dict) -> None:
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
