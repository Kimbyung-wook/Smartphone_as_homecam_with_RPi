package com.homecam.cam.core

/**
 * 공기계 화면의 허용 주소 입력칸(SECR-02).
 * - 목록이 비어 있으면 서비스가 토큰이 맞는 첫 접속 IP(= RPi)를 나중에 기억한다. 화면을 처음 만들 때만 채우면 빈칸으로 남고,
 *   그대로 "저장"을 누르면 목록이 비워진다. 그래서 화면에 돌아올 때 저장된 목록으로 다시 채운다
 * - 사람이 고치는 중(포커스 있음)이면 덮어쓰지 않는다
 */
object AllowedIpsField {
    fun text(ips: Set<String>): String = ips.sorted().joinToString(", ")

    /** 다시 채울 글자. 그대로 둘 때는 null */
    fun refill(current: String, stored: Set<String>, focused: Boolean): String? {
        if (focused) return null
        val t = text(stored)
        return if (t == current) null else t
    }
}
