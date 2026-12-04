package com.homecam.cam

import android.Manifest
import android.app.Activity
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

/**
 * 설치·점검용 최소 화면. 평소 설정은 RPi 웹 화면에서 바꾼다(IFC-07).
 * - 토큰(X-Cam-Token)과 포트 입력
 * - 권한, 배터리 최적화 예외(REL-02), 다른 앱 위에 표시(자동 시작용) 요청
 * - 시작·중지와 현재 상태
 */
class MainActivity : Activity() {

    companion object {
        const val EXTRA_AUTO = "auto"
        private val PERMISSIONS = arrayOf(
            Manifest.permission.CAMERA,
            Manifest.permission.RECORD_AUDIO,
            Manifest.permission.POST_NOTIFICATIONS,
        )
    }

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var statusView: TextView
    private lateinit var checks: TextView
    private lateinit var secrets: Secrets

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        secrets = Secrets(this)

        val token = EditText(this).apply {
            hint = "RPi와 같은 토큰(X-Cam-Token)"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            if (secrets.token.isNotEmpty()) setText(secrets.token)
        }
        val port = EditText(this).apply {
            hint = "포트"
            inputType = InputType.TYPE_CLASS_NUMBER
            setText(secrets.port.toString())
        }
        val save = button("토큰·포트 저장") {
            val t = token.text.toString().trim()
            if (t.length < 16) {
                toast("토큰은 16글자 이상으로 정해 주세요")
                return@button
            }
            secrets.token = t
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
                text = "버전 ${BuildConfig.VERSION_NAME} (빌드 ${BuildConfig.BUILD_DATE})"
                textSize = 13f
            })
            addView(statusView)
            addView(token)
            addView(port)
            addView(save)
            addView(button("시작") { startCam() })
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
        }
        setContentView(ScrollView(this).apply { addView(root) })
        if (!hasPermissions()) requestPermissions(PERMISSIONS, 1)

        // 부팅 뒤 자동으로 열린 경우: 서비스를 시작하고 화면은 뒤로 보낸다.
        if (intent.getBooleanExtra(EXTRA_AUTO, false) && hasPermissions()) {
            startCam()
            moveTaskToBack(true)
        }
    }

    private fun startCam() {
        if (!hasPermissions()) {
            requestPermissions(PERMISSIONS, 1)
            return
        }
        if (secrets.token.isEmpty()) toast("토큰이 없으면 RPi가 접속할 수 없습니다")
        startForegroundService(Intent(this, CamService::class.java).setAction(CamService.ACTION_START))
    }

    private fun button(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        setOnClickListener { onClick() }
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    override fun onResume() {
        super.onResume()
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
            append("자동 시작: ${if (secrets.autoStart) "켜짐" else "꺼짐(시작을 누르면 켜짐)"}")
        }
        handler.postDelayed(::tick, 1_000)
    }

    private fun hasPermissions() = PERMISSIONS.all {
        it == Manifest.permission.POST_NOTIFICATIONS || checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
    }
}
