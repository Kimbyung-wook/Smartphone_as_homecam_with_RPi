package com.homecam.cam.core

import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.security.MessageDigest

/**
 * 공기계 앱 업데이트(OTA, IFC-12)의 순수 로직. 안드로이드 의존 부분(알림, 설치)은 `UpdateManager`에 있다.
 *
 * 흐름
 * 1. RPi가 제안(offer)을 보낸다. 지금 버전보다 새것이면 "offered"
 * 2. 사람이 공기계 화면에서 "업데이트"를 누르면 "requested". RPi가 이를 보고 APK를 보낸다
 * 3. APK를 받는 동안 "downloading". 크기·해시가 제안과 맞으면 "installing"(Android 설치 확인 창)
 * 4. 실패하면 "failed". 사람이 다시 누르면 "requested"
 */
data class UpdateOffer(
    val version: String,
    val versionCode: Int,
    val buildDate: String,
    val size: Long,
    val sha256: String,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("version", version).put("version_code", versionCode).put("build_date", buildDate)
        .put("size", size).put("sha256", sha256)

    companion object {
        private val VERSION = Regex("""^\d+\.\d+\.\d+$""")
        private val DATE = Regex("""^\d{4}-\d{2}-\d{2}$""")
        private val SHA = Regex("""^[0-9a-f]{64}$""")
        const val MAX_SIZE = 100L * 1024 * 1024

        /** 형식이 틀리면 [ConfigException](오류 코드)을 던진다. */
        fun fromJson(j: JSONObject): UpdateOffer {
            val version = j.optString("version")
            if (!VERSION.matches(version)) throw ConfigException("update_bad_version")
            val code = j.optInt("version_code", -1)
            if (code != versionCode(version)) throw ConfigException("update_bad_version_code")
            val date = j.optString("build_date")
            if (!DATE.matches(date)) throw ConfigException("update_bad_build_date")
            val size = j.optLong("size", -1)
            if (size <= 0) throw ConfigException("update_bad_size")
            if (size > MAX_SIZE) throw ConfigException("update_too_large")
            val sha = j.optString("sha256").lowercase()
            if (!SHA.matches(sha)) throw ConfigException("update_bad_sha256")
            return UpdateOffer(version, code, date, size, sha)
        }

        /** 앱 빌드(build.gradle.kts)와 같은 계산: 주×10000 + 부×100 + 수. 형식이 틀리면 -1. */
        fun versionCode(version: String): Int {
            val p = VERSION.matchEntire(version)?.value?.split('.')?.map { it.toInt() } ?: return -1
            if (p[1] >= 100 || p[2] >= 100) return -1
            return p[0] * 10_000 + p[1] * 100 + p[2]
        }
    }
}

enum class UpdateStage(val wire: String) {
    NONE("none"), OFFERED("offered"), REQUESTED("requested"), DOWNLOADING("downloading"),
    INSTALLING("installing"), FAILED("failed"),
}

/** 업데이트 상태. 여러 스레드(HTTP, 화면, 설치 결과)에서 부르므로 모두 동기화한다. */
class UpdateState(private val currentVersionCode: Int) {
    var stage = UpdateStage.NONE
        @Synchronized get
        private set
    var offer: UpdateOffer? = null
        @Synchronized get
        private set
    var error: String? = null
        @Synchronized get
        private set

    /** 상태가 바뀔 때 부른다(SSE status 보내기, 알림). */
    var onChange: (() -> Unit)? = null

    /** @return "offered" 또는 "up_to_date" */
    fun offer(o: UpdateOffer): String {
        val changed: Boolean
        synchronized(this) {
            if (o.versionCode <= currentVersionCode) return "up_to_date"
            // 받거나 설치하는 중에는 같은 제안을 다시 받아도 상태를 되돌리지 않는다.
            if (offer == o && stage != UpdateStage.NONE) return "offered"
            // 진행 중에 다른 버전이 오면 새 제안으로 바꾼다(사람이 다시 눌러야 한다).
            offer = o
            stage = UpdateStage.OFFERED
            error = null
            changed = true
        }
        if (changed) onChange?.invoke()
        return "offered"
    }

    /** 사람이 "업데이트"를 눌렀다. 제안이 없으면 false. */
    fun request(): Boolean {
        synchronized(this) {
            if (offer == null) return false
            if (stage == UpdateStage.DOWNLOADING || stage == UpdateStage.INSTALLING) return true
            stage = UpdateStage.REQUESTED
            error = null
        }
        onChange?.invoke()
        return true
    }

    /**
     * RPi가 APK를 보내기 시작했다. 받을 수 있으면 null, 아니면 (상태 코드, 오류 코드).
     * @param sha256 `X-Update-Sha256` 헤더
     */
    fun beginReceive(size: Long, sha256: String?): Pair<Int, String>? {
        synchronized(this) {
            val o = offer
            if (o == null || stage != UpdateStage.REQUESTED) return 409 to "update_not_requested"
            if (size > UpdateOffer.MAX_SIZE) return 413 to "update_too_large"
            if (size != o.size || sha256?.lowercase() != o.sha256) return 400 to "update_mismatch"
            stage = UpdateStage.DOWNLOADING
        }
        onChange?.invoke()
        return null
    }

    fun installing() = set(UpdateStage.INSTALLING, null)

    fun fail(code: String) = set(UpdateStage.FAILED, code)

    private fun set(s: UpdateStage, err: String?) {
        synchronized(this) {
            stage = s
            error = err
        }
        onChange?.invoke()
    }

    @Synchronized
    fun toStatus(into: JSONObject) {
        into.put("update_state", stage.wire)
        into.put("update_version", offer?.version ?: JSONObject.NULL)
        into.put("update_error", error ?: JSONObject.NULL)
    }

    companion object {
        /**
         * [input]을 [dest]에 쓰면서 SHA-256을 잰다. [size]와 길이가 다르거나 해시가 다르면 파일을 지우고 false.
         */
        fun receive(input: InputStream, dest: File, size: Long, sha256: String): Boolean {
            val md = MessageDigest.getInstance("SHA-256")
            var total = 0L
            dest.outputStream().use { out ->
                val buf = ByteArray(64 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n < 0) break
                    total += n
                    if (total > size) break
                    md.update(buf, 0, n)
                    out.write(buf, 0, n)
                }
            }
            val hex = md.digest().joinToString("") { "%02x".format(it) }
            val ok = total == size && hex == sha256.lowercase()
            if (!ok) dest.delete()
            return ok
        }
    }
}
