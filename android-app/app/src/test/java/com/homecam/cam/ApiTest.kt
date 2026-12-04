package com.homecam.cam

import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recording
import com.homecam.cam.http.Broadcast
import com.homecam.cam.http.CallResult
import com.homecam.cam.http.CamApi
import com.homecam.cam.http.CamBackend
import com.homecam.cam.http.HttpServer
import com.homecam.cam.http.LiveSource
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.Socket
import java.net.URL
import java.nio.file.Files

class FakeBackend : CamBackend {
    var cfg = CamConfig()
    var enabled = false
    val dir: File = Files.createTempDirectory("api").toFile()
    val rec = Recording(Quality.HQ, 1_733_300_000_000, 1_733_300_030_000, 1000, setOf("motion"), 1_733_300_005_000)
    val file = File(dir, "x.mp4").apply { writeBytes(ByteArray(1000) { it.toByte() }) }
    override val events = Broadcast(16)
    val liveSrc = object : LiveSource {
        override val mime = "video/mp4; codecs=\"avc1.640028,mp4a.40.2\""
        override val init = "INIT".toByteArray()
        override val fragments = Broadcast(4)
    }

    override fun status() = JSONObject().put("ok", true).put("call_enabled", enabled)
    override fun config() = cfg
    override fun applyConfig(c: CamConfig) { cfg = c }
    override fun callEnabled() = enabled
    override fun setCallEnabled(enabled: Boolean) { this.enabled = enabled }
    override fun recordings(q: Quality, fromMs: Long, toMs: Long) =
        if (q == Quality.HQ && rec.endMs >= fromMs && rec.startMs <= toMs) listOf(rec) else emptyList()
    override fun recordingFile(id: String) = if (id == rec.id) file else null
    override fun thumbnail(id: String): ByteArray? = null
    override fun live(q: Quality): LiveSource? = if (q == Quality.LQ) liveSrc else null
    override fun eventsHello() = Broadcast.sse("status", status().toString())
    override fun callOffer(sdp: String) = when {
        !enabled -> CallResult.NotAllowed
        !sdp.startsWith("v=0") -> CallResult.BadSdp
        else -> CallResult.Answer("answer:$sdp")
    }
    override fun callHangup() {}
}

class ApiTest {
    private val token = "test-token-for-unit-tests"
    private val backend = FakeBackend()
    private lateinit var server: HttpServer
    private val base get() = "http://127.0.0.1:${server.localPort}"

    @Before fun up() {
        server = HttpServer(0, CamApi(backend) { token }::handle, bindAddress = InetAddress.getLoopbackAddress())
        server.start()
    }

    @After fun down() = server.stop()

    private class Res(val code: Int, val body: String, val headers: Map<String, String>)

    private fun call(method: String, path: String, body: String? = null, tok: String? = token, range: String? = null): Res {
        val c = URL(base + path).openConnection() as HttpURLConnection
        c.requestMethod = method
        if (tok != null) c.setRequestProperty("X-Cam-Token", tok)
        if (range != null) c.setRequestProperty("Range", range)
        if (body != null) {
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/json")
            c.outputStream.use { it.write(body.toByteArray()) }
        }
        val code = c.responseCode
        val stream: InputStream? = if (code < 400) c.inputStream else c.errorStream
        val text = stream?.use { it.readBytes().toString(Charsets.ISO_8859_1) } ?: ""
        val headers = c.headerFields.filterKeys { it != null }.mapKeys { it.key.lowercase() }.mapValues { it.value.first() }
        return Res(code, text, headers)
    }

    @Test fun requiresToken() {
        assertEquals(401, call("GET", "/status", tok = null).code)
        assertEquals(401, call("GET", "/status", tok = "wrong").code)
        assertEquals(200, call("GET", "/status").code)
        // 쿼리 문자열의 토큰은 받지 않는다.
        assertEquals(401, call("GET", "/status?token=$token", tok = null).code)
    }

    @Test fun refusesAllWhenTokenNotSet() {
        val s = HttpServer(0, CamApi(backend) { "" }::handle, bindAddress = InetAddress.getLoopbackAddress()).apply { start() }
        try {
            val c = URL("http://127.0.0.1:${s.localPort}/status").openConnection() as HttpURLConnection
            c.setRequestProperty("X-Cam-Token", "")
            assertEquals(503, c.responseCode)
        } finally { s.stop() }
    }

    @Test fun configGetAndPartialPut() {
        assertEquals(64.0, JSONObject(call("GET", "/config").body).getDouble("total_quota_gb"), 0.0)
        val r = call("PUT", "/config", """{"motion_sensitivity":70}""")
        assertEquals(200, r.code)
        assertEquals(70, JSONObject(r.body).getInt("motion_sensitivity"))
        assertEquals(70, backend.cfg.motionSensitivity)
        assertEquals(1, JSONObject(r.body).getInt("version"))
        // 읽어 간 version이 낡았으면 409
        assertEquals(409, call("PUT", "/config", """{"version":0,"fps":15}""").code)
        assertEquals(200, call("PUT", "/config", """{"version":1,"fps":15}""").code)
        assertEquals(2, backend.cfg.version)
        val bad = call("PUT", "/config", """{"fps":99}""")
        assertEquals(400, bad.code)
        assertEquals("out_of_range:fps", JSONObject(bad.body).getString("error"))
        assertEquals(400, call("PUT", "/config", "not json").code)
        assertEquals(70, backend.cfg.motionSensitivity)
    }

    @Test fun callEnableAndOffer() {
        assertEquals(403, call("POST", "/call/offer", """{"sdp":"v=0"}""").code)
        assertEquals(400, call("PUT", "/call-enable", """{"enabled":"yes"}""").code)
        val r = call("PUT", "/call-enable", """{"enabled":true}""")
        assertEquals("""{"enabled":true}""", r.body)
        val o = call("POST", "/call/offer", """{"sdp":"v=0"}""")
        assertEquals(200, o.code)
        assertEquals("answer:v=0", JSONObject(o.body).getString("sdp"))
        // IFV-01: SDP 형식 오류와 빈 SDP, JSON 오류는 400
        val bad = call("POST", "/call/offer", """{"sdp":"garbage"}""")
        assertEquals(400, bad.code)
        assertEquals("bad_sdp", JSONObject(bad.body).getString("error"))
        assertEquals(400, call("POST", "/call/offer", """{"sdp":""}""").code)
        assertEquals(400, call("POST", "/call/offer", "not json").code)
    }

    @Test fun recordingsListAndRangeDownload() {
        val list = JSONObject(call("GET", "/recordings?q=hq&from=0&to=9999999999999").body)
        val item = list.getJSONArray("items").getJSONObject(0)
        assertEquals(backend.rec.id, item.getString("id"))
        assertEquals("motion", item.getJSONArray("triggers").getString(0))
        assertEquals("ev_1733300005000", item.getString("event_id"))
        assertEquals(400, call("GET", "/recordings?q=xx").code)

        val full = call("GET", "/recordings/${backend.rec.id}.mp4")
        assertEquals(200, full.code)
        assertEquals(1000, full.body.length)
        assertEquals("bytes", full.headers["accept-ranges"])

        val part = call("GET", "/recordings/${backend.rec.id}.mp4", range = "bytes=10-19")
        assertEquals(206, part.code)
        assertEquals("bytes 10-19/1000", part.headers["content-range"])
        assertEquals((10..19).map { it.toChar() }.joinToString(""), part.body)

        assertEquals(416, call("GET", "/recordings/${backend.rec.id}.mp4", range = "bytes=5000-").code)
        assertEquals(404, call("GET", "/recordings/../../secrets.mp4").code)
        assertEquals(404, call("GET", "/recordings/lq_1_2.mp4").code)
    }

    @Test fun parseRangeVariants() {
        assertEquals(0L to 99L, HttpServer.parseRange("bytes=0-", 100))
        assertEquals(90L to 99L, HttpServer.parseRange("bytes=-10", 100))
        assertEquals(5L to 99L, HttpServer.parseRange("bytes=5-500", 100))
        assertEquals(HttpServer.INVALID_RANGE, HttpServer.parseRange("bytes=100-", 100))
        assertNull(HttpServer.parseRange("bytes=0-1,5-6", 100))
    }

    /** 스트림 응답은 chunked라 소켓으로 직접 읽어 앞부분만 확인한다. */
    private fun rawStream(path: String, readUntil: String): String {
        Socket("127.0.0.1", server.localPort).use { s ->
            s.soTimeout = 5_000
            s.getOutputStream().write("GET $path HTTP/1.1\r\nHost: x\r\nX-Cam-Token: $token\r\n\r\n".toByteArray())
            val sb = StringBuilder()
            val input = s.getInputStream()
            while (!sb.contains(readUntil)) {
                val c = input.read()
                if (c < 0) break
                sb.append(c.toChar())
            }
            return sb.toString()
        }
    }

    @Test fun eventStreamSendsStatusThenDetect() {
        Thread {
            Thread.sleep(300)
            backend.events.publish(Broadcast.sse("detect", """{"type":"motion","seq":1}"""))
        }.start()
        val text = rawStream("/events/stream", "\"seq\":1")
        assertTrue(text.startsWith("HTTP/1.1 200"))
        assertTrue(text.contains("text/event-stream"))
        assertTrue(text.contains("event: status"))
        assertTrue(text.contains("event: detect"))
    }

    @Test fun liveSendsInitThenFragmentsFromKeyframe() {
        Thread {
            Thread.sleep(300)
            backend.liveSrc.fragments.publish("MIDGOP".toByteArray(), key = false)
            backend.liveSrc.fragments.publish("FRAG1".toByteArray(), key = true)
            backend.liveSrc.fragments.publish("FRAG2".toByteArray(), key = false)
        }.start()
        val text = rawStream("/live?q=lq", "FRAG2")
        assertTrue(text.contains("X-Codecs: avc1.640028,mp4a.40.2"))
        assertTrue(text.indexOf("INIT") < text.indexOf("FRAG1"))
        assertTrue(!text.contains("MIDGOP"))
        assertEquals(503, call("GET", "/live?q=hq").code)
    }
}
