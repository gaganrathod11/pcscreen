package com.pcscreen.app.data

import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.provider.Settings
import androidx.core.content.FileProvider
import com.pcscreen.app.BuildConfig
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL

data class UpdateInfo(
    val available: Boolean,
    val latestVersion: String,
    val latestCode: Int,
    val downloadUrl: String,
)

sealed interface InstallResult {
    data object InstallerLaunched : InstallResult
    data object NeedsInstallPermission : InstallResult
    data class Failed(val reason: String) : InstallResult
}

object UpdateChecker {
    private const val LATEST_RELEASE_API =
        "https://api.github.com/repos/gaganrathod11/pcscreen/releases/latest"

    fun parseTagVersionNumber(tagName: String?): Int {
        if (tagName.isNullOrBlank()) return 0
        return Regex("\\d+").find(tagName)?.value?.toIntOrNull() ?: 0
    }

    fun parseLatestReleaseJson(jsonText: String, currentVersionCode: Int): UpdateInfo {
        val obj = JSONObject(jsonText)
        val tagName = obj.optString("tag_name", "").trim()
        val latestCode = parseTagVersionNumber(tagName)
        val assets = obj.optJSONArray("assets")
        var apkUrl = ""
        if (assets != null && assets.length() > 0) {
            for (i in 0 until assets.length()) {
                val asset = assets.optJSONObject(i) ?: continue
                val name = asset.optString("name", "")
                val url = asset.optString("browser_download_url", "").trim()
                if (url.isNotBlank() && (name.endsWith(".apk", ignoreCase = true) || apkUrl.isEmpty())) {
                    apkUrl = url
                    if (name.endsWith(".apk", ignoreCase = true)) break
                }
            }
        }
        val label = if (tagName.isNotBlank()) tagName else "v$latestCode"
        val available = latestCode > currentVersionCode && apkUrl.isNotBlank()
        return UpdateInfo(
            available = available,
            latestVersion = label,
            latestCode = latestCode,
            downloadUrl = apkUrl,
        )
    }

    /**
     * Checks GitHub latest release. Returns null silently on any network/rate-limit/HTTP error.
     */
    suspend fun checkForUpdate(
        currentVersionCode: Int = BuildConfig.VERSION_CODE,
    ): UpdateInfo? = withContext(Dispatchers.IO) {
        var conn: HttpURLConnection? = null
        try {
            conn = (URL(LATEST_RELEASE_API).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 6000
                readTimeout = 6000
                setRequestProperty("Accept", "application/vnd.github+json")
                setRequestProperty("User-Agent", "PCScreen-Android")
            }
            if (conn.responseCode != HttpURLConnection.HTTP_OK) {
                return@withContext null
            }
            val body = conn.inputStream.bufferedReader().use { it.readText() }
            parseLatestReleaseJson(body, currentVersionCode)
        } catch (_: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    suspend fun downloadAndInstallApk(
        context: Context,
        latestVersion: String,
        downloadUrl: String,
        onProgress: (Int) -> Unit,
    ): InstallResult = withContext(Dispatchers.IO) {
        val safeTag = TunnelUrlHelper.sanitizeDownloadFilename(latestVersion, "latest")
        val fileName = "pcscreen-$safeTag.apk"
        val updatesDir = File(context.cacheDir, "updates").apply { mkdirs() }
        updatesDir.listFiles()?.forEach { old -> old.delete() }
        val cacheApk = File(updatesDir, fileName)

        try {
            downloadWithRedirects(downloadUrl, cacheApk, onProgress)
        } catch (e: Exception) {
            return@withContext InstallResult.Failed(e.message ?: "Download failed")
        }

        // Save copy to public Downloads via MediaStore (Android 10+) or Downloads dir (Android 8-9).
        runCatching {
            saveApkToDownloads(context, cacheApk, fileName)
        }

        withContext(Dispatchers.Main) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
                !context.packageManager.canRequestPackageInstalls()
            ) {
                val permIntent = Intent(
                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:${context.packageName}"),
                ).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(permIntent)
                return@withContext InstallResult.NeedsInstallPermission
            }

            val contentUri = FileProvider.getUriForFile(
                context,
                "${context.packageName}.fileprovider",
                cacheApk,
            )
            val installIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(contentUri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(installIntent)
            InstallResult.InstallerLaunched
        }
    }

    private fun downloadWithRedirects(
        startUrl: String,
        outFile: File,
        onProgress: (Int) -> Unit,
    ) {
        var currentUrl = startUrl
        for (hop in 0 until 6) {
            val conn = (URL(currentUrl).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                instanceFollowRedirects = false
                connectTimeout = 10_000
                readTimeout = 30_000
                setRequestProperty("User-Agent", "PCScreen-Android")
            }
            try {
                val code = conn.responseCode
                if (code in 300..399) {
                    val loc = conn.getHeaderField("Location")
                        ?: throw IllegalStateException("Redirect missing Location header")
                    currentUrl = URL(URL(currentUrl), loc).toString()
                    continue
                }
                if (code != HttpURLConnection.HTTP_OK) {
                    throw IllegalStateException("HTTP $code")
                }
                val total = conn.contentLengthLong
                val buf = ByteArray(16 * 1024)
                var copied = 0L
                var lastPct = -1
                conn.inputStream.use { input ->
                    FileOutputStream(outFile).use { output ->
                        while (true) {
                            val read = input.read(buf)
                            if (read <= 0) break
                            output.write(buf, 0, read)
                            copied += read
                            if (total > 0L) {
                                val pct = ((copied * 100L) / total).toInt().coerceIn(0, 100)
                                if (pct != lastPct) {
                                    lastPct = pct
                                    onProgress(pct)
                                }
                            }
                        }
                    }
                }
                return
            } finally {
                conn.disconnect()
            }
        }
        throw IllegalStateException("Too many redirects")
    }

    private fun saveApkToDownloads(context: Context, sourceFile: File, displayName: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, displayName)
                put(MediaStore.Downloads.MIME_TYPE, "application/vnd.android.package-archive")
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val resolver = context.contentResolver
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: return
            resolver.openOutputStream(uri)?.use { out ->
                sourceFile.inputStream().use { input -> input.copyTo(out) }
            }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
        } else {
            @Suppress("DEPRECATION")
            val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
            dir.mkdirs()
            sourceFile.copyTo(File(dir, displayName), overwrite = true)
        }
    }
}
