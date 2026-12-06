package com.homecam.cam

import com.homecam.cam.core.Recovery
import com.homecam.cam.http.HttpServer
import com.homecam.cam.http.Response
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress
import java.net.Socket
import java.util.Collections

class RecoveryTest {
    @Test fun delayAfterCrash() {
        val now = 100_000_000L
        // 처음 죽었거나 오래전에 죽었으면 곧 다시 시작
        assertEquals(Recovery.AFTER_CRASH_MS, Recovery.delayAfterCrash(null, now))
        assertEquals(Recovery.AFTER_CRASH_MS, Recovery.delayAfterCrash(now - Recovery.CRASH_LOOP_MS, now))
        // 10분 안에 또 죽으면 늦춘다
        assertEquals(Recovery.AFTER_CRASH_LOOP_MS, Recovery.delayAfterCrash(now - 60_000, now))
        // 시계가 뒤로 갔으면(직전 기록이 미래) 곧 다시 시작
        assertEquals(Recovery.AFTER_CRASH_MS, Recovery.delayAfterCrash(now + 5_000, now))
    }

    /** 연결 처리 중 예상 못 한 예외가 나도 앱 프로세스를 죽이지 않고(잡지 않은 예외 없음) 서버는 계속 받는다 */
    @Test fun connectionErrorDoesNotEscape() {
        val uncaught = Collections.synchronizedList(ArrayList<Throwable>())
        val errors = Collections.synchronizedList(ArrayList<Exception>())
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, e -> uncaught.add(e) }
        val server = HttpServer(
            0,
            { req ->
                if (req.path == "/boom") Response.Stream("text/plain") { throw IllegalStateException("boom") }
                else Response.error(404, "not_found")
            },
            bindAddress = InetAddress.getLoopbackAddress(),
            onError = { errors.add(it) },
        )
        server.start()
        try {
            fun get(path: String): String = Socket("127.0.0.1", server.localPort).use { s ->
                s.soTimeout = 5_000
                s.getOutputStream().write("GET $path HTTP/1.1\r\nHost: x\r\n\r\n".toByteArray())
                s.getInputStream().readBytes().toString(Charsets.ISO_8859_1)
            }
            get("/boom")
            Thread.sleep(300)
            assertTrue(get("/other").startsWith("HTTP/1.1 404"))
            assertEquals("uncaught: $uncaught", 0, uncaught.size)
            assertEquals(1, errors.size)
        } finally {
            server.stop()
            Thread.setDefaultUncaughtExceptionHandler(prev)
        }
    }
}
