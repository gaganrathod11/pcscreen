package com.pcscreen.app.ui.devices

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
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pcscreen.app.data.DeviceEntry
import com.pcscreen.app.data.DeviceRepository
import com.pcscreen.app.ui.theme.TerminalColors
import kotlinx.coroutines.delay

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DeviceListScreen(
    userEmail: String,
    deviceRepository: DeviceRepository,
    onSelectDevice: (DeviceEntry) -> Unit,
    onSignOut: () -> Unit,
) {
    val resultState by deviceRepository.observeDevices().collectAsState(initial = null)
    var nowSeconds by remember { mutableLongStateOf(System.currentTimeMillis() / 1000L) }

    LaunchedEffect(Unit) {
        while (true) {
            delay(10_000L)
            nowSeconds = System.currentTimeMillis() / 1000L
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
                        if (userEmail.isNotBlank()) {
                            Text(
                                text = userEmail,
                                color = TerminalColors.TextMuted,
                                fontFamily = FontFamily.Monospace,
                                fontSize = 11.sp,
                            )
                        }
                    }
                },
                actions = {
                    IconButton(onClick = onSignOut) {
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
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp),
        ) {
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
                    val devices = currentResult.getOrDefault(emptyList())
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
                                )
                            }
                        }
                    }
                }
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
        }
    }
}
