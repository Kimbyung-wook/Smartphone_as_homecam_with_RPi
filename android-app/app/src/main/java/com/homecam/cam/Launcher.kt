package com.homecam.cam

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.util.Log
import com.homecam.cam.core.StartReason

/**
 * 재부팅 뒤 자동 시작(CAM-08, REL-01, TBD-13 승인).
 * Android 11부터 백그라운드에서 시작한 포그라운드 서비스는 카메라·마이크를 쓸 수 없다.
 * 그래서 부팅 알림을 받으면 서비스를 바로 띄우지 않고 화면(MainActivity)을 띄운 뒤, 화면이 서비스를 시작한다.
 * 백그라운드에서 화면을 띄우려면 "다른 앱 위에 표시" 권한이 필요하다(설치 때 한 번 허용).
 */
object Launcher {
    /** [reason]: [StartReason] 값. 화면을 거쳐 서비스까지 넘긴다 */
    fun launchActivity(context: Context, reason: String) {
        if (!Settings.canDrawOverlays(context)) {
            Log.w("Homecam", "overlay permission missing; cannot auto start")
            return
        }
        context.startActivity(
            Intent(context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(MainActivity.EXTRA_AUTO, true)
                .putExtra(CamService.EXTRA_REASON, reason),
        )
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        if (!Secrets(context).autoStart) return
        val reason = if (action == Intent.ACTION_BOOT_COMPLETED) StartReason.BOOT else StartReason.UPDATE
        Launcher.launchActivity(context, reason)
    }
}
