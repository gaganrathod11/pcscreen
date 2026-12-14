import json
import os
import sys

import firebase_sync

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(APP_DIR, "config.json")
EXPORT_FILE = os.path.join(APP_DIR, "config.pendrive.json")


def export_pendrive_config(
    config_path: str = CONFIG_FILE,
    export_path: str = EXPORT_FILE,
) -> int:
    """Decrypt config.json in memory and write a plaintext copy for pendrive deployment."""
    data = firebase_sync.load_config_dict(config_path, encrypt_plaintext=False)
    if not data:
        print(f"ERROR: Could not load a valid config from {config_path}.", file=sys.stderr)
        return 1

    firebase_sync.save_config_dict_atomic(export_path, data, encrypt=False)
    print(f"Wrote plaintext config to {export_path}")
    print(
        "PLAINTEXT CONFIG — contains Firebase refresh token, Gemini key, Telegram token. "
        "Copy to pendrive as config.json. Do not leave on this PC after copy. Delete after use."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(export_pendrive_config())
