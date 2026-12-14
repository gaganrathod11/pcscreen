package com.pcscreen.app.network

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import com.pcscreen.app.data.FrameHeader
import com.pcscreen.app.data.TunnelUrlHelper
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONObject
import java.util.concurrent.TimeUnit

data class RenderedScreenFrame(
    val fid: Long,
    val image: ImageBitmap,
    val width: Int,
    val height: Int,
)

enum class StreamConnectionState {
    DISCONNECTED,
    CONNECTING,
    CONNECTED,
    ERROR,
}

class ScreenStreamClient(
    private val httpClient: OkHttpClient = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build(),
) {
    private val _connectionState = MutableStateFlow(StreamConnectionState.DISCONNECTED)
    val connectionState: StateFlow<StreamConnectionState> = _connectionState.asStateFlow()

    private val _errorMessage = MutableStateFlow<String?>(null)
    val errorMessage: StateFlow<String?> = _errorMessage.asStateFlow()

    private val _latestFrame = MutableStateFlow<RenderedScreenFrame?>(null)
    val latestFrame: StateFlow<RenderedScreenFrame?> = _latestFrame.asStateFlow()

    private val bitmapLock = Any()
    private var backingBitmap: Bitmap? = null
    private var activeWebSocket: WebSocket? = null
    private var lastAckedFid: Long = -1L

    fun connect(tunnelUrl: String) {
        disconnect()
        _errorMessage.value = null
        _connectionState.value = StreamConnectionState.CONNECTING

        val wsUrl = TunnelUrlHelper.toWebSocketUrl(tunnelUrl, "/ws/screen")
        val request = Request.Builder().url(wsUrl).build()

        activeWebSocket = httpClient.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                _connectionState.value = StreamConnectionState.CONNECTED
                _errorMessage.value = null
                val hello = JSONObject()
                    .put("codec", "jpeg")
                    .put("preset", "auto")
                webSocket.send(hello.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                // Server sends "1" as heartbeat keepalive; ignore per contract.
                if (text == "1") return
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                val raw = bytes.toByteArray()
                val header = FrameHeader.parse(raw) ?: return
                val payloadLen = raw.size - FrameHeader.HEADER_BYTES
                if (payloadLen <= 0) return

                val decoded = BitmapFactory.decodeByteArray(raw, FrameHeader.HEADER_BYTES, payloadLen)
                    ?: return

                val snapshot: Bitmap? = synchronized(bitmapLock) {
                    try {
                        val current = backingBitmap
                        if (current == null ||
                            current.width != header.fullWidth ||
                            current.height != header.fullHeight ||
                            header.isFull
                        ) {
                            if (current == null || current.width != header.fullWidth || current.height != header.fullHeight) {
                                current?.recycle()
                                backingBitmap = Bitmap.createBitmap(
                                    header.fullWidth,
                                    header.fullHeight,
                                    Bitmap.Config.ARGB_8888,
                                )
                            }
                        }
                        val canvasBitmap = backingBitmap ?: return@synchronized null
                        val canvas = Canvas(canvasBitmap)
                        val drawX = if (header.isFull) 0f else header.x.toFloat()
                        val drawY = if (header.isFull) 0f else header.y.toFloat()
                        canvas.drawBitmap(decoded, drawX, drawY, null)
                        canvasBitmap.copy(Bitmap.Config.ARGB_8888, false)
                    } finally {
                        decoded.recycle()
                    }
                }

                if (snapshot != null) {
                    _latestFrame.value = RenderedScreenFrame(
                        fid = header.fid,
                        image = snapshot.asImageBitmap(),
                        width = header.fullWidth,
                        height = header.fullHeight,
                    )
                } else {
                    ackFrame(header.fid)
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                if (_connectionState.value != StreamConnectionState.ERROR) {
                    _connectionState.value = StreamConnectionState.DISCONNECTED
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (_connectionState.value != StreamConnectionState.ERROR) {
                    _connectionState.value = StreamConnectionState.DISCONNECTED
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                _connectionState.value = StreamConnectionState.ERROR
                _errorMessage.value = t.message ?: "Screen WebSocket error"
            }
        })
    }

    fun ackFrame(fid: Long) {
        if (fid == lastAckedFid) return
        lastAckedFid = fid
        val ackJson = JSONObject().put("ack", fid).toString()
        activeWebSocket?.send(ackJson)
    }

    fun disconnect() {
        val ws = activeWebSocket
        activeWebSocket = null
        ws?.close(1000, "Client disconnect")
        lastAckedFid = -1L
        synchronized(bitmapLock) {
            backingBitmap?.recycle()
            backingBitmap = null
        }
        _latestFrame.value = null
        _connectionState.value = StreamConnectionState.DISCONNECTED
    }
}
