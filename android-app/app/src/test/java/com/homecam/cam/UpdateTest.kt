package com.homecam.cam

import com.homecam.cam.core.UpdateOffer
import com.homecam.cam.core.UpdateStage
import com.homecam.cam.core.UpdateState
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.File
import java.nio.file.Files
import java.security.MessageDigest

class UpdateTest {
    private val sha = "b".repeat(64)
    private fun offer(v: String, size: Long = 100) = UpdateOffer(v, UpdateOffer.versionCode(v), "2026-12-05", size, sha)

    @Test fun versionCodeMatchesGradleRule() {
        assertEquals(300, UpdateOffer.versionCode("0.3.0"))
        assertEquals(10203, UpdateOffer.versionCode("1.2.3"))
        assertEquals(-1, UpdateOffer.versionCode("1.2"))
        assertEquals(-1, UpdateOffer.versionCode("1.100.0"))
        assertEquals(BuildConfig.VERSION_CODE, UpdateOffer.versionCode(BuildConfig.VERSION_NAME))
    }

    @Test fun offerRoundTripAndTooLarge() {
        val o = offer("0.4.0")
        assertEquals(o, UpdateOffer.fromJson(o.toJson()))
        val big = o.toJson().put("size", UpdateOffer.MAX_SIZE + 1)
        val e = runCatching { UpdateOffer.fromJson(big) }.exceptionOrNull()
        assertEquals("update_too_large", (e as com.homecam.cam.core.ConfigException).code)
    }

    @Test fun stateFlow() {
        val s = UpdateState(300)
        var changes = 0
        s.onChange = { changes++ }
        assertFalse(s.request())
        assertEquals("up_to_date", s.offer(offer("0.2.9")))
        assertEquals("offered", s.offer(offer("0.4.0")))
        assertEquals(UpdateStage.OFFERED, s.stage)
        assertTrue(s.request())
        assertEquals(UpdateStage.REQUESTED, s.stage)
        // 같은 제안이 다시 와도(주기 확인) 요청 상태를 되돌리지 않는다.
        assertEquals("offered", s.offer(offer("0.4.0")))
        assertEquals(UpdateStage.REQUESTED, s.stage)
        assertEquals(400 to "update_mismatch", s.beginReceive(99, sha))
        assertNull(s.beginReceive(100, sha.uppercase()))
        assertEquals(UpdateStage.DOWNLOADING, s.stage)
        assertEquals(409 to "update_not_requested", s.beginReceive(100, sha))
        s.fail("update_mismatch")
        val st = JSONObject().also { s.toStatus(it) }
        assertEquals("failed", st.getString("update_state"))
        assertEquals("0.4.0", st.getString("update_version"))
        assertEquals("update_mismatch", st.getString("update_error"))
        // 더 새 버전이 오면 새 제안으로 바뀐다.
        assertEquals("offered", s.offer(offer("0.5.0")))
        assertEquals("0.5.0", s.offer?.version)
        assertTrue(JSONObject().also { s.toStatus(it) }.isNull("update_error"))
        assertTrue(changes >= 5)
    }

    @Test fun receiveChecksLengthAndHash() {
        val dir = Files.createTempDirectory("upd").toFile()
        val data = ByteArray(200_000) { it.toByte() }
        val h = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }
        val f = File(dir, "a.apk")
        assertTrue(UpdateState.receive(ByteArrayInputStream(data), f, data.size.toLong(), h))
        assertTrue(f.readBytes().contentEquals(data))
        // 짧게 끊긴 경우
        assertFalse(UpdateState.receive(ByteArrayInputStream(data, 0, 1000), f, data.size.toLong(), h))
        assertFalse(f.exists())
        // 해시가 다른 경우
        assertFalse(UpdateState.receive(ByteArrayInputStream(data), f, data.size.toLong(), "0".repeat(64)))
        assertFalse(f.exists())
    }
}
