package com.homecam.cam.http

import org.json.JSONObject
import java.net.InetAddress

/**
 * 공기계 API 접근 제한(SECR-02).
 * - 허용 IP: 목록이 비어 있으면 토큰이 맞는 첫 접속 IP(= RPi)를 기억한다. 루프백(adb forward 시험)은 항상 허용
 * - 토큰 실패 제한: 같은 IP에서 [windowMs] 안에 [maxFailures]번 틀리면 [blockMs] 동안 막는다
 */
class AccessGuard(
    private val allowed: () -> Set<String>,
    private val remember: (String) -> Unit,
    private val nowMs: () -> Long = System::currentTimeMillis,
    private val maxFailures: Int = 5,
    private val windowMs: Long = 10 * 60_000L,
    private val blockMs: Long = 10 * 60_000L,
) {
    private val failures = HashMap<String, ArrayDeque<Long>>()
    private val blockedUntil = HashMap<String, Long>()

    fun ipAllowed(addr: InetAddress?): Boolean {
        if (addr == null) return false
        if (addr.isLoopbackAddress) return true
        val list = allowed()
        return list.isEmpty() || ipOf(addr) in list
    }

    @Synchronized fun isBlocked(ip: String): Boolean {
        val until = blockedUntil[ip] ?: return false
        if (nowMs() < until) return true
        blockedUntil.remove(ip)
        return false
    }

    /** 토큰이 틀림. 이번 실패로 막히게 되면 true */
    @Synchronized fun onTokenFail(ip: String): Boolean {
        val now = nowMs()
        val q = failures.getOrPut(ip) { ArrayDeque() }
        q.addLast(now)
        while (q.isNotEmpty() && now - q.first() > windowMs) q.removeFirst()
        if (q.size >= maxFailures) {
            blockedUntil[ip] = now + blockMs
            q.clear()
            return true
        }
        return false
    }

    /** 토큰이 맞음. 허용 목록이 비어 있으면 이 IP를 기억한다(루프백 제외) */
    @Synchronized fun onTokenOk(addr: InetAddress) {
        val ip = ipOf(addr)
        failures.remove(ip)
        if (!addr.isLoopbackAddress && allowed().isEmpty()) remember(ip)
    }

    companion object {
        fun ipOf(addr: InetAddress?): String = addr?.hostAddress ?: "?"
    }
}

/** 접속 기록 한 줄(IFC SSE `access`). 토큰·본문·쿼리는 넣지 않는다 */
data class AccessRecord(
    val tsMs: Long,
    val ip: String,
    val method: String,
    val path: String,
    val status: Int,
    /** ok | ip_not_allowed | token_bad | too_many_failures | token_not_set */
    val result: String,
) {
    fun toJson(): JSONObject = JSONObject().put("ts_ms", tsMs).put("ip", ip).put("method", method)
        .put("path", path).put("status", status).put("result", result)
}
