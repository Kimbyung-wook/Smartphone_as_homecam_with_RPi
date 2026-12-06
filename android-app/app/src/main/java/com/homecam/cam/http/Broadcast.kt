package com.homecam.cam.http

import java.io.OutputStream
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * 한 곳에서 만든 데이터를 여러 연결로 나눠 보낸다(실시간 영상 조각, SSE 메시지).
 * 연결마다 큐를 두고, 느린 연결은 큐가 차면 끊는다. 생산자(인코더 스레드)는 막히지 않는다.
 */
class Broadcast(
    private val queueSize: Int,
    /** 새 연결이 붙을 때 부른다(실시간: 키프레임 요청). */
    private val onSubscribe: (() -> Unit)? = null,
) {
    private class Item(val data: ByteArray, val key: Boolean)

    private class Sub(val queue: LinkedBlockingQueue<Item>) {
        @Volatile var dropped = false
    }

    private val subs = CopyOnWriteArrayList<Sub>()

    val count: Int get() = subs.size

    /** @param key 이 데이터부터 받기 시작해도 되는지(실시간 영상: 키프레임으로 시작하는 조각) */
    fun publish(data: ByteArray, key: Boolean = true) {
        val item = Item(data, key)
        for (s in subs) {
            if (!s.queue.offer(item)) {
                s.dropped = true
                subs.remove(s)
            }
        }
    }

    /** 모든 연결을 끊는다(파이프라인 재시작 등). 각 [pump]는 곧 돌아온다. */
    fun closeAll() {
        for (s in subs) {
            s.dropped = true
            s.queue.offer(Item(ByteArray(0), true))
        }
        subs.clear()
    }

    /**
     * 현재 스레드에서 [out]으로 계속 보낸다. 연결이 끊기거나 너무 느리면 돌아온다.
     * @param first 맨 처음 한 번 보낼 데이터(fMP4 init 세그먼트 등)
     * @param idle [idleMs] 동안 보낼 것이 없을 때 대신 보낼 데이터(null이면 보내지 않음)
     * @param waitForKey true면 `key`로 표시된 데이터가 올 때까지 앞의 것을 버린다
     */
    fun pump(
        out: OutputStream, first: ByteArray? = null, idleMs: Long = 5_000,
        waitForKey: Boolean = false, idle: (() -> ByteArray)? = null,
    ) {
        val sub = Sub(LinkedBlockingQueue(queueSize))
        subs.add(sub)
        onSubscribe?.invoke()
        try {
            if (first != null) {
                out.write(first)
                out.flush()
            }
            var started = !waitForKey
            while (!sub.dropped) {
                val item = sub.queue.poll(idleMs, TimeUnit.MILLISECONDS)
                val data = if (item != null) {
                    if (!started && !item.key) continue
                    started = true
                    item.data
                } else {
                    idle?.invoke() ?: continue
                }
                out.write(data)
                out.flush()
            }
        } catch (_: InterruptedException) {
            // 서버를 멈추면(Wi-Fi 주소가 바뀌어 다시 열기, 서비스 중지) 이 스레드가 interrupt를 받는다. 정상 종료로 본다.
            // 잡지 않으면 앱 프로세스가 죽는다(0.3.7 실기). 스레드 풀이 알 수 있게 표시는 되살린다
            Thread.currentThread().interrupt()
        } finally {
            subs.remove(sub)
        }
    }

    companion object {
        fun sse(event: String, json: String): ByteArray = "event: $event\ndata: $json\n\n".toByteArray(Charsets.UTF_8)
    }
}
