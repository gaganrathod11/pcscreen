import asyncio
import cv2
import dxcam
import av
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack, RTCRtpSender
import uvicorn

app = FastAPI()

# Setup DXGI Capture (GPU-accelerated)
camera = dxcam.create(output_color="BGR")

class ScreenTrack(VideoStreamTrack):
    def __init__(self):
        super().__init__()

    async def recv(self):
        pts, time_base = await self.next_timestamp()
        
        frame = camera.grab()
        while frame is None:
            frame = camera.grab()
            await asyncio.sleep(0.001)

        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        
        video_frame = av.VideoFrame.from_ndarray(frame_rgb, format="rgb24")
        video_frame.pts = pts
        video_frame.time_base = time_base
        
        return video_frame

pcs = set()

@app.get("/")
async def index():
    content = """
    <html>
        <head>
            <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
            <title>WebRTC Test</title>
        </head>
        <body style="background:#000; color:#fff; margin:0; overflow:hidden; display:flex; flex-direction:column; justify-content:center; align-items:center; height:100vh;">
            <video id="video" autoplay playsinline muted style="width:100vw; height:80vh; object-fit:contain; background:#111;"></video>
            <button id="startBtn" style="padding:20px; font-size:20px; margin-top:20px; background:#6366f1; color:white; border:none; border-radius:10px;">TAP TO CONNECT</button>
            
            <script>
                const pc = new RTCPeerConnection();
                const video = document.getElementById('video');
                const startBtn = document.getElementById('startBtn');

                pc.ontrack = (event) => {
                    video.srcObject = event.streams[0];
                    video.play().catch(e => console.log("Play failed:", e));
                };

                async function start() {
                    startBtn.style.display = 'none'; 
                    
                    pc.addTransceiver('video', { direction: 'recvonly' });
                    
                    const offer = await pc.createOffer();
                    await pc.setLocalDescription(offer);
                    
                    const response = await fetch('/offer', {
                        body: JSON.stringify(pc.localDescription),
                        headers: { 'Content-Type': 'application/json' },
                        method: 'POST'
                    });
                    
                    const answer = await response.json();
                    await pc.setRemoteDescription(answer);
                }
                
                startBtn.addEventListener('click', start);
            </script>
        </body>
    </html>
    """
    return HTMLResponse(content)

@app.post("/offer")
async def offer(params: dict):
    offer = RTCSessionDescription(sdp=params["sdp"], type=params["type"])
    pc = RTCPeerConnection()
    pcs.add(pc)
    
    video_track = ScreenTrack()
    transceiver = pc.addTransceiver(video_track, direction="sendonly")
    
    # Force H.264 Codec
    capabilities = RTCRtpSender.getCapabilities("video")
    h264_codecs = [c for c in capabilities.codecs if c.mimeType == "video/H264"]
    if h264_codecs:
        transceiver.setCodecPreferences(h264_codecs)
    
    @pc.on("connectionstatechange")
    async def on_connectionstatechange():
        if pc.connectionState == "failed":
            await pc.close()
            pcs.discard(pc)

    await pc.setRemoteDescription(offer)
    answer = await pc.createAnswer()
    await pc.setLocalDescription(answer)
    
    return {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type}

@app.on_event("shutdown")
async def on_shutdown():
    coros = [pc.close() for pc in pcs]
    await asyncio.gather(*coros)
    pcs.clear()

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000, ssl_certfile="cert.pem", ssl_keyfile="key.pem")