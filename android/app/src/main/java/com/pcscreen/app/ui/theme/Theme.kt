package com.pcscreen.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object TerminalColors {
    val Bg = Color(0xFF04070A)
    val Surface = Color(0xFF0B1117)
    val SurfaceElevated = Color(0xFF111922)
    val Border = Color(0xFF1F2D3A)
    val Accent = Color(0xFF34D399)
    val AccentDim = Color(0xFF104F3B)
    val TextPrimary = Color(0xFFE1EBE5)
    val TextMuted = Color(0xFF8CA096)
    val Warn = Color(0xFFFBBF24)
    val WarnBg = Color(0xFF2B210B)
    val Error = Color(0xFFF87171)
    val ErrorBg = Color(0xFF2B0F12)
    val SafeBg = Color(0xFF0B241A)
}

private val DarkColors = darkColorScheme(
    primary = TerminalColors.Accent,
    onPrimary = TerminalColors.Bg,
    background = TerminalColors.Bg,
    onBackground = TerminalColors.TextPrimary,
    surface = TerminalColors.Surface,
    onSurface = TerminalColors.TextPrimary,
    surfaceVariant = TerminalColors.SurfaceElevated,
    onSurfaceVariant = TerminalColors.TextMuted,
    error = TerminalColors.Error,
    onError = TerminalColors.Bg,
)

@Composable
fun PCScreenTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = DarkColors,
        content = content,
    )
}
