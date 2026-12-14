package com.pcscreen.app.network

import android.app.DownloadManager
import android.content.Context
import android.net.Uri
import android.os.Environment
import com.pcscreen.app.data.TunnelUrlHelper
import java.net.URLEncoder

object FileDownloader {

    /**
     * Enqueues download via /download?path=... or /download_zip?path=... (no ?pin=, per server.py contract).
     */
    fun enqueueDownload(
        context: Context,
        tunnelUrl: String,
        remotePath: String,
        displayFileName: String,
        isFolderZip: Boolean = false,
    ): Result<Long> {
        return runCatching {
            val encodedPath = URLEncoder.encode(remotePath, Charsets.UTF_8.name())
            val endpoint = if (isFolderZip) "/download_zip?path=$encodedPath" else "/download?path=$encodedPath"
            val fullUrl = TunnelUrlHelper.toHttpUrl(tunnelUrl, endpoint)
            val saveName = if (isFolderZip && !displayFileName.endsWith(".zip", ignoreCase = true)) {
                "$displayFileName.zip"
            } else {
                displayFileName
            }

            val req = DownloadManager.Request(Uri.parse(fullUrl))
                .setTitle(saveName)
                .setDescription("Downloading from PC")
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, saveName)

            val dm = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            dm.enqueue(req)
        }
    }
}
