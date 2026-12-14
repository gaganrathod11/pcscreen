import sys
import os
import threading
import uvicorn

APP_DIR = r"C:\AppLog\System32Cache"
os.makedirs(APP_DIR, exist_ok=True)
os.chdir(APP_DIR)

# ---- HIDDEN MODE FIX: send all text output to a log file ----
log_file = open(os.path.join(APP_DIR, "pcremote_log.txt"), "w", buffering=1)
sys.stdout = log_file
sys.stderr = log_file
print("PCScreen starting - log is working")

from make_cert import ensure_cert
ensure_cert(APP_DIR)

from server import app

def run_server():
    uvicorn.run(app, host="0.0.0.0", port=8000,
                ssl_certfile="cert.pem", ssl_keyfile="key.pem")

def main():
    print("PCScreen background server starting...")
    run_server()

if __name__ == "__main__":
    main()