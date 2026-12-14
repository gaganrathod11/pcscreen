import numpy as np
import sounddevice as sd

class Speaker:
    """Plays sound through the PC speakers."""

    def info(self):
        try:
            dev = sd.query_devices(kind="output")
            return dev["name"]
        except Exception:
            return "no speaker found"

    def beep(self, freq=880, seconds=1.0, volume=0.9):
        fs = 44100
        points = int(fs * seconds)
        t = np.linspace(0, seconds, points, False)
        tone = np.sin(2 * np.pi * freq * t) * volume
        sd.play(tone, fs)
        sd.wait()
        return f"Beep played: {freq} Hz for {seconds} s, volume {volume}"

    def boom(self, freq=180, seconds=1.5, volume=0.9):
        fs = 44100
        points = int(fs * seconds)
        t = np.linspace(0, seconds, points, False)
        envelope = np.exp(-2.5 * t)  # decays like a drum hit - feels punchy
        tone = np.sin(2 * np.pi * freq * t) * envelope * volume
        sd.play(tone, fs)
        sd.wait()
        return f"Boom played: {freq} Hz bass hit for {seconds} s, volume {volume}"

# one shared speaker for the whole app
speaker = Speaker()