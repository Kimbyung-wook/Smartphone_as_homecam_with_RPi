package com.homecam.cam.http

import com.homecam.cam.core.BreathRecorder
import com.homecam.cam.core.BreathTune
import com.homecam.cam.core.CamConfig
import com.homecam.cam.core.ConfigException
import com.homecam.cam.core.Focus
import com.homecam.cam.core.LensInfo
import com.homecam.cam.core.Lenses
import com.homecam.cam.core.Quality
import com.homecam.cam.core.Recording
import com.homecam.cam.core.UpdateOffer
import com.homecam.cam.core.UpdateState
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.security.MessageDigest

/**
 * IFC 서버가 앱의 나머지 부분에 묻는 것. 안드로이드 쪽 구현은 [com.homecam.cam.CamService],
 * 단위 시험은 가짜 구현을 쓴다.
 */
interface CamBackend {
    fun status(): JSONObject
    fun config(): CamConfig
    /** 검증이 끝난 새 설정을 적용하고 저장한다. */
    fun applyConfig(c: CamConfig)
    /** 쓸 수 있는 렌즈 목록(IFC-07). 첫 시작 때 렌즈를 시험하는 동안은 null. */
    fun lenses(): List<LensInfo>?
    fun callEnabled(): Boolean
    fun setCallEnabled(enabled: Boolean)
    fun recordings(q: Quality, fromMs: Long, toMs: Long): List<Recording>
    fun recordingFile(id: String): File?
    /** 썸네일 JPEG. 만들 수 없으면 null. */
    fun thumbnail(id: String): ByteArray?
    /** 실시간 스트림이 아직 준비 안 됐으면 null(인코더 형식을 모름). */
    fun live(q: Quality): LiveSource?
    val events: Broadcast
    /** 연결 직후 보낼 SSE 메시지(현재 상태). */
    fun eventsHello(): ByteArray
    fun callOffer(sdp: String): CallResult
    fun callHangup()
    /** 앱 업데이트 상태(IFC-12). */
    val update: UpdateState
    /** 받은 APK를 둘 파일. */
    fun updateApkFile(): File
    /** 크기·해시를 확인한 APK의 설치를 시작한다(응답을 보낸 뒤 비동기로). */
    fun installUpdate(apk: File)
    /** 점 움직임 기록(IFC-13). null이면 `/breath/rec*`는 404 */
    val breathRecorder: BreathRecorder? get() = null
    /** 호흡 분석이 켜져 있는지(기록 시작 조건) */
    fun breathOn(): Boolean = false
}

interface LiveSource {
    val mime: String
    val init: ByteArray
    val fragments: Broadcast
}

sealed class CallResult {
    class Answer(val sdp: String) : CallResult()
    object NotAllowed : CallResult()
    object Busy : CallResult()
    /** offer SDP를 읽지 못함(형식 오류). 400 bad_sdp. */
    object BadSdp : CallResult()
    class Failed(val code: String) : CallResult()
}

/**
 * IFC 엔드포인트(공기계 쪽). 모든 요청에 `X-Cam-Token` 헤더가 필요하다(IFC-09).
 * 응답 JSON은 평평하게 두고, 오류 원문이나 비밀값은 넣지 않는다.
 */
class CamApi(
    private val backend: CamBackend,
    private val token: () -> String,
    /** 허용 IP·토큰 실패 제한(SECR-02). null이면 검사하지 않음(시험용) */
    private val guard: AccessGuard? = null,
    /** 접속 기록(SECR-02). 모든 요청마다 한 번 */
    private val onAccess: (AccessRecord) -> Unit = {},
) {
    fun handle(req: Request): Response {
        val ip = AccessGuard.ipOf(req.remote)
        var result = "ok"
        val resp = check(req, ip)?.let { (r, code) -> result = code; r } ?: try {
            route(req)
        } catch (e: ConfigException) {
            Response.error(400, e.code)
        } catch (e: JSONException) {
            Response.error(400, "bad_json")
        } catch (e: NumberFormatException) {
            Response.error(400, "bad_number")
        }
        try {
            onAccess(AccessRecord(System.currentTimeMillis(), ip, req.method, req.path, resp.status, result))
        } catch (_: Exception) {}
        return resp
    }

    /** 허용 IP, 실패 제한, 토큰 순으로 검사한다. 통과하면 null, 아니면 (응답, 기록용 결과) */
    private fun check(req: Request, ip: String): Pair<Response, String>? {
        val g = guard
        if (g != null && !g.ipAllowed(req.remote)) return Response.error(403, "ip_not_allowed") to "ip_not_allowed"
        if (g != null && g.isBlocked(ip)) return Response.error(429, "too_many_failures") to "too_many_failures"
        val expected = token()
        if (expected.isEmpty()) return Response.error(503, "token_not_set") to "token_not_set"
        val given = req.header("x-cam-token")
        if (given == null || !MessageDigest.isEqual(given.toByteArray(), expected.toByteArray())) {
            g?.onTokenFail(ip)
            return Response.error(401, "unauthorized") to "token_bad"
        }
        req.remote?.let { g?.onTokenOk(it) }
        return null
    }

    private fun route(req: Request): Response {
        val p = req.path
        return when {
            p == "/status" -> only(req, "GET") { Response.json(200, backend.status().toString()) }
            p == "/config" -> when (req.method) {
                "GET" -> Response.json(200, configJson(backend.config()))
                "PUT" -> putConfig(JSONObject(req.bodyText()))
                else -> Response.error(405, "method_not_allowed")
            }
            p == "/lenses" -> only(req, "GET") {
                val l = backend.lenses() ?: return Response.error(503, "lenses_not_ready")
                Response.json(200, Lenses.toJson(l).toString())
            }
            p == "/call-enable" -> when (req.method) {
                "GET" -> Response.json(200, """{"enabled":${backend.callEnabled()}}""")
                "PUT" -> {
                    val v = JSONObject(req.bodyText()).opt("enabled") as? Boolean
                        ?: return Response.error(400, "enabled_must_be_boolean")
                    backend.setCallEnabled(v)
                    Response.json(200, """{"enabled":${backend.callEnabled()}}""")
                }
                else -> Response.error(405, "method_not_allowed")
            }
            p == "/recordings" -> only(req, "GET") { listRecordings(req) }
            p.startsWith("/recordings/") -> only(req, "GET", "HEAD") { recording(p.removePrefix("/recordings/")) }
            p == "/live" -> only(req, "GET") { live(req) }
            p == "/events/stream" -> only(req, "GET") {
                Response.Stream("text/event-stream") { out -> pumpEvents(out) }
            }
            p == "/call/offer" -> only(req, "POST") { callOffer(req) }
            p == "/call/hangup" -> only(req, "POST") {
                backend.callHangup()
                Response.json(200, """{"ok":true}""")
            }
            p == "/update/offer" -> only(req, "PUT") {
                val r = backend.update.offer(UpdateOffer.fromJson(JSONObject(req.bodyText())))
                Response.json(200, JSONObject().put("state", r).toString())
            }
            p == "/update/apk" -> only(req, "PUT") { putApk(req) }
            p == "/breath/rec" || p.startsWith("/breath/rec/") -> breathRec(req, p)
            else -> Response.error(404, "not_found")
        }
    }

    /** IFC-13 점 움직임 기록. 본문은 정해진 키만 읽는다 */
    private fun breathRec(req: Request, p: String): Response {
        val rec = backend.breathRecorder ?: return Response.error(404, "not_found")
        fun reply(r: BreathRecorder.Reply) = Response.json(r.status, r.body)
        fun body(): JSONObject = req.bodyText().let { if (it.isBlank()) JSONObject() else JSONObject(it) }
        return when (p) {
            "/breath/rec/start" -> only(req, "POST") {
                val m = body().opt("max_s")
                val max = when {
                    m == null || m == JSONObject.NULL -> null
                    m is Int -> m
                    m is Long && m in Int.MIN_VALUE..Int.MAX_VALUE -> m.toInt()
                    else -> return Response.error(400, "bad_max_s")
                }
                reply(rec.start(max, backend.breathOn()))
            }
            "/breath/rec/stop" -> only(req, "POST") { reply(rec.stop()) }
            "/breath/rec/mark" -> only(req, "POST") {
                val j = body()
                reply(rec.mark(j.opt("kind") as? String, j.opt("n")))
            }
            "/breath/rec/status" -> only(req, "GET") { reply(rec.status()) }
            "/breath/rec/file" -> only(req, "GET") {
                val (err, snap) = rec.file()
                if (err != null) return reply(err)
                snap!!
                Response.Sized("application/octet-stream", snap.length, mapOf("X-Rec-Id" to snap.id)) { out -> snap.writeTo(out) }
            }
            "/breath/rec" -> only(req, "DELETE") { reply(rec.delete(req.query["id"])) }
            else -> Response.error(404, "not_found")
        }
    }

    private inline fun only(req: Request, vararg methods: String, block: () -> Response): Response =
        if (req.method in methods) block() else Response.error(405, "method_not_allowed")

    /**
     * 바꿀 필드만 보내도 된다. `version`을 함께 보내면 지금 값과 다를 때 409로 거절한다(동시 수정 방지).
     * 성공하면 version을 1 올린 전체 설정을 돌려준다.
     */
    private fun putConfig(patch: JSONObject): Response = synchronized(backend) {
        val cur = backend.config()
        if (patch.has("version")) {
            val v = patch.opt("version") as? Number ?: return Response.error(400, "not_integer:version")
            if (v.toInt() != cur.version) return Response.error(409, "config_version_conflict")
            patch.remove("version")
        }
        var next = CamConfig.merge(cur, patch).copy(version = cur.version + 1)
        if (patch.has("lens_id") || patch.has("zoom")) {
            val list = backend.lenses() ?: return Response.error(503, "lenses_not_ready")
            if (next.lensId.isNotEmpty() && list.none { it.id == next.lensId }) {
                // 저장된 렌즈가 사라진 상태에서 줌만 보낸 경우는 기본 렌즈 기준으로 검사한다
                if (patch.has("lens_id")) return Response.error(400, "lens_unknown")
            }
            val lens = Lenses.resolve(list, next.lensId, next.zoom)!!.lens
            next = if (patch.has("zoom")) {
                if (next.zoom < lens.zoomMin || next.zoom > lens.zoomMax) return Response.error(400, "out_of_range:zoom")
                next
            } else if (next.lensId != cur.lensId) {
                next.copy(zoom = lens.clampZoom(1.0))
            } else next
        }
        if ((patch.has("focus_mode") || patch.has("lens_id")) && next.focusMode != Focus.AUTO) {
            // 고른 방식을 지금 렌즈가 지원하지 않으면 거절한다. 렌즈만 바꿨는데 새 렌즈가 지원하지 않으면 auto로 돌린다
            val list = backend.lenses() ?: return Response.error(503, "lenses_not_ready")
            val lens = Lenses.resolve(list, next.lensId, next.zoom)?.lens
            if (Focus.applied(next.focusMode, lens?.focus) != next.focusMode) {
                if (patch.has("focus_mode")) return Response.error(400, "focus_unsupported")
                next = next.copy(focusMode = Focus.AUTO)
            }
        }
        backend.applyConfig(next)
        Response.json(200, configJson(next))
    }

    /** IFC-07 응답: 설정과, 읽기 전용 `breath_tune_spec`(저장하지 않음) */
    private fun configJson(c: CamConfig): String = c.toJson().put("breath_tune_spec", BreathTune.spec()).toString()

    private fun listRecordings(req: Request): Response {
        val q = Quality.of(req.query["q"]) ?: return Response.error(400, "q_must_be_lq_or_hq")
        val from = req.query["from"]?.toLong() ?: 0L
        val to = req.query["to"]?.toLong() ?: Long.MAX_VALUE
        val arr = JSONArray()
        for (r in backend.recordings(q, from, to)) {
            arr.put(JSONObject().apply {
                put("id", r.id); put("start_ms", r.startMs); put("end_ms", r.endMs); put("bytes", r.bytes)
                if (q == Quality.HQ) {
                    put("triggers", JSONArray(r.triggers.sorted()))
                    put("event_id", r.eventId)
                }
            })
        }
        return Response.json(200, JSONObject().put("ok", true).put("q", q.key).put("items", arr).toString())
    }

    private fun recording(rest: String): Response {
        if (rest.endsWith("/thumb.jpg")) {
            val id = rest.removeSuffix("/thumb.jpg")
            if (Recording.parseId(id) == null) return Response.error(404, "not_found")
            val jpg = backend.thumbnail(id) ?: return Response.error(404, "not_found")
            return Response.Bytes(200, "image/jpeg", jpg, mapOf("Cache-Control" to "max-age=86400"))
        }
        if (!rest.endsWith(".mp4")) return Response.error(404, "not_found")
        val id = rest.removeSuffix(".mp4")
        if (Recording.parseId(id) == null) return Response.error(404, "not_found")
        val f = backend.recordingFile(id) ?: return Response.error(404, "not_found")
        return Response.FileBody(f, "video/mp4", mapOf("Cache-Control" to "max-age=86400"))
    }

    private fun live(req: Request): Response {
        val q = Quality.of(req.query["q"] ?: "lq") ?: return Response.error(400, "q_must_be_lq_or_hq")
        val src = backend.live(q) ?: return Response.error(503, "not_ready")
        // RPi가 MSE에 코덱 문자열을 넘길 수 있게 헤더로도 알려 준다.
        return Response.Stream(src.mime, mapOf("X-Codecs" to src.mime.substringAfter("codecs=").trim('"'))) { out ->
            src.fragments.pump(out, first = src.init, idleMs = 10_000, waitForKey = true)
        }
    }

    private fun pumpEvents(out: OutputStream) {
        backend.events.pump(out, first = backend.eventsHello(), idleMs = HEARTBEAT_MS) {
            Broadcast.sse("heartbeat", """{"ts_ms":${System.currentTimeMillis()}}""")
        }
    }

    /**
     * 사람이 공기계에서 업데이트를 누른 뒤(`update_state` "requested")에만 받는다.
     * 크기와 `X-Update-Sha256`이 제안과 같아야 하고, 받은 내용의 SHA-256도 다시 확인한다.
     */
    private fun putApk(req: Request): Response {
        val input = req.bodyStream ?: return Response.error(411, "length_required")
        val u = backend.update
        val sha = req.header("x-update-sha256")
        u.beginReceive(req.contentLength, sha)?.let { (code, err) -> return Response.error(code, err) }
        val f = backend.updateApkFile()
        val ok = try {
            UpdateState.receive(input, f, req.contentLength, sha!!)
        } catch (e: IOException) {
            f.delete()
            u.fail("update_incomplete")
            return Response.error(400, "update_incomplete")
        }
        if (!ok) {
            u.fail("update_mismatch")
            return Response.error(400, "update_mismatch")
        }
        u.installing()
        backend.installUpdate(f)
        return Response.json(200, """{"state":"installing"}""")
    }

    private fun callOffer(req: Request): Response {
        val sdp = JSONObject(req.bodyText()).optString("sdp", "")
        if (sdp.isEmpty()) return Response.error(400, "sdp_required")
        return when (val r = backend.callOffer(sdp)) {
            is CallResult.Answer -> Response.json(200, JSONObject().put("sdp", r.sdp).toString())
            CallResult.NotAllowed -> Response.error(403, "call_not_enabled")
            CallResult.Busy -> Response.error(409, "call_busy")
            CallResult.BadSdp -> Response.error(400, "bad_sdp")
            is CallResult.Failed -> Response.error(500, r.code)
        }
    }

    companion object {
        /** SSE heartbeat 주기(IFC-08). RPi는 15초 동안 아무것도 못 받으면 camera_ok=false로 본다. */
        const val HEARTBEAT_MS = 5_000L
    }
}
