import io
import wave
import sounddevice as sd

class Mic:
    """Controls the PC microphone: record audio, return WAV bytes."""

    def __init__(self):
        self.device_index = None
        self.device_name = ""

    def find_microphone(self):
        """Find the real microphone. Skips 'Stereo Mix' (not a real mic)."""
        devices = sd.query_devices()
        for i, dev in enumerate(devices):
            name = dev["name"].lower()
            if "microphone" in name and dev["max_input_channels"] > 0:
                self.device_index = i
                self.device_name = devices[i]["name"]
                return True
        return False

    def info(self):
        if self.find_microphone():
            return self.device_name
        return "no microphone found"

    def record(self, seconds=3):
        """Record from the mic. Returns WAV bytes, or an error string."""
        if not self.find_microphone():
            return "ERROR: No microphone found."
        fs = int(sd.query_devices(self.device_index)["default_samplerate"])
        recording = sd.rec(
            int(seconds * fs),
            samplerate=fs,
            channels=1,
            dtype="int16",
            device=self.device_index,
        )
        sd.wait()

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(fs)
            w.writeframes(recording.tobytes())
        return buf.getvalue()

# one shared mic for the whole app
mic = Mic()