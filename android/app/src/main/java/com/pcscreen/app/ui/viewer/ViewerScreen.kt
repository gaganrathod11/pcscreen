package com.pcscreen.app.ui.viewer

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pcscreen.app.network.StreamConnectionState
import com.pcscreen.app.ui.theme.TerminalColors
import kotlin.math.min
import kotlin.math.roundToInt

@Composable
fun ViewerScreen(
    deviceName: String,
    tunnelUrl: String,
    viewModel: ViewerSessionViewModel,
    onBack: () -> Unit,
) {
    LaunchedEffect(tunnelUrl) {
        viewModel.startSession(tunnelUrl)
    }

    val streamState by viewModel.streamState.collectAsState()
    val streamError by viewModel.streamError.collectAsState()
    val latestFrame by viewModel.latestFrame.collectAsState()
    val controlConnected by viewModel.controlConnected.collectAsState()
    val pcScreenSize by viewModel.pcScreenSize.collectAsState()
    val screenPoweredOff by viewModel.screenPoweredOff.collectAsState()
    val cursorState by viewModel.cursorState.collectAsState()

    val activeSheet by viewModel.activeSheet.collectAsState()
    val pendingPinSheet by viewModel.pendingPinSheet.collectAsState()
    val inputLocked by viewModel.inputLocked.collectAsState()
    val mouseDragging by viewModel.mouseDragging.collectAsState()

    val terminalCwd by viewModel.terminalCwd.collectAsState()
    val terminalLogs by viewModel.terminalLogs.collectAsState()
    val filesListing by viewModel.filesListing.collectAsState()
    val filesLoading by viewModel.filesLoading.collectAsState()
    val processes by viewModel.processes.collectAsState()
    val processesError by viewModel.processesError.collectAsState()
    val processesStatus by viewModel.processesStatus.collectAsState()
    val processesLoading by viewModel.processesLoading.collectAsState()
    val aiLogs by viewModel.aiLogs.collectAsState()
    val aiInFlight by viewModel.aiInFlight.collectAsState()

    var pointerMode by remember { mutableStateOf(PointerMode.TRACKPAD) }
    var zoomScale by remember { mutableFloatStateOf(1f) }
    var panOffset by remember { mutableStateOf(Offset.Zero) }
    var canvasSize by remember { mutableStateOf(IntSize.Zero) }

    // Mandatory post-render ack (Contract v1.0): send {"ack": fid} only once frame is rendered
    LaunchedEffect(latestFrame?.fid) {
        val fid = latestFrame?.fid ?: return@LaunchedEffect
        viewModel.ackFrame(fid)
    }

    Scaffold(
        containerColor = TerminalColors.Bg,
        topBar = {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(TerminalColors.Surface)
                    .padding(horizontal = 6.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back", tint = TerminalColors.Accent)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = deviceName,
                        color = TerminalColors.TextPrimary,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        fontSize = 14.sp,
                    )
                    val statusText = buildString {
                        append(streamState.name)
                        append(if (controlConnected) " • CTRL OK" else " • CTRL ...")
                        if (screenPoweredOff) append(" • SCREEN OFF")
                    }
                    Text(
                        text = statusText,
                        color = if (streamState == StreamConnectionState.CONNECTED) TerminalColors.Accent else TerminalColors.Warn,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 10.sp,
                    )
                }
                PointerModeChip("PAD", pointerMode == PointerMode.TRACKPAD) { pointerMode = PointerMode.TRACKPAD }
                Spacer(Modifier.width(4.dp))
                PointerModeChip("TOUCH", pointerMode == PointerMode.DIRECT_TOUCH) { pointerMode = PointerMode.DIRECT_TOUCH }
                Spacer(Modifier.width(4.dp))
                PointerModeChip("ZOOM", pointerMode == PointerMode.ZOOM_PAN) { pointerMode = PointerMode.ZOOM_PAN }
                IconButton(onClick = { viewModel.reconnect() }) {
                    Icon(Icons.Filled.Refresh, contentDescription = "Reconnect", tint = TerminalColors.TextMuted)
                }
            }
        },
        bottomBar = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(TerminalColors.Surface)
                    .padding(horizontal = 8.dp, vertical = 6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                // Mouse click strip
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    ToolChip("L CLICK", Modifier.weight(1f), false) { viewModel.click() }
                    ToolChip(if (mouseDragging) "DRAG ON" else "DRAG", Modifier.weight(1f), mouseDragging) {
                        viewModel.toggleMouseDrag()
                    }
                    ToolChip("DBL", Modifier.weight(1f), false) { viewModel.doubleClick() }
                    ToolChip("R CLICK", Modifier.weight(1f), false) { viewModel.rightClick() }
                }

                // Always-visible Tools row (matches index.html layout + AI CMD)
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    ToolChip("🤖 AI CMD", highlight = true) { viewModel.openTool(ViewerToolSheet.AI_CMD) }
                    ToolChip("KEY") { viewModel.openTool(ViewerToolSheet.KEYBOARD) }
                    ToolChip("CMD") { viewModel.openTool(ViewerToolSheet.CMD) }
                    ToolChip("FILES") { viewModel.openTool(ViewerToolSheet.FILES) }
                    ToolChip("PROC") { viewModel.openTool(ViewerToolSheet.PROCESSES) }
                    ToolChip("MSG") { viewModel.openTool(ViewerToolSheet.POPUP) }
                    ToolChip(if (inputLocked) "UNLOCK" else "LOCK", highlight = inputLocked) { viewModel.toggleInputLock() }
                    ToolChip(if (screenPoweredOff) "SCR ON" else "SCR OFF", highlight = screenPoweredOff) {
                        viewModel.toggleScreenPower()
                    }
                }
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .background(Color.Black)
                .onSizeChanged { canvasSize = it }
                .pointerInput(pointerMode, latestFrame?.width, latestFrame?.height, zoomScale, panOffset) {
                    when (pointerMode) {
                        PointerMode.ZOOM_PAN -> {
                            detectTransformGestures { _, pan, zoom, _ ->
                                val nextZoom = (zoomScale * zoom).coerceIn(1f, 4f)
                                zoomScale = nextZoom
                                panOffset = if (nextZoom <= 1.01f) Offset.Zero else panOffset + pan
                            }
                        }
                        PointerMode.TRACKPAD -> {
                            detectDragGestures(
                                onDrag = { change, dragAmount ->
                                    change.consume()
                                    viewModel.moveRelative(dragAmount.x * 1.4f, dragAmount.y * 1.4f)
                                }
                            )
                        }
                        PointerMode.DIRECT_TOUCH -> {
                            // Handled by tap detector below
                        }
                    }
                }
                .pointerInput(pointerMode, latestFrame?.width, latestFrame?.height, zoomScale, panOffset, canvasSize) {
                    detectTapGestures(
                        onTap = { pos ->
                            if (pointerMode == PointerMode.DIRECT_TOUCH) {
                                mapToNormalized(pos, canvasSize, latestFrame?.width ?: pcScreenSize.first, latestFrame?.height ?: pcScreenSize.second, zoomScale, panOffset)
                                    ?.let { (nx, ny) -> viewModel.clickAt(nx, ny) }
                            } else if (pointerMode == PointerMode.TRACKPAD) {
                                viewModel.click()
                            }
                        },
                        onDoubleTap = { pos ->
                            when (pointerMode) {
                                PointerMode.DIRECT_TOUCH -> {
                                    mapToNormalized(pos, canvasSize, latestFrame?.width ?: pcScreenSize.first, latestFrame?.height ?: pcScreenSize.second, zoomScale, panOffset)
                                        ?.let { (nx, ny) -> viewModel.dblClickAt(nx, ny) }
                                }
                                PointerMode.TRACKPAD -> viewModel.doubleClick()
                                PointerMode.ZOOM_PAN -> {
                                    zoomScale = 1f
                                    panOffset = Offset.Zero
                                }
                            }
                        },
                        onLongPress = { pos ->
                            if (pointerMode == PointerMode.DIRECT_TOUCH) {
                                mapToNormalized(pos, canvasSize, latestFrame?.width ?: pcScreenSize.first, latestFrame?.height ?: pcScreenSize.second, zoomScale, panOffset)
                                    ?.let { (nx, ny) -> viewModel.rightClickAt(nx, ny) }
                            } else if (pointerMode == PointerMode.TRACKPAD) {
                                viewModel.rightClick()
                            }
                        },
                    )
                },
            contentAlignment = Alignment.Center,
        ) {
            val frame = latestFrame
            if (frame == null) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    CircularProgressIndicator(color = TerminalColors.Accent)
                    Spacer(Modifier.height(10.dp))
                    Text(
                        text = streamError ?: "Connecting to $deviceName...",
                        color = if (streamError != null) TerminalColors.Error else TerminalColors.TextMuted,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 12.sp,
                    )
                }
            } else {
                Canvas(modifier = Modifier.fillMaxSize()) {
                    val dest = computeFitRect(
                        canvasW = size.width,
                        canvasH = size.height,
                        imgW = frame.width.toFloat(),
                        imgH = frame.height.toFloat(),
                        zoom = zoomScale,
                        pan = panOffset,
                    )
                    drawImage(
                        image = frame.image,
                        srcOffset = IntOffset.Zero,
                        srcSize = IntSize(frame.width, frame.height),
                        dstOffset = IntOffset(dest.left.roundToInt(), dest.top.roundToInt()),
                        dstSize = IntSize(dest.width.roundToInt(), dest.height.roundToInt()),
                        filterQuality = FilterQuality.Low,
                    )

                    val pcW = pcScreenSize.first.coerceAtLeast(1).toFloat()
                    val pcH = pcScreenSize.second.coerceAtLeast(1).toFloat()
                    val curX = dest.left + (cursorState.x / pcW) * dest.width
                    val curY = dest.top + (cursorState.y / pcH) * dest.height
                    val curImg = cursorState.image
                    if (curImg != null && cursorState.width > 0 && cursorState.height > 0) {
                        val scaleX = dest.width / pcW
                        val scaleY = dest.height / pcH
                        val drawW = (cursorState.width * scaleX).coerceAtLeast(14f).roundToInt()
                        val drawH = (cursorState.height * scaleY).coerceAtLeast(14f).roundToInt()
                        val hotOffsetX = cursorState.hotspotX * (drawW.toFloat() / cursorState.width)
                        val hotOffsetY = cursorState.hotspotY * (drawH.toFloat() / cursorState.height)
                        drawImage(
                            image = curImg,
                            dstOffset = IntOffset((curX - hotOffsetX).roundToInt(), (curY - hotOffsetY).roundToInt()),
                            dstSize = IntSize(drawW, drawH),
                        )
                    } else {
                        drawCircle(
                            color = TerminalColors.Accent,
                            radius = 6f,
                            center = Offset(curX, curY),
                        )
                    }
                }
            }
        }
    }

    if (pendingPinSheet != null) {
        PinPromptDialog(
            onSubmit = { viewModel.submitPin(it) },
            onDismiss = { viewModel.dismissPinPrompt() },
        )
    }

    when (activeSheet) {
        ViewerToolSheet.NONE -> Unit
        ViewerToolSheet.KEYBOARD -> KeyboardSheet(
            onTypeText = { viewModel.typeText(it) },
            onPressKey = { viewModel.pressKey(it) },
            onHotkey = { viewModel.hotkey(it) },
            onDismiss = { viewModel.closeSheet() },
        )
        ViewerToolSheet.POPUP -> PopupMessageDialog(
            onSend = { viewModel.sendPopup(it) },
            onDismiss = { viewModel.closeSheet() },
        )
        ViewerToolSheet.CMD -> TerminalSheet(
            cwd = terminalCwd,
            logs = terminalLogs,
            onRunCommand = { viewModel.runTerminalCommand(it) },
            onClear = { viewModel.clearTerminal() },
            onDismiss = { viewModel.closeSheet() },
        )
        ViewerToolSheet.FILES -> FilesSheet(
            listing = filesListing,
            loading = filesLoading,
            onNavigate = { viewModel.browsePath(it) },
            onNavigateUp = { viewModel.navigateUpDirectory() },
            onOpenOnPc = { viewModel.openFileOnPc(it) },
            onDownload = { path, name, isZip -> viewModel.downloadRemoteItem(path, name, isZip) },
            onDismiss = { viewModel.closeSheet() },
        )
        ViewerToolSheet.PROCESSES -> ProcessesSheet(
            processes = processes,
            error = processesError,
            statusMessage = processesStatus,
            loading = processesLoading,
            onRefresh = { viewModel.refreshProcesses() },
            onKill = { viewModel.killProcess(it) },
            onDismiss = { viewModel.closeSheet() },
        )
        ViewerToolSheet.AI_CMD -> AiCmdSheet(
            logs = aiLogs,
            inFlight = aiInFlight,
            onSubmit = { viewModel.submitAiRequest(it) },
            onApproveWarn = { id, cmd -> viewModel.approveWarnCommand(id, cmd) },
            onCancelWarn = { id -> viewModel.cancelWarnCommand(id) },
            onClear = { viewModel.clearAiSession() },
            onDismiss = { viewModel.closeSheet() },
        )
    }
}

private data class FitRect(val left: Float, val top: Float, val width: Float, val height: Float)

private fun computeFitRect(
    canvasW: Float,
    canvasH: Float,
    imgW: Float,
    imgH: Float,
    zoom: Float,
    pan: Offset,
): FitRect {
    if (canvasW <= 0f || canvasH <= 0f || imgW <= 0f || imgH <= 0f) {
        return FitRect(0f, 0f, canvasW.coerceAtLeast(1f), canvasH.coerceAtLeast(1f))
    }
    val baseScale = min(canvasW / imgW, canvasH / imgH)
    val scaledW = imgW * baseScale * zoom
    val scaledH = imgH * baseScale * zoom
    val left = (canvasW - scaledW) / 2f + pan.x
    val top = (canvasH - scaledH) / 2f + pan.y
    return FitRect(left, top, scaledW, scaledH)
}

private fun mapToNormalized(
    tap: Offset,
    canvasSize: IntSize,
    imgW: Int,
    imgH: Int,
    zoom: Float,
    pan: Offset,
): Pair<Float, Float>? {
    if (canvasSize.width <= 0 || canvasSize.height <= 0 || imgW <= 0 || imgH <= 0) return null
    val rect = computeFitRect(
        canvasSize.width.toFloat(),
        canvasSize.height.toFloat(),
        imgW.toFloat(),
        imgH.toFloat(),
        zoom,
        pan,
    )
    val nx = ((tap.x - rect.left) / rect.width).coerceIn(0f, 1f)
    val ny = ((tap.y - rect.top) / rect.height).coerceIn(0f, 1f)
    return nx to ny
}

@Composable
private fun PointerModeChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        color = if (selected) TerminalColors.Accent else TerminalColors.SurfaceElevated,
        shape = RoundedCornerShape(6.dp),
        border = BorderStroke(1.dp, if (selected) TerminalColors.Accent else TerminalColors.Border),
    ) {
        Text(
            text = label,
            color = if (selected) TerminalColors.Bg else TerminalColors.TextMuted,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            fontSize = 10.sp,
            modifier = Modifier.padding(horizontal = 7.dp, vertical = 4.dp),
        )
    }
}

@Composable
private fun ToolChip(
    label: String,
    modifier: Modifier = Modifier,
    highlight: Boolean = false,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        modifier = modifier,
        color = if (highlight) TerminalColors.AccentDim else TerminalColors.SurfaceElevated,
        shape = RoundedCornerShape(8.dp),
        border = BorderStroke(1.dp, if (highlight) TerminalColors.Accent else TerminalColors.Border),
    ) {
        Box(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = label,
                color = if (highlight) TerminalColors.Accent else TerminalColors.TextPrimary,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
                fontSize = 11.sp,
                maxLines = 1,
            )
        }
    }
}
