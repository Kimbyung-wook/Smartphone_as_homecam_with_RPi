"""웹 API·허브 경로 표(리팩토링 2단계). 경로마다 (메서드, 경로, 권한, 처리 함수)를 한 줄씩 적는다.

권한
- ANYONE: 누구나(로그인 전). 로그인만
- GUEST: 로그인한 손님(관리자도 됨)
- ADMIN: 관리자만. 손님은 403(관리자 암호 필요)
- HUB: 허브 허용 주소에서 온 /hub/ 요청. 토큰·서명은 처리 함수가 본다(GET /hub/status 는 주소만)

기본 거부
- 표에 없는 (메서드, 경로): 손님 403, 관리자 404, 로그인 안 함 401, 허브 404
- 권한이 ROLES 밖이거나 비어 있는 줄: 읽을 때(import) 멈춘다. 그래도 들어오면 아무도 통과하지 못한다(allowed)

검사 순서(server.Handler.api, 나누기 전과 같음)
1. 쓰기(POST·PUT·DELETE)는 같은 출처만(Origin) → 403
2. ANYONE 줄이면 바로 처리(로그인)
3. 세션 쿠키 → 401
4. 역할(손님·관리자) → 권한이 안 되면 403
5. cam=False 줄(관리자로 올리기·내리기)은 공기계를 고르기 전에 처리
6. 공기계 고르기(cam 인자) → 없으면 404(unknown_cam)
7. 표에 없으면 404, 있으면 처리 함수. 본문 크기·잠금은 처리 함수가 본다
경로 끝의 * 는 그 앞으로 시작하는 모든 경로(녹화 파일·썸네일 ID)
"""

from __future__ import annotations

from typing import NamedTuple

ANYONE, GUEST, ADMIN, HUB = "누구나", "손님", "관리자", "허브"
ROLES = (ANYONE, GUEST, ADMIN, HUB)
METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE")


class Route(NamedTuple):
    method: str
    path: str
    role: str
    handler: str          # Handler 메서드 이름
    cam: bool = True      # False 면 공기계를 고르기 전에 처리(cam 인자를 보지 않음)


R = Route
ROUTES = (
    # 허브(IFH). HTTP 포트만
    R("GET",    "/hub/status",        HUB,    "hub_status"),
    R("HEAD",   "/hub/status",        HUB,    "hub_status"),
    R("POST",   "/hub/call-enable",   HUB,    "hub_call_enable"),
    # 로그인·역할
    R("POST",   "/api/login",         ANYONE, "login", cam=False),
    R("POST",   "/api/elevate",       GUEST,  "elevate", cam=False),
    R("POST",   "/api/demote",        GUEST,  "demote", cam=False),
    R("POST",   "/api/logout",        GUEST,  "logout"),
    R("POST",   "/api/logout-others", ADMIN,  "logout_others"),
    R("POST",   "/api/admin/extend",  ADMIN,  "admin_extend"),   # 관리자 시간 30분 연장(본문 없음, 시간은 서버가 정함)
    # 상태·기록
    R("GET",    "/api/cams",          GUEST,  "api_cams"),
    R("GET",    "/api/state",         GUEST,  "api_state"),
    R("HEAD",   "/api/state",         GUEST,  "api_state"),
    R("POST",   "/api/diag",          GUEST,  "web_diag"),
    R("GET",    "/api/ca.crt",        GUEST,  "ca_cert"),
    R("GET",    "/api/system",        ADMIN,  "api_system"),
    R("GET",    "/api/audit",         ADMIN,  "audit_list"),
    R("GET",    "/api/audit/days",    ADMIN,  "audit_days"),
    R("GET",    "/api/audit/download", ADMIN, "audit_download"),
    # 보기·설정
    R("GET",    "/api/view",          GUEST,  "view_get"),
    R("PUT",    "/api/view",          ADMIN,  "view_put"),
    R("GET",    "/api/config",        ADMIN,  "config_get"),
    R("PUT",    "/api/config",        ADMIN,  "config_put"),
    R("GET",    "/api/lenses",        ADMIN,  "lenses"),
    # 영상·녹화·통화
    R("GET",    "/api/live",          GUEST,  "live_stream"),
    R("GET",    "/api/timeline",      ADMIN,  "timeline"),
    R("GET",    "/api/media/*",       ADMIN,  "media_file"),
    R("HEAD",   "/api/media/*",       ADMIN,  "media_file"),
    R("GET",    "/api/thumb/*",       ADMIN,  "thumb_file"),
    R("POST",   "/api/call/offer",    ADMIN,  "call_offer"),
    # 손님도 끊을 수 있다: 관리자 시간이 통화 중에 끝나도 끊어야 한다. 손님은 자기 세션이 건 통화만(처리 함수가 봄)
    R("POST",   "/api/call/hangup",   GUEST,  "call_hangup"),
    # 점 움직임 기록(시험용, BRP-01). 관리자만. 내용은 RPi 에 남기지 않는다(handlers/breathrec.py)
    R("POST",   "/api/breath/rec/start",  ADMIN, "breath_rec_start"),
    R("POST",   "/api/breath/rec/stop",   ADMIN, "breath_rec_stop"),
    R("POST",   "/api/breath/rec/mark",   ADMIN, "breath_rec_mark"),
    R("GET",    "/api/breath/rec/status", ADMIN, "breath_rec_status"),
    R("GET",    "/api/breath/rec/file",   ADMIN, "breath_rec_file"),
    R("DELETE", "/api/breath/rec",        ADMIN, "breath_rec_delete"),
    # 얼굴 잡힘 세기(BRE-08 1단계, 시험용). 관리자만. 값은 RPi 상태에 두지 않고 그때그때 읽는다(handlers/facecount.py)
    R("GET",    "/api/face-count",        ADMIN, "face_count_get"),
    R("POST",   "/api/face-count/reset",  ADMIN, "face_count_reset"),
    R("GET",    "/api/breath/series",     ADMIN, "breath_series_get"),     # 호흡 그래프(오늘 RAM + 지난 6일 SD)
    R("POST",   "/api/breath/series/clear", ADMIN, "breath_series_clear"),
)
del R


def check(routes=ROUTES, handler_cls=None) -> None:
    """표 점검. 틀리면 ValueError(서버가 뜨지 않게)."""
    seen = set()
    for r in routes:
        if r.role not in ROLES:
            raise ValueError(f"경로 표: 권한이 없거나 모르는 값 {r}")
        if r.method not in METHODS:
            raise ValueError(f"경로 표: 메서드 {r}")
        if (r.role == HUB) != r.path.startswith("/hub/") or not r.path.startswith(("/hub/", "/api/")):
            raise ValueError(f"경로 표: 허브 권한은 /hub/ 경로에만 {r}")
        if r.role == ANYONE and r.cam:
            raise ValueError(f"경로 표: 누구나 줄은 공기계를 고르지 않는다(cam=False) {r}")
        if "*" in r.path[:-1]:
            raise ValueError(f"경로 표: * 는 끝에만 {r}")
        if (r.method, r.path) in seen:
            raise ValueError(f"경로 표: 겹침 {r}")
        seen.add((r.method, r.path))
        if handler_cls is not None and not callable(getattr(handler_cls, r.handler, None)):
            raise ValueError(f"경로 표: 처리 함수 없음 {r}")


_EXACT = {(r.method, r.path): r for r in ROUTES if not r.path.endswith("*")}
_PREFIX = [r for r in ROUTES if r.path.endswith("*")]


def find(method: str, path: str) -> Route | None:
    """(메서드, 경로)에 맞는 줄. 없으면 None."""
    r = _EXACT.get((method, path))
    if r is not None:
        return r
    for r in _PREFIX:
        if r.method == method and path.startswith(r.path[:-1]):
            return r
    return None


def allowed(route: Route | None, role: str) -> bool:
    """로그인한 웹 요청(role: "guest"·"admin")이 이 줄을 쓸 수 있는가. 표에 없는 경로는 관리자만 지나가
    공기계를 고른 뒤 404 를 받는다(나누기 전과 같은 순서). 모르는 권한은 아무도 못 쓴다"""
    if route is None:
        return role == "admin"
    if route.role == GUEST:
        return role in ("guest", "admin")
    if route.role == ADMIN:
        return role == "admin"
    return False


check()
