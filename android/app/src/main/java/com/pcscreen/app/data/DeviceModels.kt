package com.pcscreen.app.data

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

object TunnelUrlHelper {
    private val RFC1918_172_REGEX = Regex("^172\\.(1[6-9]|2\\d|3[0-1])\\.\\d{1,3}\\.\\d{1,3}$")

    fun normalizeHttpsUrl(tunnelUrl: String): String {
        val trimmed = tunnelUrl.trim().trimEnd('/')
        if (trimmed.isEmpty()) return ""
        return when {
            trimmed.startsWith("https://", ignoreCase = true) -> trimmed
            trimmed.startsWith("http://", ignoreCase = true) -> trimmed
            else -> "https://$trimmed"
        }
    }

    fun isAllowedSslFallbackHost(host: String?): Boolean {
        val clean = host?.trim()?.lowercase().orEmpty()
        if (clean.isEmpty()) return false
        if (clean.endsWith(".trycloudflare.com")) return true
        if (clean == "localhost" || clean == "127.0.0.1") return true
        if (clean.startsWith("192.168.") || clean.startsWith("10.")) return true
        if (RFC1918_172_REGEX.matches(clean)) return true
        return false
    }

    fun sanitizeDownloadFilename(rawName: String?, fallback: String = "download.bin"): String {
        val leaf = rawName
            ?.substringAfterLast('/')
            ?.substringAfterLast('\\')
            ?.trim()
            .orEmpty()
        val cleaned = leaf
            .replace("..", "_")
            .replace(Regex("[^A-Za-z0-9._ -]"), "_")
            .trim(' ', '.', '_')
            .take(120)
        return if (cleaned.isEmpty() || cleaned.none { it.isLetterOrDigit() }) fallback else cleaned
    }
}
