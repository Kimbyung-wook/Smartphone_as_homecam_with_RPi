package com.homecam.cam

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import com.homecam.cam.core.UpdateStage
import com.homecam.cam.core.UpdateState
import java.io.File

/**
 * 공기계 앱 업데이트(OTA, IFC-12)의 안드로이드 쪽.
 * - 새 버전 제안이 오면 "업데이트할까요?" 알림을 띄운다. 누르면 화면(MainActivity)이 확인 창을 연다
 * - 사람이 확인해야만 RPi가 APK를 보낸다. 자동 설치는 없다
 * - 받은 APK는 패키지 이름·버전·서명을 확인한 뒤 PackageInstaller로 설치한다(Android 설치 확인 창이 한 번 더 뜬다)
 * - 설치가 끝나면 시스템이 앱을 다시 띄우고 MY_PACKAGE_REPLACED로 서비스가 다시 시작된다
 */
object UpdateManager {
    private const val TAG = "Homecam"
    private const val CHANNEL_ID = "homecam_update"
    private const val NOTIFY_ID = 2
    const val EXTRA_SHOW_UPDATE = "show_update"
    /** "나중에"를 누르거나 창·알림을 닫은 뒤 다시 묻는 간격. 화면이 켜져 있으면 확인 창, 아니면 알림으로 묻는다. */
    const val REASK_MS = 6 * 60 * 60 * 1000L

    /** 앱 프로세스 하나에 하나. 서비스(HTTP)와 화면이 같이 쓴다. */
    val state = UpdateState(BuildConfig.VERSION_CODE)

    fun apkFile(ctx: Context) = File(ctx.cacheDir, "update.apk")

    /** "출처를 알 수 없는 앱 설치"가 이 앱에 허용됐는지. */
    fun canInstall(ctx: Context) = ctx.packageManager.canRequestPackageInstalls()

    /** 상태에 맞게 알림을 띄우거나 지운다. */
    fun refreshNotification(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        val o = state.offer
        val text = when (state.stage) {
            UpdateStage.OFFERED -> "새 버전 ${o?.version}이 있습니다. 업데이트할까요?"
            UpdateStage.FAILED -> "업데이트 ${o?.version}에 실패했습니다(${state.error}). 다시 시도할까요?"
            else -> null
        }
        if (text == null || o == null) {
            nm.cancel(NOTIFY_ID)
            return
        }
        nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, "앱 업데이트", NotificationManager.IMPORTANCE_DEFAULT))
        val open = PendingIntent.getActivity(
            ctx, 1,
            Intent(ctx, MainActivity::class.java).putExtra(EXTRA_SHOW_UPDATE, true)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val n = Notification.Builder(ctx, CHANNEL_ID)
            .setContentTitle("공기계 홈캠 업데이트")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        nm.notify(NOTIFY_ID, n)
    }

    /** 이전에 받다 남은 APK를 지운다(서비스 시작 때). */
    fun cleanup(ctx: Context) {
        apkFile(ctx).delete()
    }

    /** 받은 APK를 확인하고 설치를 시작한다. 실패하면 상태를 failed로 바꾸고 파일을 지운다. */
    fun install(ctx: Context, apk: File) {
        val err = verify(ctx, apk)
        if (err != null) {
            Log.w(TAG, "update apk rejected: $err")
            apk.delete()
            state.fail(err)
            return
        }
        try {
            val pi = ctx.packageManager.packageInstaller
            val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
                .apply { setAppPackageName(ctx.packageName) }
            val id = pi.createSession(params)
            pi.openSession(id).use { s ->
                s.openWrite("homecam.apk", 0, apk.length()).use { out ->
                    apk.inputStream().use { it.copyTo(out, 64 * 1024) }
                    s.fsync(out)
                }
                val cb = PendingIntent.getBroadcast(
                    ctx, id,
                    Intent(ctx, InstallReceiver::class.java),
                    PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
                )
                s.commit(cb.intentSender)
            }
        } catch (e: Exception) {
            Log.w(TAG, "update install failed", e)
            state.fail("update_install_failed")
        } finally {
            // 세션에 복사했으므로 받은 파일은 더 필요 없다.
            apk.delete()
        }
    }

    /** 패키지 이름, 버전, 서명이 지금 앱과 맞는지. 맞으면 null, 아니면 오류 코드. */
    private fun verify(ctx: Context, apk: File): String? {
        val pm = ctx.packageManager
        // Android 9(API 28)는 받은 APK 파일에 GET_SIGNING_CERTIFICATES를 주면 signingInfo를 채우지 않는다
        // (AVD API 28에서 같은 키로 서명한 APK가 update_bad_signature로 거절됨). 그때는 예전 방식(GET_SIGNATURES)으로 읽는다
        val legacy = Build.VERSION.SDK_INT < 30
        @Suppress("DEPRECATION")
        val flags = if (legacy) PackageManager.GET_SIGNATURES else PackageManager.GET_SIGNING_CERTIFICATES
        val info: PackageInfo = pm.getPackageArchiveInfo(apk.path, flags) ?: return "update_bad_apk"
        if (info.packageName != ctx.packageName) return "update_bad_apk"
        val want = state.offer?.versionCode ?: return "update_bad_apk"
        if (info.longVersionCode != want.toLong()) return "update_bad_apk"
        val mine = signers(pm.getPackageInfo(ctx.packageName, flags), legacy)
        val theirs = signers(info, legacy)
        if (mine.isNullOrEmpty() || mine != theirs) return "update_bad_signature"
        return null
    }

    @Suppress("DEPRECATION")
    private fun signers(info: PackageInfo, legacy: Boolean) =
        if (legacy) info.signatures?.toSet() else info.signingInfo?.apkContentsSigners?.toSet()

    /** PackageInstaller가 보내는 설치 결과. */
    class InstallReceiver : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
            when (status) {
                PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                    // Android 설치 확인 창. 사람이 방금 화면에서 눌렀으므로 보통 화면이 앞에 있다.
                    @Suppress("DEPRECATION")
                    val confirm = intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT) ?: return
                    try {
                        context.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    } catch (e: Exception) {
                        Log.w(TAG, "cannot show install confirm", e)
                        state.fail("update_confirm_blocked")
                    }
                }
                PackageInstaller.STATUS_SUCCESS -> Log.i(TAG, "update installed")
                PackageInstaller.STATUS_FAILURE_ABORTED -> state.fail("update_cancelled")
                else -> {
                    Log.w(TAG, "update install status=$status ${intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}")
                    state.fail("update_install_failed")
                }
            }
        }
    }
}
