import cv2

print("PCRemote - Camera detection test")
print("-" * 40)

camera = None
used_index = None

# Try camera 0, 1, 2 - use the first one that actually works
for index in range(3):
    print(f"Trying camera index {index} ...")
    cam = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if cam.isOpened():
        ok, frame = cam.read()
        if ok:
            camera = cam
            used_index = index
            break
    cam.release()

if camera is None:
    print("ERROR: No working webcam found.")
    print(" - Check Windows Settings > Privacy > Camera (allow desktop apps).")
    print(" - Close other apps using the camera.")
else:
    width = int(camera.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(camera.get(cv2.CAP_PROP_FRAME_HEIGHT))
    print(f"Webcam detected at index {used_index}, resolution: {width}x{height}")
    print("Press Q in the video window to close.")

    while True:
        success, frame = camera.read()
        if not success:
            print("Could not read frame from webcam.")
            break
        cv2.imshow("PCRemote - Camera Test", frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    camera.release()
    cv2.destroyAllWindows()
    print("Camera released. Test finished.")