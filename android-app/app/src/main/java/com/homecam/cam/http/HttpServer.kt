package com.homecam.cam.http

import java.io.BufferedInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.io.RandomAccessFile
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.net.URLDecoder
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

class Request(
    val method: String,
    val path: String,
    val query: Map<String, String>,
    /** 헤더 이름은 소문자로 바꿔 둔다. */
    val headers: Map<String, String>,
    val body: ByteArray,
    val remote: InetAddress?,
    /**
     * 큰 본문을 메모리에 올리지 않고 읽을 때(업데이트 APK). [HttpServer]의 `streamBodyPaths` 경로에서만 쓰이고,
     * 그때 [body]는 비어 있다. 길이는 [contentLength]까지로 잘려 있다.
     */
    val bodyStream: InputStream? = null,
    val contentLength: Long = body.size.toLong(),
) {
    fun header(name: String): String? = headers[name.lowercase(Locale.US)]
    fun bodyText(): String = body.toString(Charsets.UTF_8)
}

sealed class Response(val status: Int, val headers: Map<String, String>) {
    class Bytes(status: Int, val contentType: String, val body: ByteArray, headers: Map<String, String> = emptyMap()) :
        Response(status, headers)

    /** 파일 전송. `Range` 요청을 지원한다(IFC-04). */
    class FileBody(val file: File, val contentType: String, headers: Map<String, String> = emptyMap()) :
        Response(200, headers)

    /** 길이를 아는 스트림(점 움직임 기록 내려받기). `Content-Length`를 붙여 [writer]가 그만큼 쓴다. */
    class Sized(val contentType: String, val length: Long, headers: Map<String, String> = emptyMap(), val writer: (OutputStream) -> Unit) :
        Response(200, headers)

    /** 끝을 모르는 스트림(실시간 영상, SSE). chunked로 보낸다. [writer]가 끝나면 연결을 닫는다. */
    class Stream(val contentType: String, headers: Map<String, String> = emptyMap(), val writer: (OutputStream) -> Unit) :
        Response(200, headers)

    companion object {
        fun json(status: Int, text: String) = Bytes(status, "application/json; charset=utf-8", text.toByteArray())
        fun error(status: Int, code: String) = json(status, """{"ok":false,"error":"$code"}""")
    }
}

/**
 * 아주 작은 HTTP/1.1 서버. 요청 하나에 연결 하나(응답 뒤 닫음)로 단순하게 둔다.
 * RPi 하나와 영상통화 한두 개만 받으므로 이것으로 충분하다.
 */
class HttpServer(
    private val port: Int,
    private val handler: (Request) -> Response,
    private val maxConnections: Int = 32,
    private val bindAddress: InetAddress? = null,
    /** 여러 주소에서 받을 때(Wi-Fi 주소 + 루프백, SECR-02). 비어 있으면 [bindAddress] 하나(null이면 모든 주소) */
    private val bindAddresses: List<InetAddress> = emptyList(),
    /** 본문을 스트림으로 넘길 경로(업데이트 APK처럼 큰 본문). */
    private val streamBodyPaths: Set<String> = emptySet(),
    /** 연결을 처리하다 잡지 못한 예외(기록용). 연결은 닫고 서버는 계속 돈다 */
    private val onError: ((Exception) -> Unit)? = null,
) {
    private var servers: List<ServerSocket> = emptyList()
    private var pool: ExecutorService? = null
    private val active = AtomicInteger()

    @Volatile var running = false
        private set

    /** 실제로 열린 포트(0을 주면 빈 포트를 고른다. 시험용). */
    val localPort: Int get() = servers.firstOrNull()?.localPort ?: -1

    fun start() {
        val addrs: List<InetAddress?> = bindAddresses.ifEmpty { listOf(bindAddress) }
        val opened = ArrayList<ServerSocket>()
        try {
            for (a in addrs) opened.add(ServerSocket(port, 50, a).apply { reuseAddress = true })
        } catch (e: IOException) {
            opened.forEach { try { it.close() } catch (_: IOException) {} }
            throw e
        }
        servers = opened
        val p = Executors.newCachedThreadPool { r -> Thread(r, "http").apply { isDaemon = true } }
        pool = p
        running = true
        for (ss in opened) acceptLoop(ss, p)
    }

    private fun acceptLoop(ss: ServerSocket, p: ExecutorService) {
        Thread({
            while (running) {
                val s = try { ss.accept() } catch (_: IOException) { break }
                if (active.get() >= maxConnections) {
                    try { s.close() } catch (_: IOException) {}
                    continue
                }
                active.incrementAndGet()
                p.execute {
                    try {
                        serve(s)
                    } catch (e: Exception) {
                        // 연결 하나의 오류가 앱 프로세스를 죽이지 않게 한다(잡지 않은 예외는 Android에서 앱 종료)
                        try { onError?.invoke(e) } catch (_: Exception) {}
                    } finally {
                        active.decrementAndGet()
                    }
                }
            }
        }, "http-accept").apply { isDaemon = true; start() }
    }

    fun stop() {
        running = false
        servers.forEach { try { it.close() } catch (_: IOException) {} }
        pool?.shutdownNow()
    }

    private fun serve(s: Socket) {
        s.use { sock ->
            try {
                sock.soTimeout = 15_000
                val input = BufferedInputStream(sock.getInputStream())
                val out = sock.getOutputStream()
                val req = try {
                    readRequest(input, sock.inetAddress)
                } catch (e: BadRequest) {
                    write(out, Response.error(e.status, e.code), null)
                    return
                } ?: return
                val resp = try {
                    handler(req)
                } catch (e: Exception) {
                    Response.error(500, "internal")
                }
                // 스트림 응답은 오래 열려 있으므로 읽기 시간 제한을 푼다.
                if (resp is Response.Stream) sock.soTimeout = 0
                write(out, resp, req)
                // 스트림 본문을 다 읽지 않고 응답한 경우(거절 등): 남은 본문을 버리며 읽은 뒤 닫는다.
                // 읽지 않은 채 닫으면 TCP RST가 나가서 상대가 응답을 못 읽을 수 있다.
                req.bodyStream?.let { body ->
                    out.flush()
                    sock.shutdownOutput()
                    val buf = ByteArray(64 * 1024)
                    while (body.read(buf) >= 0) { /* 버림 */ }
                }
            } catch (_: SocketException) {
                // 상대가 연결을 끊음(시청 종료 등). 정상 상황.
            } catch (_: IOException) {
            }
        }
    }

    private class BadRequest(val status: Int, val code: String) : Exception(code)

    private fun readLine(input: InputStream): String? {
        val sb = StringBuilder()
        while (true) {
            val c = input.read()
            if (c < 0) return if (sb.isEmpty()) null else sb.toString()
            if (c == '\n'.code) return sb.toString().trimEnd('\r')
            sb.append(c.toChar())
            if (sb.length > 8_192) throw BadRequest(431, "header_too_long")
        }
    }

    private fun readRequest(input: InputStream, remote: InetAddress?): Request? {
        val line = readLine(input) ?: return null
        val parts = line.split(' ')
        if (parts.size < 3) throw BadRequest(400, "bad_request_line")
        val headers = HashMap<String, String>()
        var count = 0
        while (true) {
            val h = readLine(input) ?: break
            if (h.isEmpty()) break
            if (++count > 100) throw BadRequest(431, "too_many_headers")
            val i = h.indexOf(':')
            if (i > 0) headers[h.substring(0, i).trim().lowercase(Locale.US)] = h.substring(i + 1).trim()
        }
        val target = parts[1]
        val q = target.indexOf('?')
        val path = URLDecoder.decode(if (q >= 0) target.substring(0, q) else target, "UTF-8")
        val query = if (q >= 0) parseQuery(target.substring(q + 1)) else emptyMap()
        val method = parts[0].uppercase(Locale.US)
        if (path in streamBodyPaths) {
            val total = headers["content-length"]?.toLongOrNull() ?: throw BadRequest(411, "length_required")
            if (total < 0 || total > MAX_STREAM_BODY) throw BadRequest(413, "body_too_large")
            return Request(method, path, query, headers, ByteArray(0), remote, LimitedInputStream(input, total), total)
        }
        val len = headers["content-length"]?.toIntOrNull() ?: 0
        if (len < 0 || len > MAX_BODY) throw BadRequest(413, "body_too_large")
        val body = ByteArray(len)
        var read = 0
        while (read < len) {
            val n = input.read(body, read, len - read)
            if (n < 0) throw BadRequest(400, "short_body")
            read += n
        }
        return Request(method, path, query, headers, body, remote)
    }

    private fun write(out: OutputStream, resp: Response, req: Request?) {
        when (resp) {
            is Response.Bytes -> {
                head(out, resp.status, resp.headers + mapOf(
                    "Content-Type" to resp.contentType,
                    "Content-Length" to resp.body.size.toString(),
                ))
                if (req?.method != "HEAD") out.write(resp.body)
                out.flush()
            }
            is Response.FileBody -> writeFile(out, resp, req)
            is Response.Sized -> {
                head(out, 200, resp.headers + mapOf(
                    "Content-Type" to resp.contentType,
                    "Content-Length" to resp.length.toString(),
                    "Cache-Control" to "no-store",
                ))
                if (req?.method != "HEAD") resp.writer(out)
                out.flush()
            }
            is Response.Stream -> {
                head(out, 200, resp.headers + mapOf(
                    "Content-Type" to resp.contentType,
                    "Transfer-Encoding" to "chunked",
                    "Cache-Control" to "no-store",
                ))
                out.flush()
                val chunked = ChunkedOutputStream(out)
                try {
                    resp.writer(chunked)
                } finally {
                    try { chunked.finish() } catch (_: IOException) {}
                }
            }
        }
    }

    private fun writeFile(out: OutputStream, resp: Response.FileBody, req: Request?) {
        val f = resp.file
        val total = f.length()
        val range = req?.header("range")?.let { parseRange(it, total) }
        if (range == INVALID_RANGE) {
            head(out, 416, mapOf("Content-Range" to "bytes */$total", "Content-Length" to "0"))
            out.flush()
            return
        }
        val (start, end) = range ?: (0L to total - 1)
        val len = if (total == 0L) 0 else end - start + 1
        val headers = resp.headers.toMutableMap().apply {
            put("Content-Type", resp.contentType)
            put("Accept-Ranges", "bytes")
            put("Content-Length", len.toString())
            if (range != null) put("Content-Range", "bytes $start-$end/$total")
        }
        head(out, if (range != null) 206 else 200, headers)
        if (req?.method == "HEAD" || len == 0L) {
            out.flush()
            return
        }
        RandomAccessFile(f, "r").use { raf ->
            raf.seek(start)
            val buf = ByteArray(64 * 1024)
            var left = len
            while (left > 0) {
                val n = raf.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
                if (n < 0) break
                out.write(buf, 0, n)
                left -= n
            }
        }
        out.flush()
    }

    private fun head(out: OutputStream, status: Int, headers: Map<String, String>) {
        val sb = StringBuilder("HTTP/1.1 $status ${reason(status)}\r\n")
        headers.forEach { (k, v) -> sb.append(k).append(": ").append(v).append("\r\n") }
        sb.append("Connection: close\r\n\r\n")
        out.write(sb.toString().toByteArray(Charsets.ISO_8859_1))
    }

    companion object {
        const val MAX_BODY = 1_000_000
        const val MAX_STREAM_BODY = 100L * 1024 * 1024
        val INVALID_RANGE = -1L to -1L

        fun parseQuery(q: String): Map<String, String> = q.split('&').filter { it.isNotEmpty() }.associate {
            val i = it.indexOf('=')
            if (i < 0) URLDecoder.decode(it, "UTF-8") to ""
            else URLDecoder.decode(it.substring(0, i), "UTF-8") to URLDecoder.decode(it.substring(i + 1), "UTF-8")
        }

        /**
         * `bytes=a-b`, `bytes=a-`, `bytes=-n` 하나만 지원한다. 여러 구간 요청은 무시하고 전체를 보낸다(null).
         * 범위를 벗어나면 [INVALID_RANGE].
         */
        fun parseRange(h: String, total: Long): Pair<Long, Long>? {
            if (!h.startsWith("bytes=") || h.contains(',')) return null
            val spec = h.removePrefix("bytes=").trim()
            val dash = spec.indexOf('-')
            if (dash < 0) return null
            val a = spec.substring(0, dash).trim()
            val b = spec.substring(dash + 1).trim()
            if (total <= 0) return INVALID_RANGE
            return when {
                a.isEmpty() -> {
                    val n = b.toLongOrNull() ?: return null
                    if (n <= 0) INVALID_RANGE else maxOf(0, total - n) to total - 1
                }
                else -> {
                    val s = a.toLongOrNull() ?: return null
                    val e = if (b.isEmpty()) total - 1 else (b.toLongOrNull() ?: return null).coerceAtMost(total - 1)
                    if (s >= total || e < s) INVALID_RANGE else s to e
                }
            }
        }

        fun reason(status: Int) = when (status) {
            200 -> "OK"; 206 -> "Partial Content"; 400 -> "Bad Request"; 401 -> "Unauthorized"
            403 -> "Forbidden"; 404 -> "Not Found"; 405 -> "Method Not Allowed"; 409 -> "Conflict"
            413 -> "Payload Too Large"; 416 -> "Range Not Satisfiable"; 431 -> "Request Header Fields Too Large"
            503 -> "Service Unavailable"; else -> if (status < 400) "OK" else "Error"
        }
    }
}

/** chunked 전송 인코딩. write 한 번이 청크 하나가 된다. */
class ChunkedOutputStream(private val out: OutputStream) : OutputStream() {
    override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)

    override fun write(b: ByteArray, off: Int, len: Int) {
        if (len == 0) return
        out.write("${Integer.toHexString(len)}\r\n".toByteArray(Charsets.US_ASCII))
        out.write(b, off, len)
        out.write("\r\n".toByteArray(Charsets.US_ASCII))
    }

    override fun flush() = out.flush()

    fun finish() {
        out.write("0\r\n\r\n".toByteArray(Charsets.US_ASCII))
        out.flush()
    }
}

/** [limit] 바이트까지만 읽게 하는 입력. 그 뒤는 끝(-1)으로 본다. */
class LimitedInputStream(private val input: InputStream, private val limit: Long) : InputStream() {
    private var left = limit

    override fun read(): Int {
        if (left <= 0) return -1
        val c = input.read()
        if (c >= 0) left--
        return c
    }

    override fun read(b: ByteArray, off: Int, len: Int): Int {
        if (left <= 0) return -1
        val n = input.read(b, off, minOf(len.toLong(), left).toInt())
        if (n > 0) left -= n
        return n
    }
}
