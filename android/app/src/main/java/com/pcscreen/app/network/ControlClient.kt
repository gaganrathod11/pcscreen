package com.pcscreen.app.network

import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import com.pcscreen.app.data.AiHistoryPair
import com.pcscreen.app.data.FilesListing
import com.pcscreen.app.data.ProcessEntry
import com.pcscreen.app.data.TunnelUrlHelper
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

data class CursorState(
    val x: Int = 0,
    val y: Int = 0,
    val hotspotX: Int = 0,
    val hotspotY: Int = 0,
    val width: Int = 0,
    val height: Int = 0,
    val image: ImageBitmap? = null,
)

sealed interface AiServerResult {
    data class SafeExecuted(
        val command: String,
        val reason: String,
        val output: String,
    ) : AiServerResult

    data class WarnApprovalNeeded(
        val command: String,
        val reason: String,
    ) : AiServerResult

    data class ApprovedExecuted(
        val command: String,
        val output: String,
    ) : AiServerResult

    data class ErrorResult(
        val error: String,
        val isRefusal: Boolean,
    ) : AiServerResult
}

data class ProcessKillResult(
    val success: Boolean,
    val pid: Int?,
    val message: String,
)

sealed interface ControlEvent {
    data class TerminalOutput(val output: String) : ControlEvent
    data class FilesReceived(val listing: FilesListing) : ControlEvent
    data class ProcessesReceived(val processes: List<ProcessEntry>?, val error: String?) : ControlEvent
    data class ProcessKilled(val result: ProcessKillResult) : ControlEvent
    data class AiResultReceived(val result: AiServerResult) : ControlEvent
    data class PopupError(val message: String) : ControlEvent
    data object Reconnected : ControlEvent
}

class ControlClient(
    private val httpClient: OkHttpClient = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build(),
) {
    private val _connected = MutableStateFlow(false)
    val connected: StateFlow<Boolean> = _connected.asStateFlow()

    private val _pcScreenSize = MutableStateFlow(1920 to 1080)
    val pcScreenSize: StateFlow<Pair<Int, Int>> = _pcScreenSize.asStateFlow()

    private val _screenPoweredOff = MutableStateFlow(false)
    val screenPoweredOff: StateFlow<Boolean> = _screenPoweredOff.asStateFlow()

    private val _terminalCwd = MutableStateFlow("C:\\")
    val terminalCwd: StateFlow<String> = _terminalCwd.asStateFlow()

    private val _cursorState = MutableStateFlow(CursorState())
    val cursorState: StateFlow<CursorState> = _cursorState.asStateFlow()

    private val _events = MutableSharedFlow<ControlEvent>(extraBufferCapacity = 64)
    val events: SharedFlow<ControlEvent> = _events.asSharedFlow()

    private var activeWebSocket: WebSocket? = null

    fun connect(tunnelUrl: String) {
        disconnect()
        val wsUrl = TunnelUrlHelper.toWebSocketUrl(tunnelUrl, "/ws/control")
        val request = Request.Builder().url(wsUrl).build()

        activeWebSocket = httpClient.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                _connected.value = true
                _events.tryEmit(ControlEvent.Reconnected)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleIncomingJson(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                _connected.value = false
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                _connected.value = false
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                _connected.value = false
            }
        })
    }

    private fun handleIncomingJson(text: String) {
        val obj = runCatching { JSONObject(text) }.getOrNull() ?: return

        if (obj.has("sw") && obj.has("sh")) {
            val w = obj.optInt("sw", 1920).coerceAtLeast(1)
            val h = obj.optInt("sh", 1080).coerceAtLeast(1)
            _pcScreenSize.value = w to h
        }
        if (obj.has("screen_powered_off")) {
            _screenPoweredOff.value = obj.optBoolean("screen_powered_off", false)
        }
        if (obj.has("terminal_cwd")) {
            _terminalCwd.value = obj.optString("terminal_cwd", "C:\\")
        }
        if (obj.has("cx") && obj.has("cy")) {
            _cursorState.value = _cursorState.value.copy(
                x = obj.optInt("cx"),
                y = obj.optInt("cy"),
            )
        }
        if (obj.has("cursor_img")) {
            val b64 = obj.optString("cursor_img")
            val hx = obj.optInt("hx")
            val hy = obj.optInt("hy")
            val cw = obj.optInt("cw")
            val ch = obj.optInt("ch")
            val img = decodeCursorPng(b64)
            if (img != null) {
                _cursorState.value = _cursorState.value.copy(
                    hotspotX = hx,
                    hotspotY = hy,
                    width = cw,
                    height = ch,
                    image = img,
                )
            }
        }
        if (obj.has("terminal_out")) {
            _events.tryEmit(ControlEvent.TerminalOutput(obj.optString("terminal_out")))
        }
        if (obj.has("popup_error")) {
            _events.tryEmit(ControlEvent.PopupError(obj.optString("popup_error")))
        }
        if (obj.has("files")) {
            val filesObj = obj.optJSONObject("files")
            if (filesObj != null) {
                val listing = parseFilesListing(filesObj)
                _events.tryEmit(ControlEvent.FilesReceived(listing))
            }
        }
        if (obj.has("processes")) {
            val arr = obj.optJSONArray("processes")
            if (arr != null) {
                val parsed = parseProcesses(arr)
                _events.tryEmit(ControlEvent.ProcessesReceived(parsed, null))
            } else {
                val errObj = obj.optJSONObject("processes")
                val err = errObj?.optString("error") ?: "Failed to load processes"
                _events.tryEmit(ControlEvent.ProcessesReceived(null, err))
            }
        }
        if (obj.has("process_result")) {
            val resObj = obj.optJSONObject("process_result")
            if (resObj != null) {
                val pidVal = if (resObj.isNull("pid")) null else resObj.optInt("pid")
                _events.tryEmit(
                    ControlEvent.ProcessKilled(
                        ProcessKillResult(
                            success = resObj.optBoolean("success", false),
                            pid = pidVal,
                            message = resObj.optString("message"),
                        )
                    )
                )
            }
        }
        if (obj.has("ai_result")) {
            val aiObj = obj.optJSONObject("ai_result")
            if (aiObj != null) {
                _events.tryEmit(ControlEvent.AiResultReceived(parseAiResult(aiObj)))
            }
        }
    }

    private fun decodeCursorPng(b64: String): ImageBitmap? {
        if (b64.isBlank()) return null
        return runCatching {
            val bytes = Base64.decode(b64, Base64.DEFAULT)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
        }.getOrNull()
    }

    private fun send(json: JSONObject): Boolean {
        return activeWebSocket?.send(json.toString()) == true
    }

    fun moveRelative(dx: Float, dy: Float) {
        send(JSONObject().put("action", "move_relative").put("dx", dx.toDouble()).put("dy", dy.toDouble()))
    }

    fun moveAbsolute(nx: Float, ny: Float) {
        send(JSONObject().put("action", "move_absolute").put("nx", nx.toDouble()).put("ny", ny.toDouble()))
    }

    fun clickAt(nx: Float, ny: Float) {
        send(JSONObject().put("action", "click_at").put("nx", nx.toDouble()).put("ny", ny.toDouble()))
    }

    fun rightClickAt(nx: Float, ny: Float) {
        send(JSONObject().put("action", "right_click_at").put("nx", nx.toDouble()).put("ny", ny.toDouble()))
    }

    fun dblClickAt(nx: Float, ny: Float) {
        send(JSONObject().put("action", "dblclick_at").put("nx", nx.toDouble()).put("ny", ny.toDouble()))
    }

    fun click() {
        send(JSONObject().put("action", "click"))
    }

    fun doubleClick() {
        send(JSONObject().put("action", "doubleclick"))
    }

    fun rightClick() {
        send(JSONObject().put("action", "right_click"))
    }

    fun middleClick() {
        send(JSONObject().put("action", "middle_click"))
    }

    fun scroll(amount: Int) {
        send(JSONObject().put("action", "scroll").put("amount", amount))
    }

    fun mouseDown() {
        send(JSONObject().put("action", "mouse_down"))
    }

    fun mouseUp() {
        send(JSONObject().put("action", "mouse_up"))
    }

    fun typeText(text: String) {
        if (text.isNotEmpty()) {
            send(JSONObject().put("action", "type").put("text", text))
        }
    }

    fun pressKey(key: String) {
        if (key.isNotBlank()) {
            send(JSONObject().put("action", "key").put("key", key))
        }
    }

    fun keyDown(key: String) {
        if (key.isNotBlank()) {
            send(JSONObject().put("action", "key_down").put("key", key))
        }
    }

    fun keyUp(key: String) {
        if (key.isNotBlank()) {
            send(JSONObject().put("action", "key_up").put("key", key))
        }
    }

    fun hotkey(keys: List<String>) {
        if (keys.isNotEmpty()) {
            send(JSONObject().put("action", "hotkey").put("keys", JSONArray(keys)))
        }
    }

    fun screenOff() {
        send(JSONObject().put("action", "screen_off"))
    }

    fun screenOn() {
        send(JSONObject().put("action", "screen_on"))
    }

    fun disableInput() {
        send(JSONObject().put("action", "disable_input"))
    }

    fun enableInput() {
        send(JSONObject().put("action", "enable_input"))
    }

    fun sendPopup(text: String) {
        if (text.isNotBlank()) {
            send(JSONObject().put("action", "popup").put("text", text))
        }
    }

    fun runTerminal(pin: String, cmd: String, fullscreenCmd: Boolean = true) {
        send(
            JSONObject()
                .put("action", "terminal")
                .put("pin", pin)
                .put("cmd", cmd)
                .put("fullscreen_cmd", fullscreenCmd)
        )
    }

    fun listFiles(pin: String, path: String) {
        send(
            JSONObject()
                .put("action", "list_files")
                .put("pin", pin)
                .put("path", path)
        )
    }

    fun openFileOnPc(pin: String, path: String) {
        send(
            JSONObject()
                .put("action", "open_file_on_pc")
                .put("pin", pin)
                .put("path", path)
        )
    }

    fun listProcesses(pin: String) {
        send(JSONObject().put("action", "list_processes").put("pin", pin))
    }

    fun killProcess(pin: String, pid: Int) {
        send(JSONObject().put("action", "kill_process").put("pin", pin).put("pid", pid))
    }

    fun aiCommand(pin: String, text: String, history: List<AiHistoryPair>) {
        send(buildAiCommandJson(pin, text, history))
    }

    fun aiCommandExecute(pin: String, command: String) {
        send(buildAiExecuteJson(pin, command))
    }

    fun disconnect() {
        val ws = activeWebSocket
        activeWebSocket = null
        ws?.close(1000, "Client disconnect")
        _connected.value = false
    }

    companion object {
        fun buildAiCommandJson(pin: String, text: String, history: List<AiHistoryPair>): JSONObject {
            val histArray = JSONArray()
            for (pair in history) {
                histArray.put(
                    JSONObject()
                        .put("request", pair.request)
                        .put("command", pair.command)
                )
            }
            return JSONObject()
                .put("action", "ai_command")
                .put("pin", pin)
                .put("text", text)
                .put("history", histArray)
        }

        fun buildAiExecuteJson(pin: String, command: String): JSONObject {
            return JSONObject()
                .put("action", "ai_command_execute")
                .put("pin", pin)
                .put("command", command)
        }

        fun parseFilesListing(filesObj: JSONObject): FilesListing {
            if (filesObj.has("error")) {
                return FilesListing(error = filesObj.optString("error", "Error listing files"))
            }
            val foldersArr = filesObj.optJSONArray("folders") ?: JSONArray()
            val filesArr = filesObj.optJSONArray("files") ?: JSONArray()
            val folders = List(foldersArr.length()) { idx -> foldersArr.optString(idx) }
            val files = List(filesArr.length()) { idx -> filesArr.optString(idx) }
            val path = filesObj.optString("path", "C:\\")
            return FilesListing(path = path, folders = folders, files = files, error = null)
        }

        fun parseProcesses(arr: JSONArray): List<ProcessEntry> {
            return List(arr.length()) { idx ->
                val item = arr.optJSONObject(idx) ?: JSONObject()
                ProcessEntry(
                    pid = item.optInt("pid"),
                    name = item.optString("name"),
                    memoryMb = if (item.isNull("memory_mb")) null else item.optDouble("memory_mb"),
                    cpuPercent = if (item.isNull("cpu_percent")) null else item.optDouble("cpu_percent"),
                    protectedProcess = item.optBoolean("protected", false),
                )
            }
        }

        fun parseAiResult(aiObj: JSONObject): AiServerResult {
            if (aiObj.has("error")) {
                val err = aiObj.optString("error", "Unknown error")
                val isRefusal = err.trimStart().startsWith("REFUSE:", ignoreCase = true)
                return AiServerResult.ErrorResult(err, isRefusal)
            }
            if (aiObj.optBoolean("executed", false)) {
                return AiServerResult.ApprovedExecuted(
                    command = aiObj.optString("command"),
                    output = aiObj.optString("output"),
                )
            }
            val risk = aiObj.optString("risk", "safe")
            return if (risk == "warn") {
                AiServerResult.WarnApprovalNeeded(
                    command = aiObj.optString("command"),
                    reason = aiObj.optString("reason", "Requires approval"),
                )
            } else {
                AiServerResult.SafeExecuted(
                    command = aiObj.optString("command"),
                    reason = aiObj.optString("reason"),
                    output = aiObj.optString("output"),
                )
            }
        }
    }
}
