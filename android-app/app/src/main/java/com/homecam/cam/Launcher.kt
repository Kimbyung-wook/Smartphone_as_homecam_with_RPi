package com.homecam.cam

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.util.Log
import com.homecam.cam.core.AutoStartTrace
import com.homecam.cam.core.StartReason

/**
 * 재부팅 뒤 자동 시작(CAM-08, REL-01, TBD-13 승인).
 * Android 11부터 백그라운드에서 시작한 포그라운드 서비스는 카메라·마이크를 쓸 수 없다.
 * 그래서 부팅 알림을 받으면 서비스를 바로 띄우지 않고 화면(MainActivity)을 띄운 뒤, 화면이 서비스를 시작한다.
 * 백그라운드에서 화면을 띄우려면 "다른 앱 위에 표시" 권한이 필요하다(설치 때 한 번 허용).
 * 화면 띄우기는 막혀도 Android가 알려 주지 않으므로, "눌러서 시작" 알림도 함께 띄운다. 서비스가 시작되면 알림을 지운다.
 * 각 단계는 진단 기록([DiagStore.autoStart], IFC-05 `last_auto_start`)에 남긴다.
 */
object Launcher {
    private const val CHANNEL_ID = "homecam_start"
    const val NOTIFY_ID = 3

    /** [reason]: [StartReason] 값. 화면을 거쳐 서비스까지 넘긴다 */
    fun launchActivity(context: Context, reason: String) {
        val diag = DiagStore(context)
        // 화면이 먼저 받아도 기록이 남도록 수신 시각부터 적어 둔다
        diag.autoStart = AutoStartTrace(trigger = reason, receivedMs = System.currentTimeMillis())
        val overlay = Settings.canDrawOverlays(context)
        var error: Throwable? = null
        if (!overlay) {
            Log.w("Homecam", "overlay permission missing; cannot auto start")
        } else {
            try {
                context.startActivity(
                    Intent(context, MainActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        .putExtra(MainActivity.EXTRA_AUTO, true)
                        .putExtra(CamService.EXTRA_REASON, reason),
                )
            } catch (e: Exception) {
                Log.w("Homecam", "auto start activity failed", e)
                error = e
            }
        }
        val notified = notifyTapToStart(context)
        Log.i("Homecam", "auto start $reason: overlay=$overlay notified=$notified")
        diag.updateAutoStart { it.copy(launch = AutoStartTrace.launchResult(overlay, error), notified = notified) }
    }

    /** "홈캠이 꺼져 있습니다. 눌러서 시작" 알림. 띄웠으면 true */
    private fun notifyTapToStart(context: Context): Boolean = try {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, "홈캠 시작", NotificationManager.IMPORTANCE_HIGH))
        val tap = PendingIntent.getActivity(
            context, 2,
            Intent(context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(MainActivity.EXTRA_AUTO, true)
                .putExtra(CamService.EXTRA_REASON, StartReason.MANUAL),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        nm.notify(
            NOTIFY_ID,
            Notification.Builder(context, CHANNEL_ID)
                .setContentTitle("홈캠이 꺼져 있습니다")
                .setContentText("눌러서 다시 시작하세요")
                .setSmallIcon(android.R.drawable.ic_menu_camera)
                .setContentIntent(tap)
                .setAutoCancel(true)
                .build(),
        )
        nm.areNotificationsEnabled()
    } catch (e: Exception) {
        Log.w("Homecam", "tap-to-start notification failed", e)
        false
    }

    fun cancelTapToStart(context: Context) {
        context.getSystemService(NotificationManager::class.java).cancel(NOTIFY_ID)
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        DiagStore.installCrashHandler(context)
        val action = intent.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        if (!Secrets(context).autoStart) return
        val reason = if (action == Intent.ACTION_BOOT_COMPLETED) StartReason.BOOT else StartReason.UPDATE
        Launcher.launchActivity(context, reason)
    }
}
