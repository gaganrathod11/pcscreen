import numpy as np
import sounddevice as sd

print("PCRemote - Audio test v2")
print("-" * 40)

# ---------- PART 1: List all audio devices ----------
print("STEP 1: All audio devices found:")
print("-" * 40)
devices = sd.query_devices()
for i, dev in enumerate(devices):
    print(f"[{i}] {dev['name']}")
    print(f"     inputs: {dev['max_input_channels']} | outputs: {dev['max_output_channels']}")
print("-" * 40)

# ---------- Pick the REAL microphone automatically ----------
# "Stereo Mix" is NOT a microphone - it records what the PC is playing.
# So we search for a device whose name contains "Microphone".
mic_index = None
for i, dev in enumerate(devices):
    name = dev["name"].lower()
    if "microphone" in name and dev["max_input_channels"] > 0:
        mic_index = i
        break

if mic_index is None:
    print("ERROR: No microphone device found. Tell me this.")
    raise SystemExit

mic_name = devices[mic_index]["name"]
FS = int(devices[mic_index]["default_samplerate"])
print(f"Using MICROPHONE: [{mic_index}] {mic_name}")
print(f"Sample rate: {FS}")
print("-" * 40)

out_dev = sd.query_devices(kind="output")
print(f"Using SPEAKERS: {out_dev['name']} (Windows default)")
print("-" * 40)

# ---------- PART 2: Record 3 seconds from the real microphone ----------
SECONDS = 3
input("STEP 2: Press ENTER, then SPEAK for 3 seconds ...")
print("Recording ... SPEAK NOW!")
recording = sd.rec(int(SECONDS * FS), samplerate=FS, channels=1, dtype="float32", device=mic_index)
sd.wait()
print("Recording finished.")

# Loudness check - this tells us if the mic actually captured something
peak = float(np.max(np.abs(recording)))
print(f"Recording loudness: {peak:.3f}  (0 = silence, 1 = very loud)")
if peak < 0.01:
    print("WARNING: Recording is almost SILENT.")
    print("Possible causes: mic muted, or blocked in Windows privacy settings.")
print("-" * 40)

# ---------- PART 3: Play it back through the speakers ----------
input("STEP 3: Press ENTER to play it back through your speakers ...")
print("Playing back ...")
sd.play(recording, FS)
sd.wait()
print("Test finished.")