package com.pcscreen.app.ui.viewer

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.DownloadManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.Message
import android.provider.MediaStore
import android.util.Base64
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.DownloadListener
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.SslErrorHandler
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.pcscreen.app.data.TunnelUrlHelper
import com.pcscreen.app.ui.theme.TerminalColors
import java.util.concurrent.atomic.AtomicReference
import org.json.JSONObject
import java.io.File

private enum class PageStatus {
    LOADING,
    CONNECTED,
    ERROR,
}

private class BlobDownloadBridge(
    private val context: Context,
    private val onFullscreenChanged: (Boolean) -> Unit,
) {
    private val mainHandler = Handler(Looper.getMainLooper())

    @JavascriptInterface
    fun setFullscreen(enabled: Boolean) {
        Log.d("PCScreenFS", "JS AndroidBridge.setFullscreen($enabled)")
        mainHandler.post { onFullscreenChanged(enabled) }
    }

    @JavascriptInterface
    fun saveBlobAsBase64(filename: String?, mimeType: String?, base64Data: String?) {
        if (base64Data.isNullOrBlank()) return
        val bytes = try {
            Base64.decode(base64Data, Base64.DEFAULT)
        } catch (_: IllegalArgumentException) {
            return
        }
        val cleanMime = mimeType?.takeIf { it.contains("/") } ?: "application/octet-stream"
        val extFallback = when {
            cleanMime.contains("jpeg", true) -> "snap.jpg"
            cleanMime.contains("png", true) -> "snap.png"
            cleanMime.contains("webm", true) -> "recording.webm"
            cleanMime.contains("mp4", true) -> "recording.mp4"
            cleanMime.contains("text", true) -> "log.txt"
            else -> "download.bin"
        }
        val safeName = TunnelUrlHelper.sanitizeDownloadFilename(filename, extFallback)

        val savedOk = runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, safeName)
                    put(MediaStore.Downloads.MIME_TYPE, cleanMime)
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                val resolver = context.contentResolver
                val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                    ?: error("Failed to create MediaStore download entry")
                resolver.openOutputStream(uri)?.use { it.write(bytes) }
                    ?: error("Failed to open download output stream")
                values.clear()
                values.put(MediaStore.Downloads.IS_PENDING, 0)
                resolver.update(uri, values, null, null)
            } else {
                @Suppress("DEPRECATION")
                val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                dir.mkdirs()
                File(dir, safeName).writeBytes(bytes)
            }
        }.isSuccess

        mainHandler.post {
            val msg = if (savedOk) "Saved $safeName to Downloads" else "Failed to save $safeName"
            Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
        }
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
fun ViewerScreen(
    deviceName: String,
    tunnelUrl: String,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val targetUrl = remember(tunnelUrl) { TunnelUrlHelper.normalizeHttpsUrl(tunnelUrl) }

    var pageStatus by remember { mutableStateOf(PageStatus.LOADING) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var canGoBack by remember { mutableStateOf(false) }
    var webViewRef by remember { mutableStateOf<WebView?>(null) }

    var customView by remember { mutableStateOf<View?>(null) }
    var customViewCallback by remember { mutableStateOf<WebChromeClient.CustomViewCallback?>(null) }
    var nativeFullscreen by remember { mutableStateOf(false) }
    val isFullscreen = customView != null || nativeFullscreen
    val rootComposeView = LocalView.current

    var pendingFileCallback by remember { mutableStateOf<ValueCallback<Array<Uri>>?>(null) }
    val pendingPermissionRequest = remember { AtomicReference<PermissionRequest?>(null) }
    val uiHandler = remember { Handler(Looper.getMainLooper()) }

    val fileChooserLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val cb = pendingFileCallback
        pendingFileCallback = null
        if (cb == null) return@rememberLauncherForActivityResult

        val data = result.data
        val uris: Array<Uri>? = if (result.resultCode == Activity.RESULT_OK && data != null) {
            val clip = data.clipData
            if (clip != null && clip.itemCount > 0) {
                Array(clip.itemCount) { i -> clip.getItemAt(i).uri }
            } else {
                WebChromeClient.FileChooserParams.parseResult(result.resultCode, data)
            }
        } else {
            null
        }
        cb.onReceiveValue(uris)
    }

    val audioPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission(),
    ) { granted ->
        uiHandler.post {
            val req = pendingPermissionRequest.getAndSet(null) ?: return@post
            runCatching {
                if (granted) req.grant(req.resources) else req.deny()
            }
        }
    }

    BackHandler(enabled = isFullscreen || canGoBack) {
        when {
            customView != null -> {
                customViewCallback?.onCustomViewHidden()
                nativeFullscreen = false
            }
            nativeFullscreen -> {
                nativeFullscreen = false
                webViewRef?.evaluateJavascript(
                    "if (typeof viewer !== 'undefined' && viewer.classList.contains('fullscreen')) toggleFullscreen();",
                    null,
                )
            }
            webViewRef?.canGoBack() == true -> webViewRef?.goBack()
        }
    }

    DisposableEffect(isFullscreen, rootComposeView) {
        val activity = context as? Activity
        val window = activity?.window
        val controller = window?.let { WindowCompat.getInsetsController(it, rootComposeView) }
        if (controller != null) {
            controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            if (isFullscreen) {
                WindowCompat.setDecorFitsSystemWindows(window, false)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    window.attributes = window.attributes.apply {
                        layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                    }
                }
                controller.hide(WindowInsetsCompat.Type.systemBars())
                activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            } else {
                activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    window.attributes = window.attributes.apply {
                        layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_DEFAULT
                    }
                }
                controller.show(WindowInsetsCompat.Type.systemBars())
                WindowCompat.setDecorFitsSystemWindows(window, true)
            }
        }
        onDispose {
            if (activity != null && window != null && controller != null && isFullscreen) {
                activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    window.attributes = window.attributes.apply {
                        layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_DEFAULT
                    }
                }
                controller.show(WindowInsetsCompat.Type.systemBars())
                WindowCompat.setDecorFitsSystemWindows(window, true)
            }
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            pendingFileCallback?.onReceiveValue(null)
            pendingFileCallback = null
            pendingPermissionRequest.getAndSet(null)?.let { stale ->
                runCatching { stale.deny() }
            }
            customViewCallback?.onCustomViewHidden()
            webViewRef?.apply {
                stopLoading()
                onPause()
                destroy()
            }
            webViewRef = null
        }
    }

    Box(modifier = Modifier.fillMaxSize().background(Color.Black)) {
    Scaffold(
        containerColor = TerminalColors.Bg,
        contentWindowInsets = if (isFullscreen) WindowInsets(0, 0, 0, 0) else androidx.compose.material3.ScaffoldDefaults.contentWindowInsets,
        topBar = {
            if (!isFullscreen) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(TerminalColors.Surface)
                        .padding(horizontal = 6.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    IconButton(onClick = {
                        val wv = webViewRef
                        if (wv != null && wv.canGoBack()) {
                            wv.goBack()
                        } else {
                            onBack()
                        }
                    }) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = "Back",
                            tint = TerminalColors.Accent,
                        )
                    }

                    Text(
                        text = deviceName,
                        color = TerminalColors.TextPrimary,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        fontSize = 15.sp,
                        modifier = Modifier.weight(1f),
                    )

                    val dotColor = when (pageStatus) {
                        PageStatus.CONNECTED -> TerminalColors.Accent
                        PageStatus.LOADING -> TerminalColors.Warn
                        PageStatus.ERROR -> TerminalColors.Error
                    }
                    Box(
                        modifier = Modifier
                            .size(10.dp)
                            .clip(CircleShape)
                            .background(dotColor),
                    )
                    Spacer(Modifier.width(4.dp))
                    IconButton(onClick = {
                        loadError = null
                        pageStatus = PageStatus.LOADING
                        webViewRef?.reload()
                    }) {
                        Icon(
                            imageVector = Icons.Filled.Refresh,
                            contentDescription = "Reload",
                            tint = TerminalColors.TextMuted,
                        )
                    }
                }
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .then(if (isFullscreen) Modifier else Modifier.padding(padding))
                .background(Color.Black),
        ) {
            if (targetUrl.isBlank()) {
                ErrorOverlay(
                    message = "Device has no active tunnel URL.",
                    onRetry = onBack,
                    retryLabel = "BACK TO DEVICES",
                )
            } else {
                AndroidView(
                    modifier = Modifier.fillMaxSize(),
                    factory = { ctx ->
                        WebView(ctx).apply {
                            layoutParams = ViewGroup.LayoutParams(
                                ViewGroup.LayoutParams.MATCH_PARENT,
                                ViewGroup.LayoutParams.MATCH_PARENT,
                            )
                            setBackgroundColor(android.graphics.Color.BLACK)

                            settings.apply {
                                javaScriptEnabled = true
                                domStorageEnabled = true
                                allowFileAccess = true
                                allowContentAccess = true
                                mediaPlaybackRequiresUserGesture = false
                                useWideViewPort = true
                                loadWithOverviewMode = true
                                setSupportZoom(true)
                                builtInZoomControls = true
                                displayZoomControls = false
                                setSupportMultipleWindows(false)
                                javaScriptCanOpenWindowsAutomatically = true
                                mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
                            }

                            addJavascriptInterface(
                                BlobDownloadBridge(ctx.applicationContext) { enabled ->
                                    nativeFullscreen = enabled
                                },
                                "AndroidBridge",
                            )
                            CookieManager.getInstance().setAcceptCookie(true)
                            CookieManager.getInstance().setAcceptThirdPartyCookies(this, true)

                            setDownloadListener(DownloadListener { url, userAgent, contentDisposition, mimetype, _ ->
                                if (url.isNullOrBlank()) return@DownloadListener
                                val guessedName = URLUtil.guessFileName(url, contentDisposition, mimetype)
                                if (url.startsWith("blob:", ignoreCase = true)) {
                                    val safeUrlJson = JSONObject.quote(url)
                                    val safeFallbackJson = JSONObject.quote(guessedName)
                                    val js = """
                                        (async () => {
                                            try {
                                                const u = $safeUrlJson;
                                                const anchor = Array.from(document.querySelectorAll('a[download]')).find(a => a.href === u);
                                                const name = (anchor && anchor.getAttribute('download')) || $safeFallbackJson;
                                                const resp = await fetch(u);
                                                const blob = await resp.blob();
                                                const reader = new FileReader();
                                                reader.onload = () => {
                                                    const parts = String(reader.result || '').split(',');
                                                    if (parts.length > 1) {
                                                        AndroidBridge.saveBlobAsBase64(name, blob.type || '', parts[1]);
                                                    }
                                                };
                                                reader.readAsDataURL(blob);
                                            } catch (e) {}
                                        })();
                                    """.trimIndent()
                                    evaluateJavascript(js, null)
                                } else {
                                    enqueueHttpDownload(ctx, url, userAgent, guessedName)
                                }
                            })

                            webViewClient = object : WebViewClient() {
                                override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
                                    pageStatus = PageStatus.LOADING
                                    loadError = null
                                    canGoBack = view?.canGoBack() == true
                                }

                                override fun onPageFinished(view: WebView?, url: String?) {
                                    if (loadError == null) {
                                        pageStatus = PageStatus.CONNECTED
                                    }
                                    canGoBack = view?.canGoBack() == true
                                }

                                override fun doUpdateVisitedHistory(
                                    view: WebView?,
                                    url: String?,
                                    isReload: Boolean,
                                ) {
                                    canGoBack = view?.canGoBack() == true
                                }

                                override fun onReceivedError(
                                    view: WebView?,
                                    request: WebResourceRequest?,
                                    error: WebResourceError?,
                                ) {
                                    if (request?.isForMainFrame == true) {
                                        pageStatus = PageStatus.ERROR
                                        loadError = error?.description?.toString()
                                            ?.ifBlank { "Unable to reach PC dashboard" }
                                            ?: "Unable to reach PC dashboard"
                                    }
                                }

                                @SuppressLint("WebViewClientOnReceivedSslError")
                                override fun onReceivedSslError(
                                    view: WebView?,
                                    handler: SslErrorHandler?,
                                    error: SslError?,
                                ) {
                                    val host = runCatching { Uri.parse(error?.url).host }.getOrNull()
                                    if (TunnelUrlHelper.isAllowedSslFallbackHost(host)) {
                                        handler?.proceed()
                                    } else {
                                        handler?.cancel()
                                        pageStatus = PageStatus.ERROR
                                        loadError = "Untrusted SSL certificate for host: ${host ?: "unknown"}"
                                    }
                                }
                            }

                            webChromeClient = object : WebChromeClient() {
                                override fun onShowCustomView(view: View?, callback: CustomViewCallback?) {
                                    Log.d("PCScreenFS", "WebChromeClient.onShowCustomView called view=${view != null}")
                                    if (customView != null) {
                                        callback?.onCustomViewHidden()
                                        return
                                    }
                                    customView = view
                                    customViewCallback = callback
                                    nativeFullscreen = true
                                }

                                override fun onHideCustomView() {
                                    Log.d("PCScreenFS", "WebChromeClient.onHideCustomView called")
                                    customView = null
                                    customViewCallback?.onCustomViewHidden()
                                    customViewCallback = null
                                    nativeFullscreen = false
                                }

                                override fun onCreateWindow(
                                    view: WebView?,
                                    isDialog: Boolean,
                                    isUserGesture: Boolean,
                                    resultMsg: Message?,
                                ): Boolean {
                                    val transport = resultMsg?.obj as? WebView.WebViewTransport ?: return false
                                    val temp = WebView(ctx).apply {
                                        webViewClient = object : WebViewClient() {
                                            override fun shouldOverrideUrlLoading(
                                                v: WebView?,
                                                request: WebResourceRequest?,
                                            ): Boolean {
                                                val target = request?.url?.toString()
                                                if (!target.isNullOrBlank()) {
                                                    view?.loadUrl(target)
                                                }
                                                destroy()
                                                return true
                                            }
                                        }
                                    }
                                    transport.webView = temp
                                    resultMsg.sendToTarget()
                                    return true
                                }

                                override fun onShowFileChooser(
                                    webView: WebView?,
                                    filePathCallback: ValueCallback<Array<Uri>>?,
                                    fileChooserParams: FileChooserParams?,
                                ): Boolean {
                                    pendingFileCallback?.onReceiveValue(null)
                                    pendingFileCallback = filePathCallback
                                    val intent = runCatching { fileChooserParams?.createIntent() }.getOrNull()
                                        ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                                            addCategory(Intent.CATEGORY_OPENABLE)
                                            type = "*/*"
                                        }
                                    return try {
                                        fileChooserLauncher.launch(intent)
                                        true
                                    } catch (_: Exception) {
                                        pendingFileCallback?.onReceiveValue(null)
                                        pendingFileCallback = null
                                        false
                                    }
                                }

                                override fun onPermissionRequest(request: PermissionRequest?) {
                                    if (request == null) return
                                    uiHandler.post {
                                        val wantsAudio = request.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
                                        if (!wantsAudio) {
                                            runCatching { request.grant(request.resources) }
                                            return@post
                                        }
                                        val granted = ContextCompat.checkSelfPermission(
                                            ctx,
                                            Manifest.permission.RECORD_AUDIO,
                                        ) == PackageManager.PERMISSION_GRANTED
                                        if (granted) {
                                            runCatching { request.grant(request.resources) }
                                        } else {
                                            pendingPermissionRequest.getAndSet(request)?.let { stale ->
                                                runCatching { stale.deny() }
                                            }
                                            audioPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                                        }
                                    }
                                }

                                override fun onPermissionRequestCanceled(request: PermissionRequest?) {
                                    uiHandler.post {
                                        val pending = pendingPermissionRequest.get()
                                        if (pending != null && (request == null || pending == request)) {
                                            pendingPermissionRequest.compareAndSet(pending, null)
                                        }
                                    }
                                }
                            }

                            webViewRef = this
                            loadUrl(targetUrl)
                        }
                    },
                )

                if (pageStatus == PageStatus.LOADING && loadError == null) {
                    CircularProgressIndicator(
                        color = TerminalColors.Accent,
                        modifier = Modifier.align(Alignment.Center),
                    )
                }

                if (loadError != null) {
                    ErrorOverlay(
                        message = loadError!!,
                        onRetry = {
                            loadError = null
                            pageStatus = PageStatus.LOADING
                            webViewRef?.reload()
                        },
                        retryLabel = "RETRY",
                    )
                }
            }
        }
    }

    val fsView = customView
    if (fsView != null) {
        key(fsView) {
            AndroidView(
                modifier = Modifier
                    .fillMaxSize()
                    .background(Color.Black),
                factory = { ctx ->
                    FrameLayout(ctx).apply {
                        layoutParams = ViewGroup.LayoutParams(
                            ViewGroup.LayoutParams.MATCH_PARENT,
                            ViewGroup.LayoutParams.MATCH_PARENT,
                        )
                        (fsView.parent as? ViewGroup)?.removeView(fsView)
                        addView(
                            fsView,
                            FrameLayout.LayoutParams(
                                ViewGroup.LayoutParams.MATCH_PARENT,
                                ViewGroup.LayoutParams.MATCH_PARENT,
                            ),
                        )
                    }
                },
                update = { container ->
                    if (fsView.parent !== container) {
                        (fsView.parent as? ViewGroup)?.removeView(fsView)
                        container.removeAllViews()
                        container.addView(
                            fsView,
                            FrameLayout.LayoutParams(
                                ViewGroup.LayoutParams.MATCH_PARENT,
                                ViewGroup.LayoutParams.MATCH_PARENT,
                            ),
                        )
                    }
                },
            )
        }
    }
    }
}

private fun enqueueHttpDownload(
    context: Context,
    url: String,
    userAgent: String?,
    filename: String,
) {
    val safeName = TunnelUrlHelper.sanitizeDownloadFilename(filename, "download.bin")
    runCatching {
        val req = DownloadManager.Request(Uri.parse(url))
            .setTitle(safeName)
            .setDescription("Downloading from PC")
            .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, safeName)

        val cookie = CookieManager.getInstance().getCookie(url)
        if (!cookie.isNullOrBlank()) req.addRequestHeader("Cookie", cookie)
        if (!userAgent.isNullOrBlank()) req.addRequestHeader("User-Agent", userAgent)

        val dm = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        dm.enqueue(req)
    }.onSuccess {
        Toast.makeText(context, "Downloading $safeName...", Toast.LENGTH_SHORT).show()
    }.onFailure { err ->
        Toast.makeText(context, "Download failed: ${err.message}", Toast.LENGTH_LONG).show()
    }
}

@Composable
private fun ErrorOverlay(
    message: String,
    onRetry: () -> Unit,
    retryLabel: String,
) {
    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(TerminalColors.Bg.copy(alpha = 0.94f))
            .padding(24.dp),
        contentAlignment = Alignment.Center,
    ) {
        Surface(
            color = TerminalColors.Surface,
            shape = RoundedCornerShape(12.dp),
            border = BorderStroke(1.dp, TerminalColors.Error.copy(alpha = 0.6f)),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(
                modifier = Modifier.padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = "CONNECTION ERROR",
                    color = TerminalColors.Error,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    fontSize = 14.sp,
                )
                Text(
                    text = message,
                    color = TerminalColors.TextPrimary,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 12.sp,
                )
                Spacer(Modifier.height(4.dp))
                Button(
                    onClick = onRetry,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = TerminalColors.Accent,
                        contentColor = TerminalColors.Bg,
                    ),
                ) {
                    Text(
                        text = retryLabel,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
        }
    }
}
