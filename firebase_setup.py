import getpass
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(APP_DIR, "config.json")


def _load_config(config_path: str = CONFIG_FILE) -> dict:
    try:
        import firebase_sync
        return firebase_sync.load_config_dict(config_path, encrypt_plaintext=False)
    except Exception:
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return {}


def _save_config_atomic(config_data: dict, config_path: str = CONFIG_FILE) -> None:
    try:
        import firebase_sync
        firebase_sync.save_config_dict_atomic(config_path, config_data)
        return
    except Exception:
        pass
    target_dir = os.path.dirname(os.path.abspath(config_path)) or "."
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
            json.dump(config_data, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
        os.replace(tmp_path, config_path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def exchange_agent_password_for_refresh_token(
    api_key: str,
    email: str,
    password: str,
    *,
    urlopen_fn=None,
) -> tuple[str, str]:
    """Authenticate once against Firebase Identity Toolkit and return (refresh_token, local_id)."""
    url = (
        "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
        f"?key={urllib.parse.quote(api_key.strip(), safe='')}"
    )
    payload = json.dumps({
        "email": email.strip(),
        "password": password,
        "returnSecureToken": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urlopen_fn or urllib.request.urlopen
    with opener(req, timeout=15) as resp:
        body = json.loads(resp.read().decode("utf-8", errors="replace"))
    refresh_token = str(body.get("refreshToken") or "").strip()
    local_id = str(body.get("localId") or "").strip()
    if not refresh_token or not local_id:
        raise ValueError("Firebase response missing refreshToken or localId.")
    return refresh_token, local_id


def run_setup(config_path: str = CONFIG_FILE) -> int:
    cfg = _load_config(config_path)
    api_key = str(cfg.get("firebase_web_api_key") or "").strip()
    if not api_key:
        api_key = input("Firebase Web API Key (AIza...): ").strip()
    if not api_key:
        print("ERROR: firebase_web_api_key is required.", file=sys.stderr)
        return 1

    db_url = str(cfg.get("firebase_database_url") or "").strip()
    if not db_url:
        db_url = input("Firebase Realtime Database URL (https://...): ").strip()
    if not db_url:
        print("ERROR: firebase_database_url is required.", file=sys.stderr)
        return 1

    email = input("Agent email [agent@pcscreen.app]: ").strip() or "agent@pcscreen.app"
    password = getpass.getpass(f"Password for {email} (not saved): ")
    if not password:
        print("ERROR: Password cannot be empty.", file=sys.stderr)
        return 1

    try:
        refresh_token, local_id = exchange_agent_password_for_refresh_token(
            api_key, email, password
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        print(f"ERROR: Firebase sign-in failed (HTTP {exc.code}): {detail}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: Firebase sign-in failed: {exc}", file=sys.stderr)
        return 1
    finally:
        password = ""

    cfg["firebase_web_api_key"] = api_key
    cfg["firebase_database_url"] = db_url.rstrip("/")
    cfg["firebase_refresh_token"] = refresh_token
    _save_config_atomic(cfg, config_path)
    print(f"Done. Agent account UID: {local_id} (verify this matches PC_AGENT_UID in Firebase console).")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_setup())
