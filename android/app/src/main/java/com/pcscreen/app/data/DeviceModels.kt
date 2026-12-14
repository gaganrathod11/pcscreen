package com.pcscreen.app.data

import java.nio.ByteBuffer
import java.nio.ByteOrder

data class DeviceEntry(
    val id: String,
    val name: String,
    val agentUid: String,
    val tunnelUrl: String,
    val lastSeen: Long,
    val online: Boolean,
    val agentVersion: String,
    val platform: String,
) {
    fun isOnlineAt(nowEpochSeconds: Long): Boolean {
        return online && tunnelUrl.isNotBlank() && (nowEpochSeconds - lastSeen) < ONLINE_TTL_SECONDS
    }

    companion object {
        const val ONLINE_TTL_SECONDS = 120L
    }
}

data class FrameHeader(
    val fid: Long,
    val flags: Int,
    val x: Int,
    val y: Int,
    val width: Int,
    val height: Int,
    val fullWidth: Int,
    val fullHeight: Int,
) {
    val isFull: Boolean get() = flags == FLAG_FULL
    val isPatch: Boolean get() = flags == FLAG_PATCH

    companion object {
        const val HEADER_BYTES = 17
        const val FLAG_FULL = 1
        const val FLAG_PATCH = 2

        /**
         * Parses server.py / screen.py FRAME_HEADER struct (`>IBHHHHHH`, 17 bytes big-endian).
         * Returns null when the packet is shorter than 17 bytes or dimensions are invalid.
         */
        fun parse(bytes: ByteArray): FrameHeader? {
            if (bytes.size <= HEADER_BYTES) return null
            val buf = ByteBuffer.wrap(bytes, 0, HEADER_BYTES).order(ByteOrder.BIG_ENDIAN)
            val fid = buf.int.toLong() and 0xFFFFFFFFL
            val flags = buf.get().toInt() and 0xFF
            val x = buf.short.toInt() and 0xFFFF
            val y = buf.short.toInt() and 0xFFFF
            val w = buf.short.toInt() and 0xFFFF
            val h = buf.short.toInt() and 0xFFFF
            val fullW = buf.short.toInt() and 0xFFFF
            val fullH = buf.short.toInt() and 0xFFFF
            if (w <= 0 || h <= 0 || fullW <= 0 || fullH <= 0) return null
            return FrameHeader(
                fid = fid,
                flags = flags,
                x = x,
                y = y,
                width = w,
                height = h,
                fullWidth = fullW,
                fullHeight = fullH,
            )
        }
    }
}

data class ProcessEntry(
    val pid: Int,
    val name: String,
    val memoryMb: Double?,
    val cpuPercent: Double?,
    val protectedProcess: Boolean,
)

data class FilesListing(
    val path: String = "C:\\",
    val folders: List<String> = emptyList(),
    val files: List<String> = emptyList(),
    val error: String? = null,
)

data class AiHistoryPair(
    val request: String,
    val command: String,
)

sealed interface AiLogEntry {
    data class Status(val id: Long, val message: String) : AiLogEntry
    data class SafeExecuted(
        val id: Long,
        val request: String,
        val command: String,
        val output: String,
    ) : AiLogEntry

    data class WarnPending(
        val id: Long,
        val request: String,
        val command: String,
        val reason: String,
        val resolvedState: WarnResolution = WarnResolution.PENDING,
        val output: String? = null,
    ) : AiLogEntry

    data class ErrorEntry(
        val id: Long,
        val request: String,
        val message: String,
        val isRefusal: Boolean = false,
    ) : AiLogEntry
}

enum class WarnResolution {
    PENDING,
    EXECUTED,
    CANCELLED,
}

data class TerminalEntry(
    val id: Long,
    val command: String,
    val output: String,
    val isError: Boolean = false,
)

object TunnelUrlHelper {
    fun toWebSocketUrl(tunnelUrl: String, wsPath: String): String {
        val trimmed = tunnelUrl.trim().trimEnd('/')
        val cleanPath = if (wsPath.startsWith("/")) wsPath else "/$wsPath"
        val wsBase = when {
            trimmed.startsWith("https://", ignoreCase = true) -> "wss://" + trimmed.substring(8)
            trimmed.startsWith("http://", ignoreCase = true) -> "ws://" + trimmed.substring(7)
            trimmed.startsWith("wss://", ignoreCase = true) || trimmed.startsWith("ws://", ignoreCase = true) -> trimmed
            else -> "wss://$trimmed"
        }
        return "$wsBase$cleanPath"
    }

    fun toHttpUrl(tunnelUrl: String, httpPathWithQuery: String): String {
        val trimmed = tunnelUrl.trim().trimEnd('/')
        val cleanPath = if (httpPathWithQuery.startsWith("/")) httpPathWithQuery else "/$httpPathWithQuery"
        return "$trimmed$cleanPath"
    }
}
