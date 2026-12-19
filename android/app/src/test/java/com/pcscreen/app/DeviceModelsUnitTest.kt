package com.pcscreen.app

import com.pcscreen.app.data.DeviceEntry
import com.pcscreen.app.data.DeviceListHelper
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

    @Test
    fun deduplicatesSameNameDevicesKeepingMostRecentLastSeen() {
        val now = 2000L
        val oldDead = DeviceEntry(
            id = "old_1",
            name = "Office-PC",
            agentUid = "uid",
            tunnelUrl = "https://old.trycloudflare.com",
            lastSeen = 1000L,
            online = false,
            agentVersion = "10.0",
            platform = "Windows 10",
        )
        val newerLive = oldDead.copy(
            id = "new_2",
            name = "office-pc",
            tunnelUrl = "https://new.trycloudflare.com",
            lastSeen = 1990L,
            online = true,
        )
        val otherPc = oldDead.copy(
            id = "home_3",
            name = "Home-Laptop",
            tunnelUrl = "https://home.trycloudflare.com",
            lastSeen = 1500L,
            online = false,
        )
        val result = DeviceListHelper.deduplicateByName(listOf(oldDead, otherPc, newerLive), now)
        assertEquals(2, result.size)
        assertEquals("new_2", result[0].id)
        assertEquals("home_3", result[1].id)
    }

    @Test
    fun keepsTwoSimultaneouslyOnlinePcsEvenIfSameName() {
        val now = 2000L
        val pc1 = DeviceEntry(
            id = "pc_one",
            name = "WorkPC",
            agentUid = "uid",
            tunnelUrl = "https://one.trycloudflare.com",
            lastSeen = 1995L,
            online = true,
            agentVersion = "10.2",
            platform = "Windows 10",
        )
        val pc2 = pc1.copy(
            id = "pc_two",
            tunnelUrl = "https://two.trycloudflare.com",
            lastSeen = 1990L,
        )
        val staleDup = pc1.copy(
            id = "pc_old_dead",
            tunnelUrl = "https://dead.trycloudflare.com",
            lastSeen = 1200L,
            online = false,
        )
        val result = DeviceListHelper.deduplicateByName(listOf(staleDup, pc2, pc1), now)
        assertEquals(2, result.size)
        assertEquals(listOf("pc_one", "pc_two"), result.map { it.id })
    }
}
