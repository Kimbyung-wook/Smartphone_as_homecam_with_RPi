package com.homecam.cam

import android.util.Log
import com.homecam.cam.http.AccessRecord
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 공기계 쪽 접속 기록(SECR-02). 앱 전용 폴더에 한 줄씩 남기고 [MAX_BYTES]를 넘으면 한 판만 남기고 돌린다.
 * 토큰·본문·쿼리 문자열은 적지 않는다.
 */
class AccessLog(dir: File) {
    private val file = File(dir, "access.log")
    private val old = File(dir, "access.log.1")
    private val fmt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSSZ", Locale.US)

    @Synchronized fun add(r: AccessRecord) {
        try {
            if (file.length() > MAX_BYTES) {
                old.delete()
                file.renameTo(old)
            }
            file.appendText("${fmt.format(Date(r.tsMs))} ${r.ip} ${r.method} ${r.path} ${r.status} ${r.result}\n")
        } catch (e: Exception) {
            Log.w("HomecamAccess", "access log write failed", e)
        }
    }

    companion object {
        const val MAX_BYTES = 1_000_000L
    }
}
