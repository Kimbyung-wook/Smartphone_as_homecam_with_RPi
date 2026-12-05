package com.homecam.cam

import com.homecam.cam.http.AccessGuard
import com.homecam.cam.http.AccessRecord
import com.homecam.cam.http.CamApi
import com.homecam.cam.http.Request
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress

/** SECR-02: 허용 IP, 토큰 실패 제한, 접속 기록. 주소는 문서용 예약 대역(192.0.2.0/24)만 쓴다 */
class AccessTest {
    private val token = "0123456789abcdef0123"
    private val rpi = InetAddress.getByName("192.0.2.10")
    private val other = InetAddress.getByName("192.0.2.99")
    private var now = 1_000_000L
    private var allowed = emptySet<String>()
    private val guard = AccessGuard({ allowed }, { allowed = setOf(it) }, { now })
    private val log = ArrayList<AccessRecord>()
    private val api = CamApi(FakeBackend(), { token }, guard) { log.add(it) }

    private fun req(from: InetAddress, path: String = "/status", tok: String? = token) = Request(
        "GET", path, emptyMap(), if (tok != null) mapOf("x-cam-token" to tok) else emptyMap(), ByteArray(0), from,
    )

    @Test fun firstAuthorizedIpIsRememberedThenOthersRefused() {
        // 틀린 토큰으로는 기억하지 않는다
        assertEquals(401, api.handle(req(other, tok = "wrong")).status)
        assertTrue(allowed.isEmpty())
        assertEquals(200, api.handle(req(rpi)).status)
        assertEquals(setOf("192.0.2.10"), allowed)
        // 다른 IP는 토큰이 맞아도 토큰 검사 전에 거절
        val r = api.handle(req(other))
        assertEquals(403, r.status)
        assertEquals("ip_not_allowed", log.last().result)
        // 루프백(adb forward 시험)은 항상 허용, 기억하지 않음
        assertEquals(200, api.handle(req(InetAddress.getLoopbackAddress())).status)
        assertEquals(setOf("192.0.2.10"), allowed)
    }

    @Test fun tooManyTokenFailuresBlockIpForTenMinutes() {
        allowed = setOf("192.0.2.10")
        repeat(4) { assertEquals(401, api.handle(req(rpi, tok = "bad")).status) }
        assertEquals(401, api.handle(req(rpi, tok = "bad")).status) // 5번째에 막힘
        assertEquals(429, api.handle(req(rpi)).status) // 맞는 토큰도 막는 동안 거절
        assertEquals("too_many_failures", log.last().result)
        now += 10 * 60_000L + 1
        assertEquals(200, api.handle(req(rpi)).status)
    }

    @Test fun failuresOutsideWindowDoNotAccumulate() {
        allowed = setOf("192.0.2.10")
        repeat(4) { api.handle(req(rpi, tok = "bad")); now += 3 * 60_000L }
        assertFalse(guard.isBlocked("192.0.2.10"))
    }

    @Test fun accessRecordHasNoTokenOrQuery() {
        api.handle(req(rpi, path = "/recordings"))
        val j = log.last().toJson()
        assertEquals("/recordings", j.getString("path"))
        assertEquals("ok", j.getString("result"))
        assertEquals("192.0.2.10", j.getString("ip"))
        assertFalse(j.toString().contains(token))
    }

    @Test fun pathTraversalRecordingIdsRefused() {
        // SECR-15: 공기계는 녹화 ID 형식이 아니면 거절한다
        allowed = setOf("192.0.2.10")
        for (p in listOf("/recordings/../thumb.jpg", "/recordings/..%2F..%2Fsecrets.mp4", "/recordings/../../x.mp4",
            "/recordings/hq_1_2_m_1/../thumb.jpg", "/recordings/./thumb.jpg")) {
            assertEquals(p, 404, api.handle(req(rpi, path = p)).status)
        }
    }
}
