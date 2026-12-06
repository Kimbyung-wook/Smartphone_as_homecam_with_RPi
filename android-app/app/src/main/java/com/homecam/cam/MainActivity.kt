package com.homecam.cam

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.homecam.cam.core.AllowedIpsField
import com.homecam.cam.core.StartReason
import com.homecam.cam.core.UpdateStage

/**
 * 설치·점검용 최소 화면. 평소 설정은 RPi 웹 화면에서 바꾼다(IFC-07).
 * - 토큰(X-Cam-Token)과 포트 입력
 * - 권한, 배터리 최적화 예외(REL-02), 다른 앱 위에 표시(자동 시작용) 요청
 * - 시작·중지와 현재 상태
 * - 앱 업데이트 확인 창(IFC-12). 사람이 "업데이트"를 눌러야만 RPi가 APK를 보낸다
 */
class MainActivity : Activity() {

    companion object {
        const val EXTRA_AUTO = "auto"
        private val IPV4 = Regex("^\\d{1,3}(\\.\\d{1,3}){3}$")
        private val PERMISSIONS = arrayOf(
            Manifest.permission.CAMERA,
            Manifest.permission.RECORD_AUDIO,
            Manifest.permission.POST_NOTIFICATIONS,
        )
    }

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var statusView: TextView
    private lateinit var checks: TextView
    private lateinit var allowedView: EditText
    private lateinit var secrets: Secrets
    private var updateDialog: AlertDialog? = null
    /**
     * 자동으로 확인 창을 띄운 (제안, 상태, 오류)와 시각. 같은 조합이면 [UpdateManager.REASK_MS]가 지나야 다시 묻는다.
     * 알림이나 "업데이트 확인" 버튼으로는 언제든 다시 열 수 있다.
     */
    private var autoShown: List<Any?>? = null
    private var autoShownAt = 0L

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        DiagStore.installCrashHandler(this)
        secrets = Secrets(this)

        val token = EditText(this).apply {
            // 저장된 토큰은 화면에 다시 채우지 않는다(SECR-13). 비워 두고 저장하면 토큰은 그대로 둔다
            hint = if (secrets.token.isNotEmpty()) "토큰 설정됨(바꿀 때만 입력)" else "RPi와 같은 토큰(X-Cam-Token)"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        val allowed = EditText(this).apply {
            hint = "허용할 RPi 주소(비우면 처음 접속한 RPi를 기억)"
            inputType = InputType.TYPE_CLASS_TEXT
            setText(AllowedIpsField.text(secrets.allowedIps))
        }
        allowedView = allowed
        val port = EditText(this).apply {
            hint = "포트"
            inputType = InputType.TYPE_CLASS_NUMBER
            setText(secrets.port.toString())
        }
        val save = button("토큰·포트·허용 주소 저장") {
            val t = token.text.toString().trim()
            if (t.isEmpty() && secrets.token.isNotEmpty()) {
                // 토큰은 그대로
            } else if (t.length < 16) {
                toast("토큰은 16글자 이상으로 정해 주세요")
                return@button
            } else {
                secrets.token = t
                token.setText("")
                token.hint = "토큰 설정됨(바꿀 때만 입력)"
            }
            val ips = allowed.text.toString().split(',', ' ').map { it.trim() }.filter { it.isNotEmpty() }
            if (ips.any { !IPV4.matches(it) }) {
                toast("허용 주소는 IPv4 주소를 쉼표로 구분해 적어 주세요")
                return@button
            }
            secrets.allowedIps = ips.toSet()
            port.text.toString().toIntOrNull()?.takeIf { it in 1024..65535 }?.let { secrets.port = it }
            toast("저장했습니다. 포트를 바꿨다면 중지 후 다시 시작하세요")
        }
        statusView = TextView(this).apply { textSize = 16f }
        checks = TextView(this).apply { textSize = 14f }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 48, 48, 48)
            addView(TextView(this@MainActivity).apply { text = "공기계 홈캠"; textSize = 22f })
            addView(TextView(this@MainActivity).apply {
                text = "${com.homecam.cam.core.DeviceModel.shortName(android.os.Build.MODEL)} · " +
                    "버전 ${BuildConfig.VERSION_NAME} (빌드 ${BuildConfig.BUILD_DATE})"
                textSize = 13f
            })
            addView(statusView)
            addView(token)
            addView(port)
            addView(allowed)
            addView(save)
            addView(button("시작") { startCam(StartReason.MANUAL) })
            addView(button("중지") {
                startService(Intent(this@MainActivity, CamService::class.java).setAction(CamService.ACTION_STOP))
            })
            addView(TextView(this@MainActivity).apply { text = "\n설치 점검"; textSize = 18f })
            addView(checks)
            addView(button("권한 허용") { requestPermissions(PERMISSIONS, 1) })
            addView(button("배터리 최적화 예외 요청") {
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            })
            addView(button("다른 앱 위에 표시 허용(자동 시작용)") {
                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
            })
            addView(button("출처를 알 수 없는 앱 설치 허용(업데이트용)") { openUnknownSources() })
            addView(button("업데이트 확인") { showUpdateDialog(force = true) })
        }
        setContentView(ScrollView(this).apply { addView(root) })
        if (!hasPermissions()) requestPermissions(PERMISSIONS, 1)

        handleIntent(intent)
    }

    // 앱 업데이트 직후에는 시스템이 화면을 먼저 다시 띄우므로, 자동 시작 요청이 여기로 온다.
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(intent: Intent) {
        // 부팅·업데이트 뒤 자동으로 열린 경우: 서비스를 시작하고 화면은 뒤로 보낸다.
        if (intent.getBooleanExtra(EXTRA_AUTO, false)) {
            val reason = StartReason.of(intent.getStringExtra(CamService.EXTRA_REASON))
            // 시스템이 띄운 자동 시작이면 진단 기록에 화면이 받은 시각을 남긴다(알림을 눌러 연 경우는 manual)
            if (reason != StartReason.MANUAL) DiagStore(this).updateAutoStart { it.withActivity(System.currentTimeMillis()) }
        }
        if (intent.getBooleanExtra(EXTRA_AUTO, false) && hasPermissions()) {
            startCam(StartReason.of(intent.getStringExtra(CamService.EXTRA_REASON)))
            moveTaskToBack(true)
        }
        if (intent.getBooleanExtra(UpdateManager.EXTRA_SHOW_UPDATE, false)) showUpdateDialog(force = true)
    }

    // ---- 앱 업데이트 ----

    private fun showUpdateDialog(force: Boolean) {
        val u = UpdateManager.state
        val o = u.offer
        if (updateDialog?.isShowing == true) return
        if (o == null || (u.stage != UpdateStage.OFFERED && u.stage != UpdateStage.FAILED)) {
            if (force) toast(updateLine())
            return
        }
        val key = listOf(o, u.stage, u.error)
        val now = android.os.SystemClock.elapsedRealtime()
        if (!force && key == autoShown && now - autoShownAt < UpdateManager.REASK_MS) return
        autoShown = key
        autoShownAt = now
        val failed = if (u.stage == UpdateStage.FAILED) "\n\n지난 시도는 실패했습니다(${u.error})." else ""
        val mb = "%.1f".format(o.size / 1e6)
        updateDialog = AlertDialog.Builder(this)
            .setTitle("업데이트할까요?")
            .setMessage(
                "새 버전 ${o.version}(빌드 ${o.buildDate}, ${mb}MB)이 있습니다.\n" +
                    "지금 버전은 ${BuildConfig.VERSION_NAME}입니다.\n\n" +
                    "업데이트하는 동안 1분 정도 녹화와 실시간 보기가 멈춥니다.$failed",
            )
            .setPositiveButton("업데이트") { _, _ -> requestUpdate() }
            .setNegativeButton("나중에", null)
            .show()
    }

    private fun requestUpdate() {
        if (!UpdateManager.canInstall(this)) {
            AlertDialog.Builder(this)
                .setTitle("설치 허용이 필요합니다")
                .setMessage("설정에서 이 앱의 \"출처를 알 수 없는 앱 설치\"를 허용한 뒤, 다시 \"업데이트 확인\"을 눌러 주세요.")
                .setPositiveButton("설정 열기") { _, _ -> openUnknownSources() }
                .setNegativeButton("취소", null)
                .show()
            return
        }
        if (!CamService.running) {
            toast("홈캠이 실행 중이어야 RPi에서 내려받을 수 있습니다. 시작을 누른 뒤 다시 시도하세요")
            return
        }
        UpdateManager.state.request()
        toast("RPi에서 내려받습니다. 잠시 뒤 설치 확인 창이 뜹니다")
    }

    private fun openUnknownSources() {
        startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
    }

    private fun updateLine(): String {
        val u = UpdateManager.state
        val v = u.offer?.version
        return when (u.stage) {
            UpdateStage.NONE -> "업데이트: 최신"
            UpdateStage.OFFERED -> "업데이트: $v 있음"
            UpdateStage.REQUESTED -> "업데이트: $v 요청함(RPi 대기)"
            UpdateStage.DOWNLOADING -> "업데이트: $v 내려받는 중"
            UpdateStage.INSTALLING -> "업데이트: $v 설치 중"
            UpdateStage.FAILED -> "업데이트: $v 실패(${u.error})"
        }
    }

    private fun startCam(reason: String) {
        if (!hasPermissions()) {
            requestPermissions(PERMISSIONS, 1)
            return
        }
        if (secrets.token.isEmpty()) toast("토큰이 없으면 RPi가 접속할 수 없습니다")
        startForegroundService(Intent(this, CamService::class.java).setAction(CamService.ACTION_START).putExtra(CamService.EXTRA_REASON, reason))
    }

    private fun button(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        setOnClickListener { onClick() }
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    override fun onResume() {
        super.onResume()
        // 화면이 떠 있는 동안 서비스가 RPi 주소를 기억했을 수 있다. 고치는 중이 아니면 저장된 목록으로 다시 채운다
        AllowedIpsField.refill(allowedView.text.toString(), secrets.allowedIps, allowedView.hasFocus())
            ?.let { allowedView.setText(it) }
        tick()
    }

    override fun onPause() {
        handler.removeCallbacksAndMessages(null)
        super.onPause()
    }

    private fun tick() {
        statusView.text = CamService.statusText
        val pm = getSystemService(PowerManager::class.java)
        checks.text = buildString {
            appendLine("카메라·마이크 권한: ${if (hasPermissions()) "허용" else "필요"}")
            appendLine("배터리 최적화 예외: ${if (pm.isIgnoringBatteryOptimizations(packageName)) "됨" else "필요"}")
            appendLine("다른 앱 위에 표시: ${if (Settings.canDrawOverlays(this@MainActivity)) "허용" else "필요(자동 시작)"}")
            appendLine("토큰: ${if (secrets.token.isNotEmpty()) "설정됨" else "필요"}")
            appendLine("자동 시작: ${if (secrets.autoStart) "켜짐" else "꺼짐(시작을 누르면 켜짐)"}")
            appendLine("출처를 알 수 없는 앱 설치: ${if (UpdateManager.canInstall(this@MainActivity)) "허용" else "필요(업데이트)"}")
            append(updateLine())
        }
        showUpdateDialog(force = false)
        handler.postDelayed(::tick, 1_000)
    }

    private fun hasPermissions() = PERMISSIONS.all {
        it == Manifest.permission.POST_NOTIFICATIONS || checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
    }
}
