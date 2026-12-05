package com.homecam.cam

import android.content.Context
import android.util.Log
import com.homecam.cam.core.CamConfig
import org.json.JSONObject
import java.io.File

/**
 * 비밀값과 접속 설정. 앱 전용 SharedPreferences에만 둔다(PRT-10). 문서와 저장소에는 적지 않는다.
 * - token: RPi와 나눠 갖는 `X-Cam-Token` 값(IFC-09)
 * - port: IFC 서버 포트
 */
class Secrets(context: Context) {
    private val prefs = context.getSharedPreferences("secrets", Context.MODE_PRIVATE)

    var token: String
        get() = prefs.getString("token", "") ?: ""
        set(v) { prefs.edit().putString("token", v.trim()).apply() }

    var port: Int
        get() = prefs.getInt("port", DEFAULT_PORT)
        set(v) { prefs.edit().putInt("port", v).apply() }

    /** 사용자가 시작을 누른 적이 있는지. 부팅 뒤 자동 시작(REL-01)은 이 값이 true일 때만 한다. */
    var autoStart: Boolean
        get() = prefs.getBoolean("auto_start", false)
        set(v) { prefs.edit().putBoolean("auto_start", v).apply() }

    /**
     * 공기계 API를 받을 IP 목록(SECR-02). 비어 있으면 토큰이 맞는 첫 접속 IP(= RPi)를 기억한다.
     * 쉼표로 구분해 저장한다. 문서와 저장소에는 실제 주소를 적지 않는다.
     */
    var allowedIps: Set<String>
        get() = (prefs.getString("allowed_ips", "") ?: "").split(',').map { it.trim() }.filter { it.isNotEmpty() }.toSet()
        set(v) { prefs.edit().putString("allowed_ips", v.joinToString(",")).apply() }

    /** 마지막으로 센서로 확인한 공기계 자세(0·90·180·270). 비밀값은 아니지만 같은 앱 전용 저장소에 둔다. 없으면 null */
    var lastOrientation: Int?
        get() = prefs.getInt("last_orientation", -1).takeIf { it in listOf(0, 90, 180, 270) }
        set(v) { prefs.edit().putInt("last_orientation", v ?: -1).apply() }

    companion object {
        const val DEFAULT_PORT = 8080
    }
}

/** [CamConfig]를 앱 전용 파일(JSON)에 저장한다(TBD-09 승인: 설정은 공기계가 가진다). */
class ConfigStore(context: Context) {
    private val file = File(context.filesDir, "config.json")

    fun load(): CamConfig = try {
        if (file.exists()) CamConfig.fromJson(JSONObject(file.readText())) else CamConfig()
    } catch (e: Exception) {
        Log.w("HomecamCfg", "config load failed, using defaults", e)
        CamConfig()
    }

    fun save(c: CamConfig) {
        val tmp = File(file.path + ".tmp")
        tmp.writeText(c.toJson().toString(2))
        tmp.renameTo(file)
    }
}
