package com.pcscreen.app

import com.pcscreen.app.data.AiHistoryPair
import com.pcscreen.app.data.DeviceEntry
import com.pcscreen.app.data.FrameHeader
import com.pcscreen.app.data.TunnelUrlHelper
import com.pcscreen.app.network.AiServerResult
import com.pcscreen.app.network.ControlClient
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class DeviceModelsAndProtocolTest {

    @Test
    fun parsesExact17ByteBigEndianFrameHeader() {
        val jpegDummy = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xD9.toByte())
        val packet = ByteBuffer.allocate(FrameHeader.HEADER_BYTES + jpegDummy.size)
            .order(ByteOrder.BIG_ENDIAN)
            .putInt(0x8000002A.toInt()) // > Int.MAX_VALUE to verify unsigned u32 decoding
            .put(FrameHeader.FLAG_PATCH.toByte())
            .putShort(120)
            .putShort(240)
            .putShort(640)
            .putShort(360)
            .putShort(1920)
            .putShort(1080)
            .put(jpegDummy)
            .array()

        val header = FrameHeader.parse(packet)
        assertNotNull(header)
        header!!
        assertEquals(0x8000002AL, header.fid)
        assertFalse(header.isFull)
        assertTrue(header.isPatch)
        assertEquals(120, header.x)
        assertEquals(240, header.y)
        assertEquals(640, header.width)
        assertEquals(360, header.height)
        assertEquals(1920, header.fullWidth)
        assertEquals(1080, header.fullHeight)
    }

    @Test
    fun rejectsTruncatedFrameHeader() {
        assertNull(FrameHeader.parse(ByteArray(17))) // no JPEG payload
        assertNull(FrameHeader.parse(ByteArray(10)))
    }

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
            platform = "Windows-11",
        )
        assertTrue(dev.isOnlineAt(1119L))
        assertFalse(dev.isOnlineAt(1120L))
        assertFalse(dev.copy(online = false).isOnlineAt(1005L))
        assertFalse(dev.copy(tunnelUrl = "").isOnlineAt(1005L))
    }

    @Test
    fun convertsTunnelUrlsToWsAndHttp() {
        assertEquals(
            "wss://test.trycloudflare.com/ws/screen",
            TunnelUrlHelper.toWebSocketUrl("https://test.trycloudflare.com/", "/ws/screen"),
        )
        assertEquals(
            "https://test.trycloudflare.com/download?path=C%3A%5Ca.txt",
            TunnelUrlHelper.toHttpUrl("https://test.trycloudflare.com/", "/download?path=C%3A%5Ca.txt"),
        )
    }

    @Test
    fun buildsAndParsesControlPayloads() {
        val req = ControlClient.buildAiCommandJson(
            pin = "9999",
            text = "list files",
            history = listOf(AiHistoryPair("date", "Get-Date")),
        )
        assertEquals("ai_command", req.getString("action"))
        assertEquals("9999", req.getString("pin"))
        assertEquals(1, req.getJSONArray("history").length())

        val warn = ControlClient.parseAiResult(
            JSONObject()
                .put("command", "Restart-Computer")
                .put("risk", "warn")
                .put("reason", "Restarts PC")
        )
        assertTrue(warn is AiServerResult.WarnApprovalNeeded)

        val refuse = ControlClient.parseAiResult(
            JSONObject().put("error", "REFUSE: Dangerous wipe")
        )
        assertTrue(refuse is AiServerResult.ErrorResult && refuse.isRefusal)

        val procs = ControlClient.parseProcesses(
            JSONArray().put(
                JSONObject()
                    .put("pid", 1234)
                    .put("name", "python.exe")
                    .put("memory_mb", 42.5)
                    .put("protected", true)
            )
        )
        assertEquals(1, procs.size)
        assertTrue(procs[0].protectedProcess)
        assertEquals("python.exe", procs[0].name)
    }
}
