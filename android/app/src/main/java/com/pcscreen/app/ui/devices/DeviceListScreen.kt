package com.pcscreen.app.ui.devices

import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Logout
import androidx.compose.material.icons.filled.Computer
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pcscreen.app.BuildConfig
import com.pcscreen.app.data.DeviceEntry
import com.pcscreen.app.data.DeviceListHelper
import com.pcscreen.app.data.DeviceRepository
import com.pcscreen.app.data.InstallResult
import com.pcscreen.app.data.UpdateChecker
import com.pcscreen.app.data.UpdateInfo
import com.pcscreen.app.ui.theme.TerminalColors
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DeviceListScreen(
    userEmail: String,
    deviceRepository: DeviceRepository,
    onSelectDevice: (DeviceEntry) -> Unit,
    onSignOut: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val resultState by deviceRepository.observeDevices().collectAsState(initial = null)
    var nowSeconds by remember { mutableLongStateOf(System.currentTimeMillis() / 1000L) }

    var updateInfo by remember { mutableStateOf<UpdateInfo?>(null) }
    var updating by remember { mutableStateOf(false) }
    var downloadProgress by remember { mutableIntStateOf(0) }
    var menuExpanded by remember { mutableStateOf(false) }
    var renameTarget by remember { mutableStateOf<DeviceEntry?>(null) }
    var renameText by remember { mutableStateOf("") }
    var renameSaving by remember { mutableStateOf(false) }
    var removeTarget by remember { mutableStateOf<DeviceEntry?>(null) }
    var removeBusy by remember { mutableStateOf(false) }
    var showLogoutConfirm by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        updateInfo = UpdateChecker.checkForUpdate()
    }

    LaunchedEffect(Unit) {
        while (true) {
            delay(10_000L)
            nowSeconds = System.currentTimeMillis() / 1000L
        }
    }

    fun manualUpdateCheck() {
        scope.launch {
            val res = UpdateChecker.checkForUpdate()
            if (res == null) {
                Toast.makeText(context, "Could not check for updates", Toast.LENGTH_SHORT).show()
            } else {
                updateInfo = res
                if (!res.available) {
                    Toast.makeText(
                        context,
                        "Up to date (${BuildConfig.VERSION_NAME})",
                        Toast.LENGTH_SHORT,
                    ).show()
                }
            }
        }
    }

    fun startUpdate(info: UpdateInfo) {
        if (updating) return
        updating = true
        downloadProgress = 0
        scope.launch {
            val res = UpdateChecker.downloadAndInstallApk(
                context = context,
                latestVersion = info.latestVersion,
                downloadUrl = info.downloadUrl,
                onProgress = { pct -> downloadProgress = pct },
            )
            updating = false
            when (res) {
                InstallResult.InstallerLaunched -> Unit
                InstallResult.NeedsInstallPermission -> {
                    Toast.makeText(
                        context,
                        "Allow 'Install unknown apps', then tap Update again",
                        Toast.LENGTH_LONG,
                    ).show()
                }
                is InstallResult.Failed -> {
                    Toast.makeText(context, "Update failed: ${res.reason}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    Scaffold(
        containerColor = TerminalColors.Bg,
        topBar = {
            TopAppBar(
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = TerminalColors.Surface,
                    titleContentColor = TerminalColors.Accent,
                ),
                title = {
                    Column {
                        Text(
                            text = "PCSCREEN // DEVICES",
                            fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.Bold,
                            fontSize = 16.sp,
                        )
                        val subtitle = listOfNotNull(
                            userEmail.ifBlank { null },
                            BuildConfig.VERSION_NAME,
                        ).joinToString(" • ")
                        Text(
                            text = subtitle,
                            color = TerminalColors.TextMuted,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 11.sp,
                        )
                    }
                },
                actions = {
                    Box {
                        IconButton(onClick = { menuExpanded = true }) {
                            Icon(
                                imageVector = Icons.Filled.MoreVert,
                                contentDescription = "Menu",
                                tint = TerminalColors.TextMuted,
                            )
                        }
                        DropdownMenu(
                            expanded = menuExpanded,
                            onDismissRequest = { menuExpanded = false },
                            containerColor = TerminalColors.SurfaceElevated,
                        ) {
                            DropdownMenuItem(
                                text = {
                                    Text(
                                        text = "Check for updates",
                                        color = TerminalColors.TextPrimary,
                                        fontFamily = FontFamily.Monospace,
                                        fontSize = 13.sp,
                                    )
                                },
                                onClick = {
                                    menuExpanded = false
                                    manualUpdateCheck()
                                },
                            )
                        }
                    }
                    IconButton(onClick = { showLogoutConfirm = true }) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.Logout,
                            contentDescription = "Sign out",
                            tint = TerminalColors.TextMuted,
                        )
                    }
                },
            )
        },
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            val availableUpdate = updateInfo?.takeIf { it.available }
            if (availableUpdate != null) {
                UpdateBanner(
                    info = availableUpdate,
                    updating = updating,
                    progressPct = downloadProgress,
                    onUpdateClick = { startUpdate(availableUpdate) },
                )
            }

            Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                val currentResult = resultState
                when {
                    currentResult == null -> {
                        Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            CircularProgressIndicator(color = TerminalColors.Accent)
                        }
                    }
                    currentResult.isFailure -> {
                        Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            Text(
                                text = "RTDB Error: ${currentResult.exceptionOrNull()?.message}",
                                color = TerminalColors.Error,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                    }
                    else -> {
                        val rawDevices = currentResult.getOrDefault(emptyList())
                        val devices = remember(rawDevices, nowSeconds) {
                            DeviceListHelper.deduplicateByName(rawDevices, nowSeconds)
                        }
                        if (devices.isEmpty()) {
                            Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                                Text(
                                    text = "No PCs registered yet.\nRun firebase_setup.py + python server.py on your PC.",
                                    color = TerminalColors.TextMuted,
                                    fontFamily = FontFamily.Monospace,
                                    fontSize = 13.sp,
                                )
                            }
                        } else {
                            LazyColumn(
                                verticalArrangement = Arrangement.spacedBy(12.dp),
                            ) {
                                items(devices, key = { it.id }) { device ->
                                    DeviceCard(
                                        device = device,
                                        isOnline = device.isOnlineAt(nowSeconds),
                                        nowSeconds = nowSeconds,
                                        onClick = { onSelectDevice(device) },
                                        onRenameClick = {
                                            renameTarget = device
                                            renameText = device.name
                                        },
                                        onRemoveClick = {
                                            removeTarget = device
                                        },
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    val editingDevice = renameTarget
    if (editingDevice != null) {
        AlertDialog(
            onDismissRequest = { if (!renameSaving) renameTarget = null },
            containerColor = TerminalColors.Surface,
            titleContentColor = TerminalColors.Accent,
            textContentColor = TerminalColors.TextPrimary,
            title = {
                Text(
                    text = "RENAME PC",
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 15.sp,
                )
            },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = "Device ID: ${editingDevice.id}",
                        color = TerminalColors.TextMuted,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 11.sp,
                    )
                    OutlinedTextField(
                        value = renameText,
                        onValueChange = { if (it.length <= 64) renameText = it },
                        singleLine = true,
                        label = {
                            Text(
                                text = "PC Name",
                                fontFamily = FontFamily.Monospace,
                                fontSize = 12.sp,
                            )
                        },
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedBorderColor = TerminalColors.Accent,
                            unfocusedBorderColor = TerminalColors.Border,
                            focusedTextColor = TerminalColors.TextPrimary,
                            unfocusedTextColor = TerminalColors.TextPrimary,
                            focusedLabelColor = TerminalColors.Accent,
                            unfocusedLabelColor = TerminalColors.TextMuted,
                            cursorColor = TerminalColors.Accent,
                        ),
                    )
                }
            },
            confirmButton = {
                Button(
                    enabled = !renameSaving && renameText.trim().isNotEmpty(),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                    onClick = {
                        val trimmed = renameText.trim()
                        if (trimmed.isEmpty()) return@Button
                        renameSaving = true
                        scope.launch {
                            val res = deviceRepository.renameDevice(editingDevice.id, trimmed)
                            renameSaving = false
                            if (res.isSuccess) {
                                renameTarget = null
                                Toast.makeText(context, "Renamed to $trimmed", Toast.LENGTH_SHORT).show()
                            } else {
                                Toast.makeText(
                                    context,
                                    "Rename failed: ${res.exceptionOrNull()?.message}",
                                    Toast.LENGTH_LONG,
                                ).show()
                            }
                        }
                    },
                ) {
                    Text(
                        text = if (renameSaving) "..." else "SAVE",
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !renameSaving,
                    onClick = { renameTarget = null },
                ) {
                    Text(
                        text = "CANCEL",
                        color = TerminalColors.TextMuted,
                        fontFamily = FontFamily.Monospace,
                    )
                }
            },
        )
    }

    val removingDevice = removeTarget
    if (removingDevice != null) {
        AlertDialog(
            onDismissRequest = { if (!removeBusy) removeTarget = null },
            containerColor = TerminalColors.Surface,
            titleContentColor = TerminalColors.Error,
            textContentColor = TerminalColors.TextPrimary,
            title = {
                Text(
                    text = "REMOVE DEVICE",
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 15.sp,
                )
            },
            text = {
                Text(
                    text = "Remove ${removingDevice.name}?",
                    fontFamily = FontFamily.Monospace,
                    fontSize = 13.sp,
                )
            },
            confirmButton = {
                Button(
                    enabled = !removeBusy,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Error,
                        contentColor = TerminalColors.Bg,
                    ),
                    onClick = {
                        removeBusy = true
                        scope.launch {
                            val res = deviceRepository.removeDevice(removingDevice.id)
                            removeBusy = false
                            if (res.isSuccess) {
                                val deletedName = removingDevice.name
                                removeTarget = null
                                Toast.makeText(context, "Removed $deletedName", Toast.LENGTH_SHORT).show()
                            } else {
                                Toast.makeText(
                                    context,
                                    "Remove failed: ${res.exceptionOrNull()?.message}",
                                    Toast.LENGTH_LONG,
                                ).show()
                            }
                        }
                    },
                ) {
                    Text(
                        text = if (removeBusy) "..." else "YES",
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
            },
            dismissButton = {
                TextButton(
                    enabled = !removeBusy,
                    onClick = { removeTarget = null },
                ) {
                    Text(
                        text = "CANCEL",
                        color = TerminalColors.TextMuted,
                        fontFamily = FontFamily.Monospace,
                    )
                }
            },
        )
    }

    if (showLogoutConfirm) {
        AlertDialog(
            onDismissRequest = { showLogoutConfirm = false },
            containerColor = TerminalColors.Surface,
            titleContentColor = TerminalColors.Accent,
            textContentColor = TerminalColors.TextPrimary,
            title = {
                Text(
                    text = "LOG OUT",
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 15.sp,
                )
            },
            text = {
                Text(
                    text = "Log out?",
                    fontFamily = FontFamily.Monospace,
                    fontSize = 13.sp,
                )
            },
            confirmButton = {
                Button(
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                    onClick = {
                        showLogoutConfirm = false
                        onSignOut()
                    },
                ) {
                    Text(
                        text = "YES",
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
            },
            dismissButton = {
                TextButton(onClick = { showLogoutConfirm = false }) {
                    Text(
                        text = "CANCEL",
                        color = TerminalColors.TextMuted,
                        fontFamily = FontFamily.Monospace,
                    )
                }
            },
        )
    }
}

@Composable
private fun UpdateBanner(
    info: UpdateInfo,
    updating: Boolean,
    progressPct: Int,
    onUpdateClick: () -> Unit,
) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        color = TerminalColors.SafeBg,
        shape = RoundedCornerShape(10.dp),
        border = BorderStroke(1.dp, TerminalColors.Accent),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "Update available: ${info.latestVersion}",
                    color = TerminalColors.Accent,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 13.sp,
                )
                Text(
                    text = "Installed: ${BuildConfig.VERSION_NAME}",
                    color = TerminalColors.TextMuted,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 11.sp,
                )
            }
            Button(
                onClick = onUpdateClick,
                enabled = !updating,
                colors = ButtonDefaults.buttonColors(
                    containerColor = TerminalColors.Accent,
                    contentColor = TerminalColors.Bg,
                ),
            ) {
                Text(
                    text = if (updating) {
                        if (progressPct > 0) "$progressPct%" else "..."
                    } else {
                        "Update"
                    },
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 12.sp,
                )
            }
        }
    }
}

@Composable
private fun DeviceCard(
    device: DeviceEntry,
    isOnline: Boolean,
    nowSeconds: Long,
    onClick: () -> Unit,
    onRenameClick: () -> Unit,
    onRemoveClick: () -> Unit,
) {
    val ageSec = (nowSeconds - device.lastSeen).coerceAtLeast(0L)
    val ageLabel = when {
        device.lastSeen <= 0L -> "never"
        ageSec < 60L -> "${ageSec}s ago"
        ageSec < 3600L -> "${ageSec / 60L}m ago"
        else -> "${ageSec / 3600L}h ago"
    }

    Surface(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(enabled = isOnline, onClick = onClick),
        color = TerminalColors.Surface,
        shape = RoundedCornerShape(12.dp),
        border = BorderStroke(
            1.dp,
            if (isOnline) TerminalColors.AccentDim else TerminalColors.Border,
        ),
    ) {
        Row(
            modifier = Modifier.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                imageVector = Icons.Filled.Computer,
                contentDescription = null,
                tint = if (isOnline) TerminalColors.Accent else TerminalColors.TextMuted,
                modifier = Modifier.size(30.dp),
            )
            Spacer(modifier = Modifier.width(14.dp))
            Column(modifier = Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = device.name,
                        color = TerminalColors.TextPrimary,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        fontSize = 15.sp,
                    )
                    Spacer(modifier = Modifier.width(8.dp))
                    Box(
                        modifier = Modifier
                            .size(9.dp)
                            .clip(CircleShape)
                            .background(if (isOnline) TerminalColors.Accent else TerminalColors.TextMuted),
                    )
                    Spacer(modifier = Modifier.width(5.dp))
                    Text(
                        text = if (isOnline) "ONLINE" else "OFFLINE",
                        color = if (isOnline) TerminalColors.Accent else TerminalColors.TextMuted,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
                Spacer(modifier = Modifier.height(4.dp))
                Text(
                    text = "${device.platform} • v${device.agentVersion.ifBlank { "?" }} • seen $ageLabel",
                    color = TerminalColors.TextMuted,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 11.sp,
                )
                if (isOnline && device.tunnelUrl.isNotBlank()) {
                    Spacer(modifier = Modifier.height(2.dp))
                    Text(
                        text = device.tunnelUrl.removePrefix("https://"),
                        color = TerminalColors.Accent.copy(alpha = 0.8f),
                        fontFamily = FontFamily.Monospace,
                        fontSize = 11.sp,
                    )
                }
            }
            IconButton(
                onClick = onRenameClick,
                modifier = Modifier.size(36.dp),
            ) {
                Icon(
                    imageVector = Icons.Filled.Edit,
                    contentDescription = "Rename ${device.name}",
                    tint = TerminalColors.Accent,
                    modifier = Modifier.size(18.dp),
                )
            }
            IconButton(
                onClick = onRemoveClick,
                modifier = Modifier.size(36.dp),
            ) {
                Icon(
                    imageVector = Icons.Filled.Delete,
                    contentDescription = "Remove ${device.name}",
                    tint = TerminalColors.Error,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
    }
}
