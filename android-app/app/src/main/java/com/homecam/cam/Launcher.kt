package com.homecam.cam

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import com.homecam.cam.core.AutoStartTrace
import com.homecam.cam.core.Recovery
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

/**
 * 서비스 감시 알람([Recovery]). 앱 프로세스가 죽어도 알람은 남아 있다가 수신기를 새 프로세스에서 부른다.
 * 알람 하나를 같은 PendingIntent로 덮어쓰므로, 비정상 종료 직후 알람을 걸면 평소 확인 알람을 대신한다.
 * 사용자가 "중지"를 누르면 끈다. 앱을 강제 중지하면 Android가 알람을 지운다(사용자 뜻으로 본다).
 */
object Watchdog {
    private const val ACTION = "com.homecam.cam.WATCHDOG"
    private const val REQUEST = 4

    private fun intent(context: Context): PendingIntent = PendingIntent.getBroadcast(
        context, REQUEST,
        Intent(context, WatchdogReceiver::class.java).setAction(ACTION),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    fun schedule(context: Context, delayMs: Long) {
        try {
            val am = context.getSystemService(AlarmManager::class.java) ?: return
            // 잠자기 중에도 울리는 부정확 알람. 정확 알람은 별도 권한이 필요해 쓰지 않는다
            am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + delayMs, intent(context))
        } catch (e: Exception) {
            Log.w("Homecam", "watchdog schedule failed", e)
        }
    }

    fun cancel(context: Context) {
        try { context.getSystemService(AlarmManager::class.java)?.cancel(intent(context)) } catch (_: Exception) {}
    }
}

class WatchdogReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        DiagStore.installCrashHandler(context)
        if (!Secrets(context).autoStart) return
        if (!CamService.running) {
            Log.i("Homecam", "watchdog: service not running, restarting")
            Launcher.launchActivity(context, StartReason.RESTART)
        }
        Watchdog.schedule(context, Recovery.CHECK_MS)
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
