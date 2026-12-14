import threading
import cv2

class Camera:
    def __init__(self):
        self.capture = None
        self.device_index = 0
        self._lock = threading.Lock()

    @property
    def is_on(self):
        return self.capture is not None and self.capture.isOpened()

    def start(self):
        try:
            with self._lock:
                if self.is_on:
                    return "Camera is already on."
                cap = cv2.VideoCapture(self.device_index, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    return "ERROR: Could not open camera."
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 480)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 360)
                try:
                    # FIX: was cv2.CAP_PROP_MJPG (doesn't exist -> crashed the whole camera)
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                except Exception:
                    pass  # camera just uses its default codec
                for _ in range(5):
                    cap.read()
                self.capture = cap
                return "Camera started."
        except Exception as e:
            return "ERROR: " + str(e)

    def stop(self):
        with self._lock:
            if not self.is_on:
                return "Camera is already off."
            cap, self.capture = self.capture, None
            cap.release()
            return "Camera stopped."

    def read(self):
        with self._lock:   # serializes read vs release -> no OpenCV crash
            if self.capture is None:
                return False, None
            return self.capture.read()

    def snapshot(self):
        """Grabs a FRESH frame. Uses the running stream camera if on,
        otherwise opens the camera temporarily at high resolution."""
        with self._lock:
            if self.capture is not None:
                ok, frame = self.capture.read()
                if not ok:
                    return None
                return self._encode(frame)
            # camera is off -> temporary high-res grab
            cap = cv2.VideoCapture(self.device_index, cv2.CAP_DSHOW)
            if not cap.isOpened():
                return None
            try:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                for _ in range(6):
                    cap.read()
                ok, frame = cap.read()
                if not ok:
                    return None
                return self._encode(frame)
            finally:
                cap.release()

    def _encode(self, frame):
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
        return buf.tobytes() if ok else None

camera = Camera()