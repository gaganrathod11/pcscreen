import ctypes
from ctypes import wintypes
import time

user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.BlockInput.argtypes = [wintypes.BOOL]
user32.BlockInput.restype = wintypes.BOOL

print("Blocking input in 3 seconds...")
time.sleep(3)
success = user32.BlockInput(True)
print(f"BlockInput(True) returned: {success}")
if not success:
    print(f"Error code: {ctypes.get_last_error()}")

# Wait 10 seconds while blocked
print("Input blocked for 10 seconds. Try typing/moving mouse now.")
time.sleep(10)

success2 = user32.BlockInput(False)
print(f"BlockInput(False) returned: {success2}")
print("Input should work again.")