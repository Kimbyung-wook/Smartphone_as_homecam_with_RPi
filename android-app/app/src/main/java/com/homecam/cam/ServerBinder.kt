package com.homecam.cam

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Handler
import android.util.Log
import com.homecam.cam.http.CamApi
import com.homecam.cam.http.HttpServer
import java.net.Inet4Address
import java.net.InetAddress

/**
 * Wi-Fi 주소와 루프백에만 바인드한다(SECR-02: 모바일 데이터·핫스팟·IPv6 전역 주소 쪽 노출 차단).
 * 루프백은 adb forward 시험용이다. Wi-Fi 주소가 바뀌면 다시 연다.
 *
 * 스레드: [start]·[recheck]의 본문·[stopServer]는 작업 스레드, 망 콜백은 시스템 스레드(작업 스레드로 넘김), [stopWatching]은 메인
 */
internal class ServerBinder(
    private val context: Context,
    private val handler: () -> Handler,
    private val running: () -> Boolean,
    private val port: () -> Int,
    /** 열 때마다 새로 만든다 */
    private val api: () -> CamApi,
) {
    private var server: HttpServer? = null
    /** 지금 서버가 받는 주소(Wi-Fi 주소 + 루프백) */
    private var boundAddrs: List<InetAddress> = emptyList()
    private var netCallback: ConnectivityManager.NetworkCallback? = null

    fun start() {
        val api = api()
        val addrs = listOfNotNull(wifiAddress()) + InetAddress.getLoopbackAddress()
        boundAddrs = addrs
        Log.i(TAG, "http bind: ${if (addrs.size > 1) "wifi + loopback" else "loopback only (no wifi)"}")
        val port = port()
        server = HttpServer(port, api::handle, bindAddresses = addrs, streamBodyPaths = setOf("/update/apk"),
            onError = { e -> Log.w(TAG, "http connection error", e) }).also {
            try {
                it.start()
            } catch (e: Exception) {
                Log.e(TAG, "http start failed", e)
                CamService.statusText = "서버 시작 실패: 포트 $port"
            }
        }
        if (netCallback == null) watchWifi()
    }

    fun stopServer() {
        server?.stop()
    }

    /** 망 콜백을 푼다(메인 스레드) */
    fun stopWatching() {
        netCallback?.let { cb -> try { context.getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) } catch (_: Exception) {} }
        netCallback = null
    }

    /** 지금 Wi-Fi 망의 IPv4 주소. 없으면 null */
    private fun wifiAddress(): InetAddress? {
        val cm = context.getSystemService(ConnectivityManager::class.java) ?: return null
        @Suppress("DEPRECATION")
        for (n in cm.allNetworks) {
            val caps = cm.getNetworkCapabilities(n) ?: continue
            if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) continue
            cm.getLinkProperties(n)?.linkAddresses?.map { it.address }?.firstOrNull { it is Inet4Address }?.let { return it }
        }
        return null
    }

    private fun watchWifi() {
        val cm = context.getSystemService(ConnectivityManager::class.java) ?: return
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) = recheck()
            override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) = recheck()
            override fun onLost(network: Network) = recheck()
        }
        try {
            cm.registerNetworkCallback(NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), cb)
            netCallback = cb
        } catch (e: Exception) {
            Log.w(TAG, "network callback failed", e)
        }
    }

    private fun recheck() {
        handler().post {
            if (!running()) return@post
            val want = listOfNotNull(wifiAddress()) + InetAddress.getLoopbackAddress()
            if (want != boundAddrs) {
                Log.i(TAG, "wifi address changed (${boundAddrs.size} -> ${want.size} addrs), reopening http server")
                server?.stop()
                server = null
                start()
            }
        }
    }

    private companion object {
        const val TAG = "Homecam"
    }
}
