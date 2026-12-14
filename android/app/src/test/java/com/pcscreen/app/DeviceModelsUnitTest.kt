package com.pcscreen.app

import com.pcscreen.app.data.DeviceEntry
import com.pcscreen.app.data.TunnelUrlHelper
import com.pcscreen.app.data.UpdateChecker
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DeviceModelsUnitTest {

    @Test
    fun checksDeviceOnlineWindow120Seconds() {
        val dev = DeviceEntry(
            id = "b5134fa221b3ae8c",
            name = "Test-Laptop",
            agentUid = "uid",
            tunnelUrl = "https://abc.trycloudflare.com",
            lastSeen = 1000L,
            online = true,
            agentVersion = "10.2",
            platform = "Windows 10",
        )
        assertTrue(dev.isOnlineAt(1119L))
        assertFalse(dev.isOnlineAt(1120L))
        assertFalse(dev.copy(online = false).isOnlineAt(1005L))
        assertFalse(dev.copy(tunnelUrl = "").isOnlineAt(1005L))
    }

    @Test
    fun validatesSslFallbackHostsStrictly() {
        assertTrue(TunnelUrlHelper.isAllowedSslFallbackHost("abc-xyz.trycloudflare.com"))
        assertTrue(TunnelUrlHelper.isAllowedSslFallbackHost("localhost"))
        assertTrue(TunnelUrlHelper.isAllowedSslFallbackHost("127.0.0.1"))
        assertTrue(TunnelUrlHelper.isAllowedSslFallbackHost("192.168.29.103"))
        assertTrue(TunnelUrlHelper.isAllowedSslFallbackHost("10.0.0.5"))
        assertTrue(TunnelUrlHelper.isAllowedSslFallbackHost("172.16.1.2"))

        assertFalse(TunnelUrlHelper.isAllowedSslFallbackHost("evil.com"))
        assertFalse(TunnelUrlHelper.isAllowedSslFallbackHost("trycloudflare.com.evil.com"))
        assertFalse(TunnelUrlHelper.isAllowedSslFallbackHost(""))
        assertFalse(TunnelUrlHelper.isAllowedSslFallbackHost(null))
    }

    @Test
    fun sanitizesDownloadFilenames() {
        assertEquals("PCSnap_123.jpg", TunnelUrlHelper.sanitizeDownloadFilename("PCSnap_123.jpg"))
        assertEquals("secret.txt", TunnelUrlHelper.sanitizeDownloadFilename("../../etc/secret.txt"))
        assertEquals("file.zip", TunnelUrlHelper.sanitizeDownloadFilename("C:\\Users\\test\\file.zip"))
        assertEquals("download.bin", TunnelUrlHelper.sanitizeDownloadFilename("..."))
    }

    @Test
    fun parsesLatestReleaseAndComparesVersion() {
        val sampleJson = """
            {
              "tag_name": "v12",
              "assets": [
                {
                  "name": "app-debug.apk",
                  "browser_download_url": "https://github.com/gaganrathod11/pcscreen/releases/download/v12/app-debug.apk"
                }
              ]
            }
        """.trimIndent()

        val newer = UpdateChecker.parseLatestReleaseJson(sampleJson, currentVersionCode = 4)
        assertTrue(newer.available)
        assertEquals("v12", newer.latestVersion)
        assertEquals(12, newer.latestCode)
        assertTrue(newer.downloadUrl.endsWith("app-debug.apk"))

        val same = UpdateChecker.parseLatestReleaseJson(sampleJson, currentVersionCode = 12)
        assertFalse(same.available)

        assertEquals(4, UpdateChecker.parseTagVersionNumber("v4"))
        assertEquals(0, UpdateChecker.parseTagVersionNumber(""))
    }
}
