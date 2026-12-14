package com.pcscreen.app.ui.viewer

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.InsertDriveFile
import androidx.compose.material.icons.filled.OpenInNew
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.pcscreen.app.data.AiLogEntry
import com.pcscreen.app.data.FilesListing
import com.pcscreen.app.data.ProcessEntry
import com.pcscreen.app.data.TerminalEntry
import com.pcscreen.app.data.WarnResolution
import com.pcscreen.app.ui.theme.TerminalColors

@Composable
private fun terminalFieldColors() = OutlinedTextFieldDefaults.colors(
    focusedBorderColor = TerminalColors.Accent,
    unfocusedBorderColor = TerminalColors.Border,
    focusedTextColor = TerminalColors.TextPrimary,
    unfocusedTextColor = TerminalColors.TextPrimary,
    cursorColor = TerminalColors.Accent,
    focusedLabelColor = TerminalColors.Accent,
    unfocusedLabelColor = TerminalColors.TextMuted,
)

@Composable
fun PinPromptDialog(
    onSubmit: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var pin by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = TerminalColors.Surface,
        titleContentColor = TerminalColors.Accent,
        title = {
            Text(
                text = "SECURITY PIN",
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
            )
        },
        text = {
            OutlinedTextField(
                value = pin,
                onValueChange = { pin = it },
                label = { Text("Enter Control PIN") },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                colors = terminalFieldColors(),
                keyboardOptions = KeyboardOptions(
                    keyboardType = KeyboardType.NumberPassword,
                    imeAction = ImeAction.Done,
                ),
                keyboardActions = KeyboardActions(onDone = { onSubmit(pin) }),
            )
        },
        confirmButton = {
            Button(
                onClick = { onSubmit(pin) },
                colors = ButtonDefaults.buttonColors(
                    containerColor = TerminalColors.Accent,
                    contentColor = TerminalColors.Bg,
                ),
            ) {
                Text("UNLOCK", fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("Cancel", color = TerminalColors.TextMuted)
            }
        },
    )
}

@Composable
fun PopupMessageDialog(
    onSend: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var text by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = TerminalColors.Surface,
        titleContentColor = TerminalColors.Accent,
        title = {
            Text(
                text = "POPUP MESSAGE",
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
            )
        },
        text = {
            OutlinedTextField(
                value = text,
                onValueChange = { text = it },
                label = { Text("Message to show on PC") },
                colors = terminalFieldColors(),
                maxLines = 4,
            )
        },
        confirmButton = {
            Button(
                onClick = { if (text.isNotBlank()) onSend(text) },
                colors = ButtonDefaults.buttonColors(
                    containerColor = TerminalColors.Accent,
                    contentColor = TerminalColors.Bg,
                ),
            ) {
                Text("SEND", fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("Cancel", color = TerminalColors.TextMuted)
            }
        },
    )
}

@Composable
fun KeyboardSheet(
    onTypeText: (String) -> Unit,
    onPressKey: (String) -> Unit,
    onHotkey: (List<String>) -> Unit,
    onDismiss: () -> Unit,
) {
    var inputText by remember { mutableStateOf("") }
    val activeModifiers = remember { mutableStateListOf<String>() }

    fun toggleModifier(mod: String) {
        if (activeModifiers.contains(mod)) activeModifiers.remove(mod) else activeModifiers.add(mod)
    }

    fun triggerKey(key: String) {
        if (activeModifiers.isNotEmpty()) {
            onHotkey(activeModifiers.toList() + key)
            activeModifiers.clear()
        } else {
            onPressKey(key)
        }
    }

    FullModalShell(title = "KEYBOARD & SHORTCUTS", onDismiss = onDismiss) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = inputText,
                    onValueChange = { inputText = it },
                    label = { Text("Type text to PC") },
                    modifier = Modifier.weight(1f),
                    colors = terminalFieldColors(),
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(
                        onSend = {
                            if (inputText.isNotEmpty()) {
                                onTypeText(inputText)
                                inputText = ""
                            }
                        }
                    ),
                )
                Button(
                    onClick = {
                        if (inputText.isNotEmpty()) {
                            onTypeText(inputText)
                            inputText = ""
                        }
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                ) {
                    Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send")
                }
            }

            Text(
                text = "MODIFIERS (tap to arm, then tap a key)",
                color = TerminalColors.TextMuted,
                fontFamily = FontFamily.Monospace,
                fontSize = 11.sp,
            )
            Row(
                modifier = Modifier.horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf("ctrl" to "CTRL", "alt" to "ALT", "shift" to "SHIFT", "win" to "WIN").forEach { (id, label) ->
                    val selected = activeModifiers.contains(id)
                    FilterChip(
                        selected = selected,
                        onClick = { toggleModifier(id) },
                        label = { Text(label, fontFamily = FontFamily.Monospace, fontSize = 12.sp) },
                        colors = FilterChipDefaults.filterChipColors(
                            selectedContainerColor = TerminalColors.Accent,
                            selectedLabelColor = TerminalColors.Bg,
                        ),
                    )
                }
            }

            Text(
                text = "QUICK KEYS",
                color = TerminalColors.TextMuted,
                fontFamily = FontFamily.Monospace,
                fontSize = 11.sp,
            )
            val keyRows = listOf(
                listOf("esc" to "ESC", "tab" to "TAB", "enter" to "ENTER", "backspace" to "BKSP", "space" to "SPACE"),
                listOf("up" to "↑", "down" to "↓", "left" to "←", "right" to "→", "delete" to "DEL"),
                listOf("home" to "HOME", "end" to "END", "pageup" to "PGUP", "pagedown" to "PGDN", "win" to "WIN"),
                listOf("f1" to "F1", "f2" to "F2", "f4" to "F4", "f5" to "F5", "f11" to "F11"),
                listOf("c" to "C", "v" to "V", "x" to "X", "z" to "Z", "a" to "A"),
            )
            keyRows.forEach { row ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    row.forEach { (keyId, label) ->
                        OutlinedButton(
                            onClick = { triggerKey(keyId) },
                            modifier = Modifier.weight(1f),
                            border = BorderStroke(1.dp, TerminalColors.Border),
                            shape = RoundedCornerShape(8.dp),
                        ) {
                            Text(
                                text = label,
                                color = TerminalColors.TextPrimary,
                                fontFamily = FontFamily.Monospace,
                                fontSize = 11.sp,
                            )
                        }
                    }
                }
            }

            Text(
                text = "HOTKEYS",
                color = TerminalColors.TextMuted,
                fontFamily = FontFamily.Monospace,
                fontSize = 11.sp,
            )
            Row(
                modifier = Modifier.horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf(
                    "Alt+Tab" to listOf("alt", "tab"),
                    "Ctrl+C" to listOf("ctrl", "c"),
                    "Ctrl+V" to listOf("ctrl", "v"),
                    "Win+D" to listOf("win", "d"),
                    "Win+R" to listOf("win", "r"),
                    "TaskMgr" to listOf("ctrl", "shift", "esc"),
                    "Alt+F4" to listOf("alt", "f4"),
                ).forEach { (label, combo) ->
                    Button(
                        onClick = { onHotkey(combo) },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = TerminalColors.SurfaceElevated,
                            contentColor = TerminalColors.Accent,
                        ),
                        border = BorderStroke(1.dp, TerminalColors.AccentDim),
                    ) {
                        Text(label, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                    }
                }
            }
        }
    }
}

@Composable
fun TerminalSheet(
    cwd: String,
    logs: List<TerminalEntry>,
    onRunCommand: (String) -> Unit,
    onClear: () -> Unit,
    onDismiss: () -> Unit,
) {
    var cmdInput by remember { mutableStateOf("") }
    val listState = rememberLazyListState()

    LaunchedEffect(logs.size) {
        if (logs.isNotEmpty()) listState.animateScrollToItem(logs.lastIndex)
    }

    FullModalShell(
        title = "CMD // $cwd",
        onDismiss = onDismiss,
        headerActionLabel = "CLEAR",
        onHeaderAction = onClear,
    ) {
        Column(modifier = Modifier.fillMaxSize().padding(12.dp)) {
            LazyColumn(
                state = listState,
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .background(TerminalColors.Bg, RoundedCornerShape(8.dp))
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(logs, key = { it.id }) { item ->
                    Column {
                        Text(
                            text = "> ${item.command}",
                            color = TerminalColors.Accent,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            text = item.output.ifBlank { "(no output)" },
                            color = if (item.isError) TerminalColors.Error else TerminalColors.TextPrimary,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 12.sp,
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(10.dp))

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = cmdInput,
                    onValueChange = { cmdInput = it },
                    placeholder = { Text("Enter Windows command...") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                    colors = terminalFieldColors(),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(
                        onSend = {
                            if (cmdInput.isNotBlank()) {
                                onRunCommand(cmdInput)
                                cmdInput = ""
                            }
                        }
                    ),
                )
                Button(
                    onClick = {
                        if (cmdInput.isNotBlank()) {
                            onRunCommand(cmdInput)
                            cmdInput = ""
                        }
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                ) {
                    Text("RUN", fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

@Composable
fun FilesSheet(
    listing: FilesListing,
    loading: Boolean,
    onNavigate: (String) -> Unit,
    onNavigateUp: () -> Unit,
    onOpenOnPc: (String) -> Unit,
    onDownload: (remotePath: String, name: String, isFolderZip: Boolean) -> Unit,
    onDismiss: () -> Unit,
) {
    FullModalShell(title = "FILES // ${listing.path}", onDismiss = onDismiss) {
        Column(modifier = Modifier.fillMaxSize().padding(12.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(
                    onClick = onNavigateUp,
                    border = BorderStroke(1.dp, TerminalColors.Border),
                ) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Up", tint = TerminalColors.Accent)
                    Spacer(Modifier.width(4.dp))
                    Text("UP", fontFamily = FontFamily.Monospace, color = TerminalColors.Accent)
                }
                OutlinedButton(
                    onClick = { onNavigate("C:\\") },
                    border = BorderStroke(1.dp, TerminalColors.Border),
                ) {
                    Text("C:\\", fontFamily = FontFamily.Monospace, color = TerminalColors.TextPrimary)
                }
                Spacer(Modifier.weight(1f))
                if (loading) {
                    CircularProgressIndicator(modifier = Modifier.size(20.dp), color = TerminalColors.Accent, strokeWidth = 2.dp)
                } else {
                    IconButton(onClick = { onNavigate(listing.path.ifBlank { "C:\\" }) }) {
                        Icon(Icons.Filled.Refresh, contentDescription = "Refresh", tint = TerminalColors.Accent)
                    }
                }
            }

            Spacer(modifier = Modifier.height(8.dp))

            if (listing.error != null) {
                Text(
                    text = listing.error,
                    color = TerminalColors.Error,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 13.sp,
                )
            }

            LazyColumn(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                items(listing.folders, key = { "dir:$it" }) { folder ->
                    val childPath = joinWindowsPath(listing.path, folder)
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { onNavigate(childPath) }
                            .padding(vertical = 8.dp, horizontal = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Filled.Folder, contentDescription = null, tint = TerminalColors.Warn)
                        Spacer(Modifier.width(10.dp))
                        Text(
                            text = folder,
                            color = TerminalColors.TextPrimary,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 13.sp,
                            modifier = Modifier.weight(1f),
                        )
                        IconButton(onClick = { onDownload(childPath, folder, true) }) {
                            Icon(Icons.Filled.Download, contentDescription = "Download ZIP", tint = TerminalColors.Accent)
                        }
                    }
                    HorizontalDivider(color = TerminalColors.Border.copy(alpha = 0.4f))
                }

                items(listing.files, key = { "file:$it" }) { file ->
                    val filePath = joinWindowsPath(listing.path, file)
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 6.dp, horizontal = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Filled.InsertDriveFile, contentDescription = null, tint = TerminalColors.TextMuted)
                        Spacer(Modifier.width(10.dp))
                        Text(
                            text = file,
                            color = TerminalColors.TextPrimary,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 13.sp,
                            modifier = Modifier.weight(1f),
                        )
                        IconButton(onClick = { onOpenOnPc(filePath) }) {
                            Icon(Icons.Filled.OpenInNew, contentDescription = "Open on PC", tint = TerminalColors.Warn)
                        }
                        IconButton(onClick = { onDownload(filePath, file, false) }) {
                            Icon(Icons.Filled.Download, contentDescription = "Download", tint = TerminalColors.Accent)
                        }
                    }
                    HorizontalDivider(color = TerminalColors.Border.copy(alpha = 0.4f))
                }
            }
        }
    }
}

private fun joinWindowsPath(base: String, name: String): String {
    val cleanBase = base.trimEnd('\\')
    return if (cleanBase.isEmpty()) name else "$cleanBase\\$name"
}

@Composable
fun ProcessesSheet(
    processes: List<ProcessEntry>,
    error: String?,
    statusMessage: String?,
    loading: Boolean,
    onRefresh: () -> Unit,
    onKill: (Int) -> Unit,
    onDismiss: () -> Unit,
) {
    var search by remember { mutableStateOf("") }
    val filtered = remember(processes, search) {
        if (search.isBlank()) processes
        else processes.filter {
            it.name.contains(search, ignoreCase = true) || it.pid.toString().contains(search)
        }
    }

    FullModalShell(
        title = "PROCESSES (${processes.size})",
        onDismiss = onDismiss,
        headerActionLabel = "REFRESH",
        onHeaderAction = onRefresh,
    ) {
        Column(modifier = Modifier.fillMaxSize().padding(12.dp)) {
            OutlinedTextField(
                value = search,
                onValueChange = { search = it },
                placeholder = { Text("Filter by name or PID...") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                colors = terminalFieldColors(),
            )
            if (loading) {
                Spacer(Modifier.height(6.dp))
                Text("Loading...", color = TerminalColors.Accent, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            if (!statusMessage.isNullOrBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(statusMessage, color = TerminalColors.Warn, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            if (!error.isNullOrBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(error, color = TerminalColors.Error, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            Spacer(Modifier.height(8.dp))
            LazyColumn(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                items(filtered, key = { it.pid }) { proc ->
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 6.dp, horizontal = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = "${proc.name.ifBlank { "<system>" }} (PID ${proc.pid})",
                                color = TerminalColors.TextPrimary,
                                fontFamily = FontFamily.Monospace,
                                fontSize = 13.sp,
                            )
                            val mem = proc.memoryMb?.let { "${it} MB" } ?: ""
                            Text(
                                text = listOfNotNull(
                                    mem.ifBlank { null },
                                    if (proc.protectedProcess) "PROTECTED" else null,
                                ).joinToString(" • "),
                                color = if (proc.protectedProcess) TerminalColors.Warn else TerminalColors.TextMuted,
                                fontFamily = FontFamily.Monospace,
                                fontSize = 11.sp,
                            )
                        }
                        if (!proc.protectedProcess) {
                            IconButton(onClick = { onKill(proc.pid) }) {
                                Icon(Icons.Filled.Delete, contentDescription = "Kill", tint = TerminalColors.Error)
                            }
                        }
                    }
                    HorizontalDivider(color = TerminalColors.Border.copy(alpha = 0.4f))
                }
            }
        }
    }
}

@Composable
fun AiCmdSheet(
    logs: List<AiLogEntry>,
    inFlight: Boolean,
    onSubmit: (String) -> Unit,
    onApproveWarn: (entryId: Long, command: String) -> Unit,
    onCancelWarn: (entryId: Long) -> Unit,
    onClear: () -> Unit,
    onDismiss: () -> Unit,
) {
    var input by remember { mutableStateOf("") }
    val listState = rememberLazyListState()

    LaunchedEffect(logs.size) {
        if (logs.isNotEmpty()) listState.animateScrollToItem(logs.lastIndex)
    }

    FullModalShell(
        title = "AI CMD // GEMINI",
        onDismiss = onDismiss,
        headerActionLabel = "CLEAR",
        onHeaderAction = onClear,
    ) {
        Column(modifier = Modifier.fillMaxSize().padding(12.dp)) {
            LazyColumn(
                state = listState,
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .background(TerminalColors.Bg, RoundedCornerShape(8.dp))
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(logs, key = {
                    when (it) {
                        is AiLogEntry.Status -> it.id
                        is AiLogEntry.SafeExecuted -> it.id
                        is AiLogEntry.WarnPending -> it.id
                        is AiLogEntry.ErrorEntry -> it.id
                    }
                }) { entry ->
                    when (entry) {
                        is AiLogEntry.Status -> {
                            Text(
                                text = entry.message,
                                color = TerminalColors.TextMuted,
                                fontFamily = FontFamily.Monospace,
                                fontSize = 12.sp,
                            )
                        }
                        is AiLogEntry.SafeExecuted -> {
                            Surface(
                                color = TerminalColors.SafeBg,
                                shape = RoundedCornerShape(8.dp),
                                border = BorderStroke(1.dp, TerminalColors.AccentDim),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    Text("> ${entry.request}", color = TerminalColors.TextMuted, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                                    Text("[SAFE] ${entry.command}", color = TerminalColors.Accent, fontFamily = FontFamily.Monospace, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                    Text(entry.output, color = TerminalColors.TextPrimary, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                                }
                            }
                        }
                        is AiLogEntry.WarnPending -> {
                            Surface(
                                color = TerminalColors.WarnBg,
                                shape = RoundedCornerShape(8.dp),
                                border = BorderStroke(1.dp, TerminalColors.Warn.copy(alpha = 0.6f)),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Text("> ${entry.request}", color = TerminalColors.TextMuted, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                                    Text("⚠ RISKY: ${entry.command}", color = TerminalColors.Warn, fontFamily = FontFamily.Monospace, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                    Text(entry.reason, color = TerminalColors.TextPrimary, fontFamily = FontFamily.Monospace, fontSize = 11.sp)

                                    when (entry.resolvedState) {
                                        WarnResolution.PENDING -> {
                                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                                Button(
                                                    onClick = { onApproveWarn(entry.id, entry.command) },
                                                    enabled = !inFlight,
                                                    colors = ButtonDefaults.buttonColors(
                                                        containerColor = TerminalColors.Warn,
                                                        contentColor = TerminalColors.Bg,
                                                    ),
                                                ) {
                                                    Text("⚠ Run anyway", fontFamily = FontFamily.Monospace, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                                }
                                                OutlinedButton(
                                                    onClick = { onCancelWarn(entry.id) },
                                                    enabled = !inFlight,
                                                    border = BorderStroke(1.dp, TerminalColors.Border),
                                                ) {
                                                    Text("Cancel", color = TerminalColors.TextPrimary, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                                                }
                                            }
                                        }
                                        WarnResolution.EXECUTED -> {
                                            Text("[EXECUTED]", color = TerminalColors.Accent, fontFamily = FontFamily.Monospace, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                            if (!entry.output.isNullOrBlank()) {
                                                Text(entry.output, color = TerminalColors.TextPrimary, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                                            }
                                        }
                                        WarnResolution.CANCELLED -> {
                                            Text("cancelled", color = TerminalColors.TextMuted, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                                        }
                                    }
                                }
                            }
                        }
                        is AiLogEntry.ErrorEntry -> {
                            val accent = if (entry.isRefusal) TerminalColors.Warn else TerminalColors.Error
                            val bg = if (entry.isRefusal) TerminalColors.WarnBg else TerminalColors.ErrorBg
                            val tag = if (entry.isRefusal) "REFUSED" else "ERROR"
                            Surface(
                                color = bg,
                                shape = RoundedCornerShape(8.dp),
                                border = BorderStroke(1.dp, accent.copy(alpha = 0.6f)),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    if (entry.request.isNotBlank()) {
                                        Text("> ${entry.request}", color = TerminalColors.TextMuted, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
                                    }
                                    Text(tag, color = accent, fontFamily = FontFamily.Monospace, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                    Text(entry.message, color = TerminalColors.TextPrimary, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                                }
                            }
                        }
                    }
                }
            }

            Spacer(modifier = Modifier.height(10.dp))

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = input,
                    onValueChange = { input = it },
                    placeholder = { Text("Describe what you want to do...") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                    colors = terminalFieldColors(),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(
                        onSend = {
                            if (input.isNotBlank() && !inFlight) {
                                onSubmit(input)
                                input = ""
                            }
                        }
                    ),
                )
                Button(
                    onClick = {
                        if (input.isNotBlank() && !inFlight) {
                            onSubmit(input)
                            input = ""
                        }
                    },
                    enabled = !inFlight,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                ) {
                    Text(
                        text = if (inFlight) "..." else "GENERATE & RUN",
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        fontSize = 12.sp,
                    )
                }
            }
        }
    }
}

@Composable
private fun FullModalShell(
    title: String,
    onDismiss: () -> Unit,
    headerActionLabel: String? = null,
    onHeaderAction: (() -> Unit)? = null,
    content: @Composable () -> Unit,
) {
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Surface(
            modifier = Modifier
                .fillMaxWidth(0.96f)
                .fillMaxHeight(0.88f),
            color = TerminalColors.Surface,
            shape = RoundedCornerShape(14.dp),
            border = BorderStroke(1.dp, TerminalColors.AccentDim),
        ) {
            Column(modifier = Modifier.fillMaxSize()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(TerminalColors.SurfaceElevated)
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = title,
                        color = TerminalColors.Accent,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        fontSize = 13.sp,
                        modifier = Modifier.weight(1f),
                    )
                    if (headerActionLabel != null && onHeaderAction != null) {
                        TextButton(onClick = onHeaderAction) {
                            Text(
                                text = headerActionLabel,
                                color = TerminalColors.Warn,
                                fontFamily = FontFamily.Monospace,
                                fontWeight = FontWeight.Bold,
                                fontSize = 12.sp,
                            )
                        }
                    }
                    IconButton(onClick = onDismiss) {
                        Icon(Icons.Filled.Close, contentDescription = "Close", tint = TerminalColors.TextMuted)
                    }
                }
                HorizontalDivider(color = TerminalColors.Border)
                Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                    content()
                }
            }
        }
    }
}
