package com.pcscreen.app.ui.viewer

import android.app.Application
import android.widget.Toast
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.pcscreen.app.data.AiHistoryPair
import com.pcscreen.app.data.AiLogEntry
import com.pcscreen.app.data.FilesListing
import com.pcscreen.app.data.ProcessEntry
import com.pcscreen.app.data.TerminalEntry
import com.pcscreen.app.data.WarnResolution
import com.pcscreen.app.network.AiServerResult
import com.pcscreen.app.network.ControlClient
import com.pcscreen.app.network.ControlEvent
import com.pcscreen.app.network.CursorState
import com.pcscreen.app.network.FileDownloader
import com.pcscreen.app.network.RenderedScreenFrame
import com.pcscreen.app.network.ScreenStreamClient
import com.pcscreen.app.network.StreamConnectionState
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicLong

enum class ViewerToolSheet {
    NONE,
    KEYBOARD,
    POPUP,
    CMD,
    FILES,
    PROCESSES,
    AI_CMD,
}

enum class PointerMode {
    TRACKPAD,
    DIRECT_TOUCH,
    ZOOM_PAN,
}

class ViewerSessionViewModel(app: Application) : AndroidViewModel(app) {

    private val screenClient = ScreenStreamClient()
    private val controlClient = ControlClient()
    private val seq = AtomicLong(1L)

    val streamState: StateFlow<StreamConnectionState> = screenClient.connectionState
    val streamError: StateFlow<String?> = screenClient.errorMessage
    val latestFrame: StateFlow<RenderedScreenFrame?> = screenClient.latestFrame

    val controlConnected: StateFlow<Boolean> = controlClient.connected
    val pcScreenSize: StateFlow<Pair<Int, Int>> = controlClient.pcScreenSize
    val screenPoweredOff: StateFlow<Boolean> = controlClient.screenPoweredOff
    val terminalCwd: StateFlow<String> = controlClient.terminalCwd
    val cursorState: StateFlow<CursorState> = controlClient.cursorState

    private val _activeSheet = MutableStateFlow(ViewerToolSheet.NONE)
    val activeSheet: StateFlow<ViewerToolSheet> = _activeSheet.asStateFlow()

    private val _pendingPinSheet = MutableStateFlow<ViewerToolSheet?>(null)
    val pendingPinSheet: StateFlow<ViewerToolSheet?> = _pendingPinSheet.asStateFlow()

    private val _sessionPin = MutableStateFlow<String?>(null)
    val sessionPin: StateFlow<String?> = _sessionPin.asStateFlow()

    private val _inputLocked = MutableStateFlow(false)
    val inputLocked: StateFlow<Boolean> = _inputLocked.asStateFlow()

    private val _mouseDragging = MutableStateFlow(false)
    val mouseDragging: StateFlow<Boolean> = _mouseDragging.asStateFlow()

    private val _terminalLogs = MutableStateFlow<List<TerminalEntry>>(emptyList())
    val terminalLogs: StateFlow<List<TerminalEntry>> = _terminalLogs.asStateFlow()
    private var lastTerminalCommand: String = ""

    private val _filesListing = MutableStateFlow(FilesListing())
    val filesListing: StateFlow<FilesListing> = _filesListing.asStateFlow()
    private val _filesLoading = MutableStateFlow(false)
    val filesLoading: StateFlow<Boolean> = _filesLoading.asStateFlow()

    private val _processes = MutableStateFlow<List<ProcessEntry>>(emptyList())
    val processes: StateFlow<List<ProcessEntry>> = _processes.asStateFlow()
    private val _processesError = MutableStateFlow<String?>(null)
    val processesError: StateFlow<String?> = _processesError.asStateFlow()
    private val _processesStatus = MutableStateFlow<String?>(null)
    val processesStatus: StateFlow<String?> = _processesStatus.asStateFlow()
    private val _processesLoading = MutableStateFlow(false)
    val processesLoading: StateFlow<Boolean> = _processesLoading.asStateFlow()

    private val _aiLogs = MutableStateFlow<List<AiLogEntry>>(emptyList())
    val aiLogs: StateFlow<List<AiLogEntry>> = _aiLogs.asStateFlow()
    private val _aiInFlight = MutableStateFlow(false)
    val aiInFlight: StateFlow<Boolean> = _aiInFlight.asStateFlow()
    private val aiHistory = mutableListOf<AiHistoryPair>()
    private var pendingAiRequest: String = ""
    private var pendingAiWarnEntryId: Long? = null

    private var currentTunnelUrl: String = ""

    init {
        viewModelScope.launch {
            controlClient.events.collect { event ->
                when (event) {
                    is ControlEvent.Reconnected -> {
                        clearAiSession()
                    }
                    is ControlEvent.PopupError -> {
                        Toast.makeText(getApplication(), event.message, Toast.LENGTH_LONG).show()
                    }
                    is ControlEvent.TerminalOutput -> {
                        val isAuthErr = event.output.contains("Access Denied", ignoreCase = true)
                        if (isAuthErr) _sessionPin.value = null
                        _terminalLogs.value = _terminalLogs.value + TerminalEntry(
                            id = seq.getAndIncrement(),
                            command = lastTerminalCommand,
                            output = event.output,
                            isError = isAuthErr,
                        )
                    }
                    is ControlEvent.FilesReceived -> {
                        _filesLoading.value = false
                        if (event.listing.error?.contains("Access Denied", ignoreCase = true) == true) {
                            _sessionPin.value = null
                        }
                        _filesListing.value = event.listing
                    }
                    is ControlEvent.ProcessesReceived -> {
                        _processesLoading.value = false
                        if (event.error?.contains("Access Denied", ignoreCase = true) == true) {
                            _sessionPin.value = null
                        }
                        _processesError.value = event.error
                        if (event.processes != null) {
                            _processes.value = event.processes
                        }
                    }
                    is ControlEvent.ProcessKilled -> {
                        _processesStatus.value = event.result.message
                        if (event.result.success) {
                            refreshProcesses()
                        }
                    }
                    is ControlEvent.AiResultReceived -> {
                        handleAiServerResult(event.result)
                    }
                }
            }
        }
    }

    fun startSession(tunnelUrl: String) {
        if (tunnelUrl.isBlank()) return
        if (currentTunnelUrl == tunnelUrl && streamState.value == StreamConnectionState.CONNECTED) {
            return
        }
        currentTunnelUrl = tunnelUrl
        screenClient.connect(tunnelUrl)
        controlClient.connect(tunnelUrl)
    }

    fun reconnect() {
        if (currentTunnelUrl.isNotBlank()) {
            screenClient.connect(currentTunnelUrl)
            controlClient.connect(currentTunnelUrl)
        }
    }

    fun ackFrame(fid: Long) {
        screenClient.ackFrame(fid)
    }

    fun openTool(sheet: ViewerToolSheet) {
        val requiresPin = sheet in setOf(
            ViewerToolSheet.CMD,
            ViewerToolSheet.FILES,
            ViewerToolSheet.PROCESSES,
            ViewerToolSheet.AI_CMD,
        )
        if (!requiresPin) {
            _activeSheet.value = sheet
            return
        }
        val pin = _sessionPin.value
        if (pin.isNullOrBlank()) {
            _pendingPinSheet.value = sheet
        } else {
            activateProtectedSheet(sheet, pin)
        }
    }

    fun submitPin(pin: String) {
        val clean = pin.trim()
        val target = _pendingPinSheet.value
        _pendingPinSheet.value = null
        if (clean.isEmpty() || target == null) return
        _sessionPin.value = clean
        activateProtectedSheet(target, clean)
    }

    fun dismissPinPrompt() {
        _pendingPinSheet.value = null
    }

    private fun activateProtectedSheet(sheet: ViewerToolSheet, pin: String) {
        _activeSheet.value = sheet
        when (sheet) {
            ViewerToolSheet.FILES -> {
                _filesLoading.value = true
                controlClient.listFiles(pin, _filesListing.value.path.ifBlank { "C:\\" })
            }
            ViewerToolSheet.PROCESSES -> {
                _processesLoading.value = true
                controlClient.listProcesses(pin)
            }
            else -> Unit
        }
    }

    fun closeSheet() {
        if (_activeSheet.value == ViewerToolSheet.AI_CMD) {
            clearAiSession()
        }
        _activeSheet.value = ViewerToolSheet.NONE
    }

    // Pointer / Mouse
    fun moveRelative(dx: Float, dy: Float) = controlClient.moveRelative(dx, dy)
    fun clickAt(nx: Float, ny: Float) = controlClient.clickAt(nx, ny)
    fun dblClickAt(nx: Float, ny: Float) = controlClient.dblClickAt(nx, ny)
    fun rightClickAt(nx: Float, ny: Float) = controlClient.rightClickAt(nx, ny)
    fun click() = controlClient.click()
    fun doubleClick() = controlClient.doubleClick()
    fun rightClick() = controlClient.rightClick()
    fun middleClick() = controlClient.middleClick()
    fun scroll(amount: Int) = controlClient.scroll(amount)

    fun toggleMouseDrag() {
        val next = !_mouseDragging.value
        _mouseDragging.value = next
        if (next) controlClient.mouseDown() else controlClient.mouseUp()
    }

    // Keyboard
    fun typeText(text: String) = controlClient.typeText(text)
    fun pressKey(key: String) = controlClient.pressKey(key)
    fun hotkey(keys: List<String>) = controlClient.hotkey(keys)

    // Power / Lock / Popup
    fun toggleScreenPower() {
        if (screenPoweredOff.value) controlClient.screenOn() else controlClient.screenOff()
    }

    fun toggleInputLock() {
        val next = !_inputLocked.value
        _inputLocked.value = next
        if (next) controlClient.disableInput() else controlClient.enableInput()
    }

    fun sendPopup(text: String) {
        controlClient.sendPopup(text)
        _activeSheet.value = ViewerToolSheet.NONE
    }

    // Terminal
    fun runTerminalCommand(cmd: String) {
        val pin = _sessionPin.value ?: return
        val clean = cmd.trim()
        if (clean.isEmpty()) return
        lastTerminalCommand = clean
        controlClient.runTerminal(pin, clean, fullscreenCmd = true)
    }

    fun clearTerminal() {
        _terminalLogs.value = emptyList()
    }

    // Files
    fun browsePath(path: String) {
        val pin = _sessionPin.value ?: return
        _filesLoading.value = true
        controlClient.listFiles(pin, path)
    }

    fun navigateUpDirectory() {
        val cur = _filesListing.value.path.trimEnd('\\')
        if (cur.length <= 2 && cur.endsWith(":")) return
        val idx = cur.lastIndexOf('\\')
        val parent = if (idx <= 2) cur.substring(0, 2) + "\\" else cur.substring(0, idx)
        browsePath(parent)
    }

    fun openFileOnPc(remotePath: String) {
        val pin = _sessionPin.value ?: return
        controlClient.openFileOnPc(pin, remotePath)
        Toast.makeText(getApplication(), "Opening on PC...", Toast.LENGTH_SHORT).show()
    }

    fun downloadRemoteItem(remotePath: String, name: String, isFolderZip: Boolean) {
        if (currentTunnelUrl.isBlank()) return
        FileDownloader.enqueueDownload(
            context = getApplication(),
            tunnelUrl = currentTunnelUrl,
            remotePath = remotePath,
            displayFileName = name,
            isFolderZip = isFolderZip,
        ).onSuccess {
            Toast.makeText(getApplication(), "Download started: $name", Toast.LENGTH_SHORT).show()
        }.onFailure { err ->
            Toast.makeText(getApplication(), "Download failed: ${err.message}", Toast.LENGTH_LONG).show()
        }
    }

    // Processes
    fun refreshProcesses() {
        val pin = _sessionPin.value ?: return
        _processesLoading.value = true
        controlClient.listProcesses(pin)
    }

    fun killProcess(pid: Int) {
        val pin = _sessionPin.value ?: return
        controlClient.killProcess(pin, pid)
    }

    // AI CMD
    fun submitAiRequest(requestText: String) {
        val pin = _sessionPin.value ?: run {
            _pendingPinSheet.value = ViewerToolSheet.AI_CMD
            return
        }
        val clean = requestText.trim()
        if (clean.isEmpty() || _aiInFlight.value) return
        pendingAiRequest = clean
        pendingAiWarnEntryId = null
        _aiInFlight.value = true
        _aiLogs.value = _aiLogs.value + AiLogEntry.Status(seq.getAndIncrement(), "> $clean\nthinking...")
        controlClient.aiCommand(pin, clean, aiHistory.toList())
    }

    fun approveWarnCommand(entryId: Long, command: String) {
        val pin = _sessionPin.value ?: return
        if (_aiInFlight.value) return
        pendingAiWarnEntryId = entryId
        _aiInFlight.value = true
        controlClient.aiCommandExecute(pin, command)
    }

    fun cancelWarnCommand(entryId: Long) {
        _aiLogs.value = _aiLogs.value.map { entry ->
            if (entry is AiLogEntry.WarnPending && entry.id == entryId) {
                entry.copy(resolvedState = WarnResolution.CANCELLED)
            } else {
                entry
            }
        } + AiLogEntry.Status(seq.getAndIncrement(), "cancelled")
    }

    fun clearAiSession() {
        aiHistory.clear()
        _aiLogs.value = emptyList()
        _aiInFlight.value = false
        pendingAiRequest = ""
        pendingAiWarnEntryId = null
    }

    private fun handleAiServerResult(result: AiServerResult) {
        _aiInFlight.value = false
        val withoutThinking = _aiLogs.value.filterNot {
            it is AiLogEntry.Status && it.message.endsWith("thinking...")
        }
        when (result) {
            is AiServerResult.ErrorResult -> {
                if (result.error.contains("Access Denied", ignoreCase = true)) {
                    _sessionPin.value = null
                }
                _aiLogs.value = withoutThinking + AiLogEntry.ErrorEntry(
                    id = seq.getAndIncrement(),
                    request = pendingAiRequest,
                    message = result.error,
                    isRefusal = result.isRefusal,
                )
            }
            is AiServerResult.SafeExecuted -> {
                if (pendingAiRequest.isNotBlank() && result.command.isNotBlank()) {
                    aiHistory += AiHistoryPair(pendingAiRequest, result.command)
                }
                _aiLogs.value = withoutThinking + AiLogEntry.SafeExecuted(
                    id = seq.getAndIncrement(),
                    request = pendingAiRequest,
                    command = result.command,
                    output = result.output.ifBlank { "(no output)" },
                )
            }
            is AiServerResult.WarnApprovalNeeded -> {
                _aiLogs.value = withoutThinking + AiLogEntry.WarnPending(
                    id = seq.getAndIncrement(),
                    request = pendingAiRequest,
                    command = result.command,
                    reason = result.reason,
                )
            }
            is AiServerResult.ApprovedExecuted -> {
                val warnId = pendingAiWarnEntryId
                var approvedRequest = pendingAiRequest
                val updated = withoutThinking.map { entry ->
                    if (entry is AiLogEntry.WarnPending && entry.id == warnId) {
                        approvedRequest = entry.request
                        entry.copy(
                            resolvedState = WarnResolution.EXECUTED,
                            output = result.output.ifBlank { "(no output)" },
                        )
                    } else {
                        entry
                    }
                }
                if (approvedRequest.isNotBlank() && result.command.isNotBlank()) {
                    aiHistory += AiHistoryPair(approvedRequest, result.command)
                }
                _aiLogs.value = updated
            }
        }
    }

    override fun onCleared() {
        super.onCleared()
        screenClient.disconnect()
        controlClient.disconnect()
    }
}
