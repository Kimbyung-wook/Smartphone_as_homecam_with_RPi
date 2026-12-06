package com.homecam.cam

import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.FocusSupport
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recording
import com.homecam.cam.core.UpdateStage
import com.homecam.cam.core.UpdateState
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
import java.security.MessageDigest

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
    var lensList: List<LensInfo>? = Lenses.build(LensTest.S21_LIKE)
    override fun lenses() = lensList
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
    override val update = UpdateState(300) // 지금 0.3.0
    override fun updateApkFile() = File(dir, "update.apk")
    var installed: File? = null
    override fun installUpdate(apk: File) { installed = apk }
}

class ApiTest {
    private val token = "test-token-for-unit-tests"
    private val backend = FakeBackend()
    private lateinit var server: HttpServer
    private val base get() = "http://127.0.0.1:${server.localPort}"

    @Before fun up() {
        server = HttpServer(
            0, CamApi(backend, { token })::handle, bindAddress = InetAddress.getLoopbackAddress(),
            streamBodyPaths = setOf("/update/apk"),
        )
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
        val s = HttpServer(0, CamApi(backend, { "" })::handle, bindAddress = InetAddress.getLoopbackAddress()).apply { start() }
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

    @Test fun lensListAndSelection() {
        val l = JSONObject(call("GET", "/lenses").body).getJSONArray("lenses")
        assertEquals("cam-0", l.getJSONObject(1).getString("id"))
        assertTrue(l.getJSONObject(1).getBoolean("default"))
        assertEquals("ultrawide", l.getJSONObject(0).getString("kind"))
        // 목록에 없는 렌즈, 형식이 틀린 렌즈
        assertEquals("lens_unknown", JSONObject(call("PUT", "/config", """{"lens_id":"cam-9"}""").body).getString("error"))
        assertEquals(400, call("PUT", "/config", """{"lens_id":"CAM 0"}""").code)
        // 줌은 고른 렌즈 범위 안에서만
        assertEquals("out_of_range:zoom", JSONObject(call("PUT", "/config", """{"lens_id":"cam-52","zoom":1.0}""").body).getString("error"))
        assertEquals(200, call("PUT", "/config", """{"zoom":4.0}""").code)
        // 렌즈만 바꾸면 줌은 1.0을 새 렌즈 범위에 맞춘 값으로 돌아간다
        val r = JSONObject(call("PUT", "/config", """{"lens_id":"cam-52"}""").body)
        assertEquals("cam-52", r.getString("lens_id"))
        assertEquals(10.0, r.getDouble("zoom"), 0.0)
        assertEquals(200, call("PUT", "/config", """{"lens_id":"","zoom":2.0}""").code)
        assertEquals(2.0, backend.cfg.zoom, 0.0)
        // 초점(CAM-12): 지원하는 렌즈에서만 point·far. 렌즈를 바꿔 지원하지 않게 되면 auto로
        backend.lensList = Lenses.build(LensTest.S21_LIKE).map {
            it.copy(focus = if (it.id == "cam-0") FocusSupport(1, true, true) else FocusSupport(0, false, false))
        }
        assertEquals(200, call("PUT", "/config", """{"lens_id":"cam-0","focus_mode":"point","focus_x":0.2,"focus_y":0.8}""").code)
        assertEquals("point", backend.cfg.focusMode)
        assertEquals("focus_unsupported", JSONObject(call("PUT", "/config", """{"lens_id":"cam-52","focus_mode":"far"}""").body).getString("error"))
        assertEquals("out_of_range:focus_x", JSONObject(call("PUT", "/config", """{"focus_x":2}""").body).getString("error"))
        val moved = JSONObject(call("PUT", "/config", """{"lens_id":"cam-52"}""").body)
        assertEquals("auto", moved.getString("focus_mode"))
        assertEquals(0.2, moved.getDouble("focus_x"), 0.0)
        // 렌즈 시험 중
        backend.lensList = null
        assertEquals(200, call("PUT", "/config", """{"focus_mode":"auto"}""").code)
        assertEquals(503, call("PUT", "/config", """{"focus_mode":"point"}""").code)
        assertEquals(503, call("GET", "/lenses").code)
        assertEquals(503, call("PUT", "/config", """{"zoom":1.0}""").code)
        assertEquals(200, call("PUT", "/config", """{"fps":20}""").code)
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

    /**
     * 서버를 멈추면(Wi-Fi 주소가 바뀌어 다시 열 때, 서비스 중지) 스트림을 보내던 스레드가 interrupt를 받는다.
     * 잡지 않은 예외로 올라가면 앱 프로세스가 죽는다(0.3.7 실기 `last_crash` InterruptedException, Broadcast.pump).
     */
    @Test fun stoppingServerWithOpenStreamsDoesNotCrash() {
        val uncaught = java.util.Collections.synchronizedList(ArrayList<Throwable>())
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, e -> uncaught.add(e) }
        try {
            val socks = (1..3).map {
                Socket("127.0.0.1", server.localPort).apply {
                    soTimeout = 5_000
                    getOutputStream().write("GET /events/stream HTTP/1.1\r\nHost: x\r\nX-Cam-Token: $token\r\n\r\n".toByteArray())
                }
            }
            // 첫 status 이벤트를 받을 때까지 기다린다(pump가 poll에서 기다리는 상태)
            for (s in socks) {
                val sb = StringBuilder()
                val input = s.getInputStream()
                while (!sb.contains("event: status")) {
                    val c = input.read()
                    if (c < 0) break
                    sb.append(c.toChar())
                }
            }
            Thread.sleep(200)
            server.stop()
            Thread.sleep(500)
            socks.forEach { it.close() }
            assertEquals("uncaught: $uncaught", 0, uncaught.size)
            assertEquals(0, backend.events.count)
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(prev)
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

    // ---- 앱 업데이트(IFC-12) ----

    private fun sha256(b: ByteArray) = MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }

    private fun offerJson(version: String, code: Int, size: Long, sha: String) =
        """{"version":"$version","version_code":$code,"build_date":"2026-12-05","size":$size,"sha256":"$sha"}"""

    private fun putApk(bytes: ByteArray, sha: String?, tok: String? = token): Res {
        val c = URL("$base/update/apk").openConnection() as HttpURLConnection
        c.requestMethod = "PUT"
        if (tok != null) c.setRequestProperty("X-Cam-Token", tok)
        if (sha != null) c.setRequestProperty("X-Update-Sha256", sha)
        c.setRequestProperty("Content-Type", "application/vnd.android.package-archive")
        c.doOutput = true
        c.setFixedLengthStreamingMode(bytes.size.toLong())
        c.outputStream.use { it.write(bytes) }
        val code = c.responseCode
        val text = (if (code < 400) c.inputStream else c.errorStream)?.use { it.readBytes().toString(Charsets.UTF_8) } ?: ""
        return Res(code, text, emptyMap())
    }

    @Test fun updateOfferChecksFieldsAndVersion() {
        val sha = "a".repeat(64)
        assertEquals(400, call("PUT", "/update/offer", offerJson("0.4", 400, 10, sha)).code)
        assertTrue(call("PUT", "/update/offer", offerJson("0.4.0", 401, 10, sha)).body.contains("update_bad_version_code"))
        assertTrue(call("PUT", "/update/offer", offerJson("0.4.0", 400, 0, sha)).body.contains("update_bad_size"))
        assertTrue(call("PUT", "/update/offer", offerJson("0.4.0", 400, 10, "xyz")).body.contains("update_bad_sha256"))
        assertEquals(405, call("GET", "/update/offer").code)
        assertEquals(UpdateStage.NONE, backend.update.stage)

        val same = call("PUT", "/update/offer", offerJson("0.3.0", 300, 10, sha))
        assertEquals(200, same.code)
        assertEquals("up_to_date", JSONObject(same.body).getString("state"))
        assertEquals(UpdateStage.NONE, backend.update.stage)

        val newer = call("PUT", "/update/offer", offerJson("0.4.0", 400, 10, sha.uppercase()))
        assertEquals("offered", JSONObject(newer.body).getString("state"))
        assertEquals(UpdateStage.OFFERED, backend.update.stage)
        assertEquals(sha, backend.update.offer?.sha256)
    }

    @Test fun updateApkOnlyAfterPersonRequestsAndHashMatches() {
        // 메모리 본문 한도(1MB)보다 큰 APK도 스트림으로 받는다.
        val apk = ByteArray(3_000_000) { (it * 31).toByte() }
        val sha = sha256(apk)
        call("PUT", "/update/offer", offerJson("0.4.0", 400, apk.size.toLong(), sha))

        // 사람이 누르기 전에는 받지 않는다.
        val early = putApk(ByteArray(10), sha)
        assertEquals(409, early.code)
        assertTrue(early.body.contains("update_not_requested"))

        assertTrue(backend.update.request())
        assertEquals(401, putApk(ByteArray(10), sha, tok = "wrong").code)
        assertEquals(UpdateStage.REQUESTED, backend.update.stage)

        // 크기나 해시 헤더가 제안과 다르면 거절
        assertTrue(putApk(ByteArray(10), sha).body.contains("update_mismatch"))
        assertEquals(UpdateStage.REQUESTED, backend.update.stage)

        // 헤더는 맞지만 내용이 다르면 받은 뒤 지우고 실패
        val bad = apk.copyOf().also { it[123] = (it[123] + 1).toByte() }
        val r = putApk(bad, sha)
        assertEquals(400, r.code)
        assertTrue(r.body.contains("update_mismatch"))
        assertEquals(UpdateStage.FAILED, backend.update.stage)
        assertTrue(!backend.updateApkFile().exists())
        assertNull(backend.installed)

        // 다시 눌러야 받는다
        assertEquals(409, putApk(apk, sha).code)
        assertTrue(backend.update.request())
        val ok = putApk(apk, sha)
        assertEquals(200, ok.code)
        assertEquals("installing", JSONObject(ok.body).getString("state"))
        assertEquals(UpdateStage.INSTALLING, backend.update.stage)
        assertTrue(backend.installed!!.readBytes().contentEquals(apk))
    }

    @Test fun broadcastCallsOnSubscribeForEachNewViewer() {
        var calls = 0
        val b = Broadcast(4) { calls++ }
        val t = Thread { b.pump(java.io.ByteArrayOutputStream(), idleMs = 50, waitForKey = true) }.apply { start() }
        val deadline = System.currentTimeMillis() + 2_000
        while (b.count == 0 && System.currentTimeMillis() < deadline) Thread.sleep(5)
        assertEquals(1, calls)
        b.closeAll()
        t.join(2_000)
        assertEquals(0, b.count)
    }
}
