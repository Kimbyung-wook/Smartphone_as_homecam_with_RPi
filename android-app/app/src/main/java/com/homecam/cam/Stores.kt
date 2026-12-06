package com.homecam.cam

import android.content.Context
import android.os.Process
import android.util.Log
import com.homecam.cam.core.CamConfig
import org.json.JSONObject
import java.io.File
import kotlin.system.exitProcess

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

/**
 * 자동 시작 진단 기록과 마지막 비정상 종료(IFC-05 `last_auto_start`, `last_crash`).
 * 수신기와 비정상 종료 처리는 프로세스가 곧 끝날 수 있어 바로 쓴다(commit).
 */
class DiagStore(context: Context) {
    private val prefs = context.getSharedPreferences("diag", Context.MODE_PRIVATE)

    var autoStart: com.homecam.cam.core.AutoStartTrace?
        get() = prefs.getString("auto_start", null)?.let {
            try { com.homecam.cam.core.AutoStartTrace.fromJson(JSONObject(it)) } catch (_: Exception) { null }
        }
        set(v) { prefs.edit().putString("auto_start", v?.toJson()?.toString()).commit() }

    var crash: com.homecam.cam.core.CrashRecord?
        get() = prefs.getString("crash", null)?.let {
            try { com.homecam.cam.core.CrashRecord.fromJson(JSONObject(it)) } catch (_: Exception) { null }
        }
        set(v) { prefs.edit().putString("crash", v?.toJson()?.toString()).commit() }

    /** 갱신 함수가 null을 돌려주면 그대로 둔다 */
    @Synchronized fun updateAutoStart(f: (com.homecam.cam.core.AutoStartTrace) -> com.homecam.cam.core.AutoStartTrace) {
        val cur = autoStart ?: return
        val next = f(cur)
        if (next != cur) autoStart = next
    }

    companion object {
        @Volatile private var installed = false

        /**
         * 프로세스마다 한 번, 비정상 종료를 기록하는 처리기를 건다. 기록 뒤 프로세스를 바로 끝낸다(대화상자 없음).
         * 자동 시작이 켜져 있으면 다시 시작 알람([Watchdog])도 건다. 시스템의 서비스 재시작에 기대지 않는다
         */
        fun installCrashHandler(context: Context) {
            if (installed) return
            synchronized(this) {
                if (installed) return
                installed = true
                val app = context.applicationContext
                Thread.setDefaultUncaughtExceptionHandler { t, e ->
                    try {
                        val now = System.currentTimeMillis()
                        val diag = DiagStore(app)
                        val prevCrash = diag.crash?.tsMs
                        diag.crash = com.homecam.cam.core.CrashRecord.of(e, now)
                        if (Secrets(app).autoStart) {
                            Watchdog.schedule(app, com.homecam.cam.core.Recovery.delayAfterCrash(prevCrash, now))
                        }
                    } catch (_: Throwable) {}
                    // 원래 처리기로 넘기면 Android가 "앱이 중지됨" 대화상자를 띄우고, 사람이 닫을 때까지
                    // 프로세스가 죽지도 다시 뜨지도 않은 채 멈춘다(에뮬레이터에서 확인, 0.3.7 실기 11시간 멈춤 추정 원인).
                    // 지켜보는 사람이 없는 공기계이므로 기록만 남기고 바로 끝낸다. 시스템 재시작과 감시 알람이 다시 살린다
                    try { Log.e("Homecam", "uncaught exception in ${t.name}; exiting for restart", e) } catch (_: Throwable) {}
                    Process.killProcess(Process.myPid())
                    exitProcess(10)
                }
            }
        }
    }
}
