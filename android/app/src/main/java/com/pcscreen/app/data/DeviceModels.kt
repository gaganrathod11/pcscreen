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

object DeviceListHelper {
    /**
     * Keeps all currently online devices (even if two distinct live PCs temporarily share a name)
     * and deduplicates offline entries by display name (case-insensitive, trimmed), keeping only the
     * most recent offline entry when no online entry shares that name. Never mutates Firebase.
     */
    fun deduplicateByName(devices: List<DeviceEntry>, nowEpochSeconds: Long): List<DeviceEntry> {
        if (devices.size <= 1) return devices
        val onlineDevices = devices.filter { it.isOnlineAt(nowEpochSeconds) }
        val onlineKeys = onlineDevices.mapTo(HashSet()) { it.name.trim().lowercase().ifEmpty { it.id } }

        val bestOfflineByName = LinkedHashMap<String, DeviceEntry>()
        for (device in devices) {
            if (device.isOnlineAt(nowEpochSeconds)) continue
            val key = device.name.trim().lowercase().ifEmpty { device.id }
            if (key in onlineKeys) continue
            val existing = bestOfflineByName[key]
            if (existing == null || isNewerEntry(device, existing, nowEpochSeconds)) {
                bestOfflineByName[key] = device
            }
        }
        return (onlineDevices + bestOfflineByName.values).sortedWith(
            compareByDescending<DeviceEntry> { it.isOnlineAt(nowEpochSeconds) }
                .thenByDescending { it.lastSeen }
                .thenBy { it.name.lowercase() }
        )
    }

    private fun isNewerEntry(candidate: DeviceEntry, current: DeviceEntry, nowEpochSeconds: Long): Boolean {
        if (candidate.lastSeen != current.lastSeen) {
            return candidate.lastSeen > current.lastSeen
        }
        val candOnline = candidate.isOnlineAt(nowEpochSeconds)
        val currOnline = current.isOnlineAt(nowEpochSeconds)
        if (candOnline != currOnline) return candOnline
        return candidate.id > current.id
    }
}
