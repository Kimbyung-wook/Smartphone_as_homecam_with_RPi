# 공기계 ↔ RPi 인터페이스 (IFC)

- 상태: 공기계 앱 담당과 RPi 서버 담당이 합의함(2026-12-04). **PM 확정(TBD-02)**
  - 실시간 방식(fMP4 + MSE)과 영상통화 경로(시그널링은 RPi 전달, 미디어는 직접 연결)는 PM이 확정했다.
  - 통화 허용(IFV-04)은 사용자가 정했다: 허용이 꺼져도 진행 중 통화는 유지, 허용은 스위치를 켠 뒤 1분.
- 이 파일이 IFC의 유일한 기준이다(PM 확정). RPi 쪽 문서와 시뮬레이터는 이 파일을 가리킨다.
- 바꿀 때는 RPi 담당과 합의한 뒤 공기계 앱 담당이 고친다.
- 구현
  - 공기계: `android-app/app/src/main/java/com/homecam/cam/http/CamApi.kt`, 단위 시험 `ApiTest.kt`
  - RPi 시뮬레이터: `rpi-server/sim/camsim.py`(같은 응답을 내도록 맞춤)
- 비밀값, IP, 실제 포트는 적지 않는다. 숫자는 기본값이며 설정으로 바꾼다.

## 1. 구조

```mermaid
flowchart LR
  subgraph CAM["공기계 앱 (HTTP 서버)"]
    API["IFC 엔드포인트"]
  end
  subgraph RPI["RPi 서버 (클라이언트)"]
    HC["홈캠 서버"]
  end
  PHONE["스마트폰 브라우저"]
  HC -- "GET /events/stream (SSE 상시 연결)" --> API
  HC -- "GET /live (fMP4 1개 연결)" --> API
  HC -- "녹화 목록·파일, 설정, 상태, 통화 허용" --> API
  HC -- "POST /call/offer 전달" --> API
  HC -- "PUT /update/offer, /update/apk (앱 업데이트)" --> API
  PHONE -- "웹 화면, 실시간(MSE), 녹화 재생" --> HC
  PHONE <-. "WebRTC 미디어 (집 안 직접 연결)" .-> CAM
```

- 공기계는 HTTP 서버만 한다. RPi가 항상 요청한다. 공기계는 RPi 주소를 몰라도 된다.
- 공기계 주소는 공유기 DHCP 예약으로 고정한다(IFC-10).
- RPi는 공기계에 실시간 연결 하나만 열고, 여러 스마트폰에 나눠 보낸다(VIEW-05).
- RPi는 녹화를 저장하지 않고 받은 그대로 흘려보낸다(REC-07).

## 2. 공통 규칙
- 전송: 집 안 네트워크 HTTP/1.1, JSON(UTF-8). 응답 뒤 연결을 닫는다.
- 인증(IFC-09)
  - 모든 요청에 `X-Cam-Token` 헤더. 홈캠 전용 무작위 값(16글자 이상)을 RPi 설정과 공기계 앱에 같이 넣는다.
  - 쿼리 문자열의 토큰은 받지 않는다.
  - 틀리거나 없으면 401, 공기계에 토큰을 아직 넣지 않았으면 503(`token_not_set`).
- 접근 제한(SECR-02, 공기계)
  - 받는 주소: 공기계 Wi-Fi IPv4 주소와 루프백(adb forward 시험용)만. 모바일 데이터·핫스팟·IPv6 전역 주소에서는 받지 않는다. Wi-Fi 주소가 바뀌면 서버를 다시 연다(그때 연결이 끊기고 RPi는 다시 붙는다)
  - 허용 IP: 공기계 설정의 목록에 있는 IP만 받는다. 목록이 비어 있으면 토큰이 맞는 첫 접속 IP(= RPi)를 기억한다. 루프백은 항상 허용. 목록은 공기계 화면에서 고치거나 비울 수 있다
  - 목록 밖 IP는 토큰 검사 전에 403 `ip_not_allowed`
  - 같은 IP에서 10분 안에 토큰이 5번 틀리면 그 IP를 10분 동안 429 `too_many_failures`
  - 모든 요청을 공기계 파일(앱 전용 폴더, 1MB씩 두 판)에 기록하고 SSE `access`로 RPi에 보낸다(IFC-02·05·08 절)
- 시각: 모두 Unix epoch 밀리초(`*_ms`). 공기계는 자동 시간(NTP)을 켠다.
- 오류: `{"ok": false, "error": "<짧은 코드>"}` + 상태 코드. 오류 원문은 넣지 않는다.

| 상태 코드 | 뜻 | 예 |
|---|---|---|
| 400 | 형식 오류, 범위 밖 값 | `bad_json`, `out_of_range:fps`, `q_must_be_lq_or_hq`, `sdp_required`, `bad_sdp`, `update_mismatch` |
| 401 | 인증 실패 | `unauthorized` |
| 403 | 통화 허용·통화 받기 꺼짐, 허용 IP 아님 | `call_not_enabled`, `ip_not_allowed` |
| 404 | 없음 | `not_found` |
| 405 | 메서드 오류 | `method_not_allowed` |
| 409 | 충돌 | `config_version_conflict`, `call_busy`, `update_not_requested` |
| 411 | 길이 없음 | `length_required`(APK 본문에 Content-Length 없음) |
| 413 | 너무 큼 | `body_too_large`, `update_too_large` |
| 416 | Range 범위 밖 | — |
| 429 | 토큰 실패가 너무 많음 | `too_many_failures` |
| 500 | 공기계 내부 오류 | `call_setup_failed` |
| 503 | 준비 안 됨 | `not_ready`(실시간 인코더 준비 전), `token_not_set` |

## 3. 엔드포인트

| ID | 요청 | 응답·동작 |
|---|---|---|
| IFC-01 | `GET /live?q=lq\|hq` | 실시간 fMP4(chunked). 기본 `lq` |
| IFC-02, 05, 08 | `GET /events/stream` | SSE. `status`, `detect`, `breath`, `heartbeat` |
| IFC-03 | `GET /recordings?q=lq\|hq&from=<ms>&to=<ms>` | 녹화 목록 |
| IFC-04 | `GET`/`HEAD /recordings/<id>.mp4` | 녹화 파일. Range 지원 |
| IFC-04 | `GET /recordings/<id>/thumb.jpg` | 첫 화면 썸네일(가로 320, JPEG) |
| IFC-05 | `GET /status` | 상태 |
| IFC-06 | `GET`/`PUT /call-enable` | 영상통화 허용 |
| IFC-07 | `GET`/`PUT /config` | 설정 |
| IFC-07 | `GET /lenses` | 쓸 수 있는 렌즈 목록(CAM-11) |
| IFV-01 | `POST /call/offer` | WebRTC 통화 시작(SDP 교환) |
| IFV-01 | `POST /call/hangup` | 통화 종료 |
| IFC-12 | `PUT /update/offer` | 앱 새 버전 제안 |
| IFC-12 | `PUT /update/apk` | 앱 APK 보내기(사람이 공기계에서 승인한 뒤만) |
| IFC-13 | `POST /breath/rec/start`·`stop`·`mark`, `GET /breath/rec/status`·`file`, `DELETE /breath/rec` | 점 움직임 기록(시험 도구, 관리자만) |

### IFC-01 실시간: `GET /live?q=lq|hq`
- fMP4(H.264 + AAC-LC 48kHz 모노), `Transfer-Encoding: chunked`
- 보내는 순서: init 세그먼트(`ftyp`+`moov`) → 키프레임으로 시작하는 조각부터 `moof`+`mdat` 반복
- 조각 길이는 0.1초 이하다(30fps에서 3프레임). 합의한 상한 0.5초 안에서 지연을 줄이려고 짧게 했다. 키프레임 간격은 1초다. 조각이 키프레임에서 시작하지 않을 수도 있다.
- 새 연결이 붙으면 공기계가 그 화질 인코더에 키프레임을 바로 요청한다. 다음 정기 키프레임을 기다리지 않아 첫 조각이 빨리 온다(에뮬레이터 평균 0.13초). 0.5초 안에 다시 붙으면 요청하지 않는다.
- 영상과 음성 시각(`tfdt`)은 같은 시계 기준이다. 새 연결의 첫 조각에서 음성은 영상 키프레임과 같은 시각(±1 AAC 프레임)부터 시작한다.
- 헤더 `X-Codecs`: MSE `addSourceBuffer`에 넘길 코덱 문자열. 예: `avc1.42e01f,mp4a.40.2`
- H.264: B프레임 없음
  - `lq`(녹화와 실시간): Constrained Baseline 우선, 안 되면 Baseline
  - `hq`(녹화, 웹에서 "고화질로 보기"): High 우선, 안 되면 Main
- 공기계 쪽 큐가 약 8초 넘게 밀리면 연결을 끊는다. RPi는 다시 연결한다.
- 촬영 파이프라인을 다시 시작하면(과열, 화질 설정 변경) 연결이 끊긴다. RPi는 다시 연결하고 새 init 세그먼트를 받는다.

### IFC-02·05·08 이벤트 스트림: `GET /events/stream`
- `text/event-stream`. RPi는 이 연결을 항상 열어 둔다.

| 이벤트 | 보내는 때 | data |
|---|---|---|
| `status` | 연결 직후 1번, 이후 10초마다. 영상통화가 시작·끝날 때, 앱 업데이트 상태가 바뀔 때도 바로 1번 | IFC-05 상태 JSON |
| `detect` | 감지할 때(종류별 1초에 한 번까지) | 감지 메시지 |
| `breath` | 호흡수 추정(IFC-07 `breath_enabled`)이 켜져 있을 때 1초에 한 번, 상태가 바뀌면 바로. 끄는 순간 1번 | 호흡 메시지 |
| `heartbeat` | 5초 동안 보낸 것이 없을 때 | `{"ts_ms": …}` |
| `access` | 공기계 API 요청마다(SECR-02). 실패는 같은 IP에서 1초에 한 번까지만(나머지는 공기계 파일에만) | 접속 기록 |
| `update_request` | 사람이 공기계에서 앱 업데이트를 승인했을 때(IFC-12). 바로 뒤에 `status`도 보냄 | `{"version": "0.4.0", "sha256": "…"}` |

- 접속 기록(`access`)
  ```json
  {"ts_ms": 1733300000000, "ip": "192.0.2.10", "method": "GET", "path": "/recordings/hq_1_2_m_1.mp4", "status": 200, "result": "ok"}
  ```
  - `result`: `ok`, `ip_not_allowed`, `token_bad`, `too_many_failures`, `token_not_set`
  - `path`에는 쿼리 문자열을 넣지 않는다. 토큰·본문도 넣지 않는다. 예의 주소는 문서용 예약 주소다
  - RPi는 이 이벤트를 감사 로그에 합친다. 필요 없는 것(예: RPi 자신의 성공한 썸네일 요청)은 RPi가 거른다
- `camera_ok`(IFC-08, TBD-10): RPi는 이 연결에서 15초 동안 아무것도 못 받으면 false로 본다.
- 감지 메시지
  ```json
  {"type": "motion", "seq": 12, "ts_ms": 1733300000000, "level": 37, "event_id": "ev_1733300000000"}
  ```
  | 필드 | 뜻 |
  |---|---|
  | `type` | `motion` 또는 `sound` |
  | `seq` | 종류별 공기계 번호. 앱이 다시 시작하면 1부터. RPi 판정에는 쓰지 않음 |
  | `ts_ms` | 감지 시각 |
  | `level` | 움직임: 감지 영역 안 바뀐 칸 비율(%), 소리: dBFS |
  | `event_id` | `ev_<첫 감지 ms>`. 같은 이벤트 동안 같은 값. 이벤트가 최대 길이(10분)로 나뉘면 새 값 |
- RPi 판정
  - 새 `event_id`이거나 직전에 inactive였을 때만 `*_seq` + 1(알림 반복 방지, NOTI-02)
  - 같은 `event_id`는 최소 유지 시간(30초)만 다시 시작한다(ST-10).
  - 고화질 녹화 시작·종료는 공기계가 정한다(TBD-03). RPi가 꺼져 있어도 녹화는 된다.
- 호흡 메시지(시험판, **참고용이며 의료기기도 무호흡 경보기도 아님**)
  ```json
  {"ts_ms": 1733300000000, "state": "MEASURING", "bpm": 42.0, "confidence": 0.8, "reason": null, "warmup_left_s": null,
   "roi": [0.25, 0.25, 0.5, 0.5], "watch": [],
   "tracks": {"end_ts_ms": 1733299999950, "end_media_us": 81234567, "end_media_us_hq": 81200000, "dt_ms": 200, "idx": [0, 1],
              "xy": [[0.0001, -0.0021, 0.00012, -0.0018], [null, null, 0.00008, 0.0011]]},
   "region": [0.4, 0.3, 0.2, 0.2], "points": [[0.45, 0.35], [0.47, 0.36]], "vectors": [[0.02, 1.0], [0.05, 0.71]],
   "wave": {"end_ts_ms": 1733299999950, "end_media_us": 81234567, "end_media_us_hq": 81200000, "dt_ms": 100, "v": [0.12, 0.35, 0.61]}, "frame": [640, 480]}
  ```
  | 필드 | 뜻 |
  |---|---|
  | `ts_ms` | 보낸 시각(다른 이벤트와 같은 벽시계, ms) |
  | `state` | `WARMUP`(모으는 중, 최소 15초), `MEASURING`(주기가 뚜렷함), `MOVING`(뒤척임·큰 흔들림), `NO_SIGNAL`(잴 수 없음. 호흡이 없다는 뜻이 아님), `OFF`(끔) |
  | `bpm` | 추정 분당 호흡수(소수 1자리). `MEASURING`에서만 있고 다른 상태에서는 null<br>재는 범위는 0.2~1.5Hz(분당 12~90회). 봉우리가 범위 끝 칸이거나 범위 아래에 더 큰 힘이 있으면 숫자를 내지 않는다(`no_periodic_motion`)<br>한계: 점마다 잡음이 실기 수준(약 0.1px)이면 진폭 0.5px 미만(640x480 분석 화소)의 숨은 잴 수 없다 |
  | `confidence` | 0~1. 주기가 얼마나 뚜렷한지이며 호흡이 맞을 확률이 아니다 |
  | `reason` | 숫자를 내지 않는 까닭. `collecting`, `confirming`, `few_features`, `moving`, `settling`(`MOVING`: 움직임이 그친 뒤 이불이 제자리로 돌아오기를 기다림, IFC-07 `breath_tune.settle`), `no_periodic_motion`, `incoherent`, `irregular`, `signal_faded`, `background_same_rhythm`, `unstable_features`(점이 잡음에 흔들려 믿고 따라갈 수 없음), `too_dark`(같은 까닭인데 평균 휘도가 40 미만), `no_reference`(흔들림의 기준을 믿을 수 없음: 기준이 된 점 대부분이 공통 흔들림과 맞지 않는 때가 잦거나, 정지한 점에 둘러싸이지 않은 움직임을 네 번 넘게 빼야 함), `invalid_value`(계산 오류로 숫자가 유한하지 않음). `MEASURING`이면 null |
  | `warmup_left_s` | `WARMUP`·`collecting`일 때만: 이대로 가만히 있으면 측정 구간(15초)이 찰 때까지 남은 초(0~15, 소수 1자리). 모아 둔 첫 표본의 시각으로 센다. 움직임이나 점 다시 고르기로 구간이 처음부터 시작하면 15로 돌아간다. 구간이 차도 숫자는 확인(`confirming`)을 거친 뒤에 나온다. 그 밖의 상태, `confirming`, 아직 점을 고르기 전에는 null |
  | `region` | 고른 점을 감싼 영역 [x, y, w, h]. 없으면 null |
  | `points` | 고른 특징점 [x, y]. 점수가 높은 순으로 최대 40개. `WARMUP`(`confirming`)에도 올 수 있다. 없으면 빈 배열 |
  | `vectors` | `points`와 같은 순서의 [dx, dy]. 고른 점이 함께 오르내리는 방향과 상대 크기(가장 큰 점이 길이 1). `MEASURING`에서만 있고 다른 상태에서는 빈 배열 |
  | `wave` | 최근 3초 신호. `end_ts_ms`: 마지막 표본의 시각(벽시계), `dt_ms`: 표본 간격(100), `v`: 표본(오래된 것부터). 분석 구간(최대 20초) 전체 신호의 최대 진폭으로 나눠 -1~1. `end_media_us`·`end_media_us_hq`: 마지막 표본 시각을 저화질·고화질 실시간 fMP4 시각(tfdt를 µs로 바꾼 값)으로 적은 것(정수). 그 실시간 스트림이 아직 시작되지 않았으면 키가 없다. `MEASURING`에서만 있고 다른 상태에서는 null |
  | `roi` | 지금 적용 중인 측정 영역 [x, y, w, h](분석 좌표 0~1, IFC-07 `breath_roi`). 없으면 null. `OFF`가 아니면 모든 상태에서 온다 |
  | `watch` | 지금 따라가고 있는 점의 위치 [x, y](0~1). 화면에 고르게 최대 40개(서로 먼 점부터). `WARMUP`, `MOVING`, `NO_SIGNAL`에서만 있고 `MEASURING`에서는 빈 배열. 점이 없으면 빈 배열. 화면에는 "보고 있는 점"으로 제자리에만 그린다 |
  | `tracks` | `MEASURING`에서만. `points` 앞쪽(점수가 높은 순) 최대 12개의 최근 3초 움직임. 다른 상태에서는 null(빈 침대의 잡음을 숨처럼 보이지 않게) |
  | `tracks.end_ts_ms` | 마지막 표본 시각(벽시계). `end_media_us`·`end_media_us_hq`는 `wave`와 같은 기준 |
  | `tracks.dt_ms` | 표본 간격(200). 표본은 16개(3초) |
  | `tracks.idx` | `points`의 번호 |
  | `tracks.xy` | `idx`와 같은 순서. 점마다 [dx0, dy0, dx1, dy1, ...](오래된 것부터, 소수 5자리). 점마다 실제로 잰 변위(0~1 좌표)에서 공통 흔들림(이동·회전·확대)을 빼고 3초 구간의 직선 추세를 없앤 값. 주성분으로 되만든 값이 아니다. 확대하지 않은 값 그대로이며 확대는 웹이 하고 배율을 표시한다. 그 시각에 놓친 표본은 null(이어 채우지 않음) |
  | `frame` | 좌표의 기준인 분석 영상 크기 [640, 480] |
  | `tuned` | 시험 값(IFC-07 `breath_tune`) 가운데 기본값과 다른 값이 하나라도 있으면 참. 값은 보내지 않는다(관리자는 IFC-05 `breath_diag.tune`). 손님에게도 이 참·거짓만 간다 |
  | `move_cause` | `MOVING`일 때만: 마지막으로 실제 움직임을 잡은 까닭. `common`(카메라·침대가 통째로 흔들림), `moved`(점이 움직임), `few_points`(점을 따라가지 못함), `detector`(기존 움직임 감지). 겹치면 `common`, `moved`, `detector` 순으로 앞선 것. 움직임이 그친 뒤 잠잠해지기를 기다리는 동안(IFC-07 `breath_tune.calm_s`)은 앞 값을 둔다. 그 밖의 상태는 null |
  | `moved_ago_ms` | 마지막으로 `moved`(점이 움직임)를 잡은 때부터 이 메시지를 만든 때까지 지난 ms(공기계 단조 시계). 화면의 "마지막 움직임 N초 전"에 쓴다. 뒤에 `common`·`detector`가 와도 앞의 `moved` 시점을 지우지 않는다. 잠잠해지기를 기다리는 동안에도 0으로 돌아가지 않고 늘어난다. 측정 영역·시험 값을 바꿔 다시 재도 남는다. 켠 뒤 한 번도 없으면 null. `OFF`가 아니면 모든 상태에서 온다 |
  - 좌표(`region`, `points`, `vectors`)는 모두 분석 영상(회전·반전 전) 기준 0~1이고 왼쪽 위가 (0, 0)이다
    - 실시간 영상 위에 그릴 때는 IFC-05 `stream_fov`로 영상마다 잘린 부분을 반영하고, 그 뒤 `upright_rotation`으로 돌린다
    - `vectors`는 방향이므로 같은 변환의 축척·회전만 적용한다(옮기지 않음)
  - 점의 순간 위치 변화 ≈ `vectors` × `wave.v`. 부호는 평가마다 앞 결과에 이어지게 맞춘다. 점을 다시 고른 뒤(뒤척임 등)에는 가까운 옛 점과 맞추고, 맞출 점이 없으면 부호가 바뀔 수 있다
  - 영상과 맞추기
    - 실시간 영상은 늦게 보이므로 웹은 `end_media_us`로 지금 보이는 프레임에 물결을 맞춘다
    - 저화질과 고화질은 tfdt 기준점이 다르다(각 실시간 스트림의 첫 키프레임이 0). 그래서 값을 따로 준다. 촬영을 다시 시작하면 기준점이 새로 정해진다
    - 인코더 pts가 카메라 시각(분석 영상의 img.timestamp)과 같다는 것(Surface 입력)에 기대는 값이다. 표본 시각은 0.1초 평균의 가운데라 실제 프레임 시각과 최대 약 0.05초 어긋난다
  - 들숨·날숨은 영상만으로 정할 수 없으므로 그런 이름을 쓰지 않는다. 방향은 "함께 움직이는 쪽"일 뿐이다
  - 끄는 순간 `{"ts_ms": …, "state": "OFF"}`를 1번 보낸다. 꺼져 있으면 보내지 않는다
  - 영상은 0.1초 간격으로 평균 낸 뒤 분석하고, 결과는 1초에 한 번 다시 판정한다. 평가 사이의 메시지는 앞 판정을 그대로 싣는다(`wave.end_ts_ms`가 그대로)
  - RPi는 형식과 범위를 검사하고 최신 값만 메모리에 둔다. 5초 넘게 새 값이 없으면 `OFFLINE`으로 보고 숫자를 지운다(RPi·웹이 판정. 공기계는 `OFFLINE`을 보내지 않음)
  - 호흡 상태로 알림이나 SmartThings 이벤트를 만들지 않는다. 집 밖으로 보내지 않는다

### IFC-03 녹화 목록: `GET /recordings?q=lq|hq&from=<ms>&to=<ms>`
- `[from, to]`와 겹치는 녹화. `from`, `to`를 빼면 전체. 한 번에 최대 5000개.
- 쓰는 중인 파일은 넣지 않는다(저화질은 최대 60초, 고화질은 이벤트가 끝난 뒤에 나타남).
- 응답 예
  ```json
  {"ok": true, "q": "hq", "items": [
    {"id": "hq_1733299995000_1733300030000_ms_1733300000000", "start_ms": 1733299995000,
     "end_ms": 1733300030000, "bytes": 17500000, "triggers": ["motion", "sound"], "event_id": "ev_1733300000000"}]}
  ```
- `triggers`, `event_id`는 `hq`에만 있다. RPi 타임라인의 꺾쇠는 `hq` 목록으로 그린다(VIEW-04).
- 녹화 ID 형식(STO-05, TBD-07)
  - 저화질: `lq_<시작ms>_<끝ms>` (60초 단위)
  - 고화질: `hq_<시작ms>_<끝ms>_<원인>_<이벤트 시작ms>`
    - 원인: `m` 움직임, `s` 소리, `ms` 둘 다
    - 시작ms는 사전 버퍼(5초)를 포함한 녹화 시작이다.
  - ID에는 영문 소문자, 숫자, `_`만 쓴다. RPi가 받는 글자(`A-Z a-z 0-9 _ . -`) 안에 있다. 형식이 틀린 ID는 404다.

### IFC-04 녹화 파일: `GET`/`HEAD /recordings/<id>.mp4`
- MP4(H.264 + AAC) 파일 그대로. `Accept-Ranges: bytes`, `Content-Length`
- `Range: bytes=a-b`, `bytes=a-`, `bytes=-n` 하나만 지원한다(206). 범위 밖이면 416. 여러 구간 요청은 전체(200)로 답한다.
- `moov`는 파일 끝에 있다(MediaMuxer). 브라우저는 Range로 끝을 먼저 읽는다.
- 썸네일 `GET /recordings/<id>/thumb.jpg`: 첫 화면, 가로 320 JPEG. 만들 수 없으면 404.

### IFC-05 상태: `GET /status`
```json
{"ok": true, "app_version": "0.1.0", "build_date": "2026-12-04", "uptime_s": 3600, "start_reason": "boot", "battery_temp_c": 36.5, "battery_pct": 80, "plugged": true,
 "thermal_status": 1, "storage_free_bytes": 0, "quota_bytes": 64000000000,
 "lq_used_bytes": 0, "hq_used_bytes": 0, "lq_oldest_ms": null, "hq_recording": false,
 "hq_enabled": true, "call_enabled": false, "call_active": false,
 "lq_fps": 30.0, "hq_fps": 30.0, "camera_running": true,
 "hq_width": 1920, "hq_height": 1080, "lq_width": 720, "lq_height": 480, "fps": 30,
 "lens_id": "cam-0", "zoom": 1.0, "lens_missing": false,
 "focus_mode": "point", "focus_x": 0.62, "focus_y": 0.35, "focus_modes": ["auto", "point", "far"], "focus_state": "focused", "focus_distance_dpt": 0.25,
 "focus_af": "once", "focus_diag": {"af_mode": "auto", "af_region_requested": [3500, 900, 3900, 1200], "af_region_result": [3500, 900, 3900, 1200, 1000],
                "af_fov": [0, 0, 4000, 3000], "crop_region": [0, 0, 4000, 3000], "zoom_ratio": 1.0, "af_trigger_ms": 1733300000000},
 "noise_modes": ["auto", "off", "high"], "noise_mode": "high",
 "capture_diag": {"noise_reduction": "high_quality", "exposure_ms": 33.3, "iso": 1600},
 "camera_caps": {"hardware_level": "level_3", "max_proc_streams": 3, "analysis_size": [640, 480], "three_streams": true,
                 "yuv_4_3": [{"size": [1280, 960], "min_frame_ms": 33.3, "fps30": true, "four_streams": false}], "query_ms": 40, "error": null},
 "enc_diag": {"lq": {"kbps": 620, "kbit_per_frame": 20.7, "key_max_ms": 1000}, "hq": {"kbps": 4090, "kbit_per_frame": 136.3, "key_max_ms": 1000}},
 "night_active": false, "night_lux": 3.2, "night_source": "camera", "night_camera_lux": 3.2, "night_sensor_lux": null, "night_reason": "auto", "night_fps_range": [30, 30],
 "device_orientation": 0, "upright_rotation": 90, "orientation_state": "ok", "orientation_source": "sensor",
 "update_state": "none", "update_version": null, "update_error": null,
 "last_auto_start": {"trigger": "update", "received_ms": 1733300000000, "launch": "ok", "notified": true,
                     "activity_ms": 1733300000400, "service_ms": 1733300000600, "service_reason": "update"},
 "last_crash": null}
```
- `app_version`: 공기계 앱 버전(저장소 루트 `VERSION`, X.Y.Z). `build_date`: 빌드 일자(YYYY-MM-DD, 한국 시각). RPi가 웹 상태 화면에 보여 줄 수 있다.
- `device_model`: 공기계 모델의 짧은 이름(예: `S21U`, `Note8`, `S8`). 표에 없는 모델은 Android `Build.MODEL` 그대로(예: `SM-A525N`), 알 수 없으면 `unknown`. 공기계를 여러 대 쓸 때 웹 상태 화면에서 구분용으로 보여 줄 수 있다. 카메라 이름은 RPi 설정 값을 쓴다
- `start_reason`: 이번에 서비스가 시작된 까닭. 자동 시작이 됐는지 adb 없이 가리는 진단 값(PM 결정)
  - `boot`: 재부팅 뒤 자동 시작, `update`: 앱 업데이트 뒤 자동 시작, `restart`: 비정상 종료나 시스템 정리 뒤 다시 살림(시스템의 서비스 재시작 또는 앱 감시 알람), `manual`: 사람이 공기계 화면에서 "시작"을 누름
- `last_auto_start`: 마지막 자동 시작의 단계별 기록(PM 결정). 자동 시작 요청이 없었으면 null
  - `trigger`: 무엇으로 시작했나. `boot`, `update`, `restart`(`start_reason`과 같은 값)
  - `received_ms`: 공기계가 시스템 알림(재부팅·업데이트)을 받은 시각
  - `launch`: 화면 띄우기 요청 결과. `ok`(요청함), `no_overlay`("다른 앱 위에 표시" 권한 없음), `failed:<예외 이름>`
    - Android는 화면 띄우기가 막혀도 알려 주지 않는다. `ok`여도 `activity_ms`가 null이면 막힌 것이다
  - `notified`: "홈캠이 꺼져 있습니다. 눌러서 다시 시작하세요" 알림을 띄웠는지. 알림 권한이 꺼져 있으면 false. 서비스가 시작되면 알림을 지운다
  - `activity_ms`: 화면이 자동 시작 요청을 받은 시각. null이면 화면이 뜨지 않음
  - `service_ms`, `service_reason`: 그 뒤 처음 서비스가 시작된 시각과 까닭. 알림이나 "시작" 버튼으로 켰으면 `manual`
  - 읽는 법: `activity_ms`가 있고 `service_reason`이 `trigger`와 같으면 자동 시작 성공. `activity_ms`가 null이고 `service_reason`이 `manual`이면 자동 시작이 막혀 사람이 켠 것
- `last_crash`: 앱의 마지막 비정상 종료. 없으면 null. `{"ts_ms", "type"(예외 이름), "where"(앱 코드의 첫 위치, 예: "CamService.startAll:210")}`. 예외 메시지는 넣지 않는다
  - 비정상 종료 뒤에는 대화상자 없이 바로 다시 시작한다. 그래서 `last_crash`가 있고 `start_reason`이 `restart`이면 스스로 복구한 것이다
- `thermal_status`: Android 과열 상태(0 없음 ~ 4 이상 위험). Android 9(API 28) 공기계에는 이 API가 없어 -1(모름)이다
  - 그때 앱은 `battery_temp_c`로 과열을 판정한다(45°C 이상 30초면 고화질 끔, 40°C 이하 5분이면 되살림)
- `hq_enabled`: 과열로 고화질 인코더를 껐으면 false
- `record_audio`: 녹음 켜기/끄기의 실제 적용 값(IFC-07 `record_audio`). false면 녹화와 실시간의 소리가 무음이다(트랙은 있음)
- `call_accept`: 통화 받기 설정값(IFC-07 `call_accept`). false면 `call_enabled`와 관계없이 offer를 거절한다
- `update_state`, `update_version`, `update_error`: 앱 업데이트 진행(IFC-12)
- `hq_width`, `hq_height`, `lq_width`, `lq_height`, `fps`: 지금 촬영 파이프라인이 실제로 쓰는 값. 설정한 크기를 지원하지 않아 바꿔 쓰면 바뀐 값이라 `/config`와 다를 수 있다(예: 설정 848×480 → 실제 720×480). 카메라가 꺼져 있으면 null
- `upright_rotation`: 지금 나가는 영상(실시간·녹화 프레임 그대로)을 똑바로 보려면 화면에서 시계 방향으로 돌릴 각도(0, 90, 180, 270). 공기계 자세, 카메라 센서 방향, 전면·후면을 공기계가 계산한 값이다. 웹 화면 회전 "자동"은 이 값을 실시간과 녹화 재생에 그대로 쓴다
- `device_orientation`: 공기계 자세. 세로 정방향 0, 시계 방향으로 돌린 각도(90, 180, 270). 참고용
  - 가속도 센서를 5Hz로 읽어 흔들림을 걸러 낸다. 새 자세가 1초 이어져야 바뀐다(센서가 잰 시각 기준). 바닥에 누우면 마지막 값을 유지한다
  - 돌린 뒤 바뀐 값이 상태 알림으로 나가기까지 약 2초
  - 마지막으로 센서로 확인한 자세를 공기계에 저장한다. 앱이 다시 시작하거나 업데이트된 뒤 누워 있어도 저장한 자세로 `upright_rotation`을 보낸다(사용자 결정). 렌즈를 바꾸면 저장한 자세와 새 렌즈 기준으로 다시 계산한다
  - 한 번도 세워진 적이 없으면 둘 다 null(웹은 0으로 본다)
- `orientation_state`: 자세 감지 진단. 값이 null이거나 이상할 때 원인을 가리는 데 쓴다
  - `ok`: 세워져 있고 이번 실행에서 센서로 자세를 확인함
  - `flat`: 지금 누워 있음(수평에서 약 27° 안쪽. 바닥·천장을 향함). 앞서 알던 자세(저장 값 포함)가 있으면 그 값을 유지한다. 아래를 내려다보게 단 경우는 원리상 계속 `flat`이므로 웹은 수동 회전을 쓴다
  - `waiting`: 센서 값을 아직 못 받았거나, 새 자세가 1초 이어지기를 기다리는 중(저장 값과 다른 자세로 세워진 경우 포함)
- `orientation_source`: `device_orientation`이 어디서 왔는지
  - `sensor`: 이번 실행에서 센서로 확인한 값
  - `saved`: 지난 실행에서 저장한 값(이번 실행에서는 아직 세워진 적이 없음)
  - null: 자세를 모름
  - `no_sensor`: 가속도 센서가 없거나 등록하지 못함
  - `upright_rotation`이 바뀌면(자세나 렌즈가 바뀜) SSE `status`를 바로 보낸다
- 녹화 파일과 실시간 fMP4에는 회전 정보를 넣지 않는다. 넣으면 브라우저가 스스로 돌려 웹의 수동 회전과 겹치기 때문이다. 녹화한 뒤 자세가 바뀌면 지난 녹화도 지금 `upright_rotation`으로 돌아간다
- `lens_id`, `zoom`: 지금 실제로 쓰는 렌즈와 줌(CAM-11). 렌즈 시험이 끝나기 전에는 null
- 초점(CAM-12, IFC-07 초점)
  - `focus_mode`: 지금 실제로 쓰는 방식. 설정한 방식을 지금 렌즈가 지원하지 않으면 `auto`
  - `focus_x`, `focus_y`: 설정한 지점(프레임 좌표, `point`일 때만 씀)
  - `focus_modes`: 지금 렌즈가 지원하는 방식. 웹은 여기 없는 방식을 고를 수 없게 한다
  - `focus_state`: AF 상태. `inactive`, `scanning`, `focused`, `unfocused`, `locked`, `not_focused`, `unknown`. 카메라가 꺼져 있으면 null
  - `focus_distance_dpt`: 지금 초점 거리(디옵터 = 1/미터, 0은 무한대). 진단용. 렌즈가 보정되지 않았으면 대략값
  - `focus_af`: 지점 초점의 AF 방식(IFC-07 `focus_af`)
  - `focus_diag`: 초점 진단. 카메라가 꺼져 있으면 null
    - `af_mode`: 카메라가 실제로 쓴 AF 방식(`off`, `auto`, `continuous_video`, `continuous_picture` 등)
    - `af_region_requested`: 앱이 요청한 AF 영역 [left, top, right, bottom](3A 좌표계 픽셀). `point`가 아니면 null
    - `af_region_result`: 카메라가 실제로 쓴 AF 영역 [left, top, right, bottom, 가중치]. 요청과 다르거나 가중치가 0이면 카메라가 영역을 무시한 것
    - `af_fov`: 3A 좌표계에서 지금 화각이 차지하는 사각형
    - `crop_region`, `zoom_ratio`: 카메라가 실제로 쓴 크롭과 줌
    - `af_trigger_ms`: 마지막으로 한 번 훑기(`focus_af` `once`)를 시작한 시각
- 노이즈 제거(CAM-14, IFC-07 `noise_mode`)
  - `noise_modes`: 지금 렌즈가 지원하는 값. `auto`는 늘 있음. `off`·`high`는 렌즈의 NOISE_REDUCTION_AVAILABLE_NOISE_REDUCTION_MODES에 OFF·HIGH_QUALITY가 있을 때. 카메라가 꺼져 있어도 렌즈 정보로 채운다
  - `noise_mode`: 지금 실제로 쓰는 값. 설정한 값을 지금 렌즈가 지원하지 않으면 `auto`
  - 바꾸면 SSE `status`를 바로 보낸다
- `capture_diag`: 촬영 진단(CAM-16, 마지막 프레임의 CaptureResult). 카메라가 꺼져 있으면 null. 프레임마다 바뀌는 값이라 SSE `status` 주기(10초)와 `GET /status` 때만 실린다
  - `noise_reduction`: 카메라가 실제로 쓴 노이즈 제거 방식(`off`, `fast`, `high_quality`, `minimal`, `zero_shutter_lag`, 모르는 값은 숫자 문자열)
  - `exposure_ms`: 노출 시간(ms, 소수 한 자리). fps를 낮추면 최대 노출이 1/fps까지 길어질 수 있다
  - `iso`: 감도(SENSOR_SENSITIVITY)
  - 기기가 주지 않는 값은 null
- `camera_caps`: 카메라 능력 진단(지금 렌즈). 호흡 분석용 큰 YUV 스트림을 더할 수 있는지 실기에서 보려는 값이다. 카메라가 꺼져 있거나 아직 조회하지 않았으면 null
  - 촬영을 시작한 뒤(반복 요청을 건 뒤) 카메라마다 한 번 조회한다. 값을 읽기만 하고 세션·녹화·실시간은 바꾸지 않는다. 렌즈 시험 중에는 조회하지 않는다
  - `hardware_level`: `legacy`, `limited`, `full`, `level_3`, `external`(모르는 값은 숫자 문자열, 기기가 주지 않으면 `unknown`)
  - `max_proc_streams`: 함께 쓸 수 있는 처리 스트림(YUV·PRIV) 최대 수(REQUEST_MAX_NUM_OUTPUT_PROC). 모르면 null
  - `analysis_size`: 지금 분석 해상도 [가로, 세로]
  - `three_streams`: 지금 쓰는 출력 셋(고화질·저화질 인코더, 분석) 구성을 기기가 지원한다고 답했는지. 조회가 믿을 만한지 보는 기준(지금 열려 있으므로 true여야 한다). 모르면 null
  - `yuv_4_3`: 기기가 내보낼 수 있는 4:3 YUV 크기(작은 것부터)
    - `size`: [가로, 세로]. `min_frame_ms`: 최소 프레임 간격(ms, 소수 한 자리, 모르면 null). `fps30`: 30fps가 되는지(모르면 null)
    - `four_streams`: 지금 출력 셋에 이 크기를 더한 넷 구성을 기기가 지원한다고 답했는지(isSessionConfigurationSupported, Android 10+). 가로 960~2560 중 작은 것부터 6개만 묻는다. 묻지 않았거나 조회 실패, Android 9이면 null(모름)
    - true여도 실제로 열리는지, 30fps가 유지되는지는 따로 확인해야 한다(기기의 답일 뿐이다)
  - `query_ms`: 조회에 걸린 시간(ms). `error`: 조회가 중간에 실패했으면 예외 이름(그 뒤 값은 null), 없으면 null
- `enc_diag`: 인코더 실제 출력(CAM-16, 지난 10초). 카메라가 꺼져 있으면 null, 고화질이 꺼져 있으면 `hq`가 null
  - `kbps`: 실제 비트레이트
  - `kbit_per_frame`: 프레임당 kbit(= kbps / fps). 야간 모드에서 fps가 내려갈 때 프레임당 비트가 늘어나는지(줄지 않는지) 보는 값
  - `key_max_ms`: 가장 긴 키프레임 간격(ms). 1초 남짓이어야 정상
- 야간 모드(CAM-15, IFC-07 `night_*`)
  - `night_active`: 지금 야간 모드로 찍는지. 바뀌면 SSE `status`를 바로 보낸다
  - `night_source`: 지금 판단에 쓰는 밝기 소스(IFC-07 `night_source`). `camera` 또는 `sensor`
  - `night_lux`: 지금 소스의 값(소수 한 자리). 판단에 쓰는 값이다. 모르면 null
    - 10초 주기에 실린다. 마지막으로 보낸 값에서 25% 이상(아주 어두울 때는 최소 0.25) 바뀌면 바로 보내되, 많아도 2초에 한 번
    - `night_mode`가 `off`여도 보인다
  - `night_camera_lux`: 카메라로 추정한 장면 밝기(lux 비슷한 단위). `sensor`를 골라도 계속 잰다(비교용). 카메라가 꺼져 있거나 아직 모르면 null
    - 추정값이다. 카메라는 비추는 곳에서 반사된 빛을 재므로 조도 센서와 숫자가 다르고 기종마다 다르다. 기준은 공기계별로 맞춘다
  - `night_sensor_lux`: 조도 센서 값(lux). `camera`를 골라도 낸다(비교용). 화면이 꺼지거나 켜지면 지우고, 그 뒤 유효한 값만 낸다(IFC-07 `night_source` `sensor`의 거르기 규칙). 없으면 null
  - `night_reason`: `off`(설정 꺼짐), `manual`(설정 `on`), `auto`(고른 소스로 판단 중), `no_sensor`(`auto`인데 고른 소스로 잴 수 없음: `camera`는 이 기종 카메라가 노출 시간·ISO를 주지 않음, `sensor`는 조도 센서가 없음. 켜지 않음)
  - `night_fps_range`: 지금 요청한 AE 범위 [아래, 위]. 낮에는 [fps, fps]. 카메라가 꺼져 있으면 null
  - 야간이면 `noise_mode`(실제 값)가 바뀔 수 있다(IFC-07 `night_mode`)
- 호흡수 추정(시험판, 관리자용 진단)
  - `breath_enabled`: 설정값(IFC-07 `breath_enabled`)
  - `breath_state`: 마지막 결과의 상태(IFC-02 호흡 메시지 `state`). 꺼져 있으면 `OFF`
  - `breath_ms_avg`, `breath_ms_max`: 0.1초 분석 한 번(1초마다 하는 판정 포함)의 평균·최대 처리 시간(ms). 앞 10초 구간 값. 아직 없으면 null
  - `breath_busy_pct`: 호흡 분석 스레드가 일한 시간 비율(%). 앞 10초 구간
  - `breath_frames`, `breath_skipped`: 앞 10초 동안 분석에 넣은 프레임 수, 밀려서 건너뛴 프레임 수. `breath_skipped_total`: 켠 뒤 건너뛴 프레임 수
    - 분석이 밀리면 호흡 분석만 프레임을 건너뛴다. 실시간 영상·녹화·감지는 영향을 받지 않는다(호흡 분석은 낮은 우선순위 스레드)
  - `breath_diag`: 왜 `MOVING`인지 보는 숫자. 앞 10초 구간(0.1초 분석마다 한 번씩 센 것). 영상·좌표는 넣지 않는다. 아직 없으면 null
    ```json
    {"steps": 100, "fps": 10.0, "bucket_frames_avg": 1.0, "luma_avg": 18.2, "luma_min": 17.5,
     "moving_steps": 97, "points_avg": 300.0, "tracked_avg": 289.4, "moved_avg": 0.0, "moved_max": 0, "scattered_avg": 0.0, "scattered_max": 0,
     "lost_avg": 9.8, "lost_max": 16, "common_px_max": 0.05, "limit": 9,
     "moving_by": {"moved": 60, "lost": 0, "common": 0, "few_points": 0, "detector": 5}}
    ```
    - `fps`: 호흡 분석에 실제로 넣은 초당 프레임 수(야간 모드에서 내려감). `bucket_frames_avg`: 0.1초 묶음 하나에 든 프레임 수 평균(1이면 평균 내는 효과가 없음)
    - `luma_avg`, `luma_min`: 0.1초 묶음의 평균 휘도(0~255)의 평균·최저. 어두운 방 진단용
    - `steps`: 0.1초 분석 횟수, `moving_steps`: 그중 결과가 `MOVING`인 횟수(움직임 뒤 2초 기다리는 동안 포함)
    - `points_avg`, `tracked_avg`: 추적 중인 점 수, 그중 이번에 따라간 점 수의 평균
    - `moved_avg`, `moved_max`: 0.1초 사이 1.5px보다 많이 움직인 점 가운데 센 점 수(이웃에 그렇게 움직인 점이 둘 이상 있거나, 이어서 움직인 점). MOVING 문턱 수(`limit`)와 견준다
    - `scattered_avg`, `scattered_max`: 1.5px보다 많이 움직였지만 따로 튀어 세지 않은 점 수. `lost_avg`, `lost_max`: 0.1초 사이 새로 놓친 점 수
    - `common_px_max`: 0.1초 사이 화면 전체가 함께 움직인 양(px)의 최대
    - `limit`: 움직인 점이 이 수 이상이면 움직임(추적 점의 3%, 최소 3)
    - `moving_by`: `MOVING`을 새로 일으킨 까닭별 횟수
      - `moved`: 움직인 점이 `limit` 이상
      - `lost`: 늘 0(놓친 점으로는 `MOVING`을 만들지 않는다. 어두운 방의 잡음에서는 가만히 있어도 0.1초마다 점의 25% 넘게 놓쳤다 다시 찾기 때문. 사용자 승인 2026-12-30). 키는 남겨 둔다
      - `common`: 공통 이동이 4.5px 초과
      - `few_points`: 따라간 점이 12개 미만
      - `detector`: 기존 움직임 감지(IFC-07 `breath_*` 참고)
    - `step_by`: 판정 전에 멈춘 0.1초 분석의 결과별 횟수. `collecting`(측정 구간 15초를 모으는 중), `few_features`(고른 점이 12개 미만), `too_dark`, `unstable_features`, `moving`, `settling`
    - `evals`: 판정(측정 구간이 찬 뒤 1초에 한 번) 횟수. `eval_by`: 판정 결과별 횟수. `measuring`, `confirming`(숫자를 내기 전 확인 중), 그 밖은 IFC-07 `breath` 메시지의 `reason`과 같다
    - `restart_by`: 측정 구간을 채우기 전에 점을 다시 고른 까닭별 횟수. `bad_reference`·`tune`은 구간이 찼어도 센다
      - `motion`: 뒤척임·흔들림(`MOVING`을 일으킨 0.1초마다 센다)
      - `stale`: 점을 많이 놓쳐 기준 영상이 낡음
      - `lost_at_start`: 고른 점을 처음부터 따라가지 못함
      - `few_points`: 고른 점이 12개 미만이라 다시 찾음
      - `bad_reference`: 움직임이 없는데 기준과 맞는 점이 모자란 때가 이어져 기준 영상을 다시 잡음(아래 IFC-07 `breath_*`)
      - `tune`: 시험 값(IFC-07 `breath_tune`)을 바꿔 처음부터 다시 잼
      - `too_slow`: 점을 기본보다 많이 쓰다 처리가 밀려 점을 줄이고 처음부터 다시 잼
    - `tune`: 지금 쓰는 시험 값 전체(바꾸지 않은 키는 기본값). 키는 IFC-07 `breath_tune`과 같다
    - `join_by`: 이어 재기(IFC-07 `breath_tune.join`)를 판단한 결과별 횟수
      - `joined`: 이음
      - `short_pre`: 움직이기 전 모은 실제 표본이 5초 미만. `repeat`: 측정 구간에 이미 이은 빈 구간이 있음. `long`: 3초 넘게 움직임
      - `common`·`few_points`: 그 까닭의 움직임(통째 흔들림, 점을 따라가지 못함)
      - `tracked`: 점을 다시 찾지 못함. `reference`: 공통 흔들림과 맞지 않음. `offset`: 제자리로 돌아오지 않음
    - `settle_by`: 자리 잡힘 보기(IFC-07 `breath_tune.settle`)의 결과별 횟수. `joined_late`: 제자리로 돌아오기를 기다렸다가 이음. `trimmed`: 새로 모은 표본의 앞부분(천천히 옮겨 가던 때)을 버림. `none`: 살피는 동안 버린 것이 없음
    - `trimmed_s_max`: 이 구간에서 한 번에 버린 가장 긴 앞부분(초, 소수 1자리)
    - `points_used`: 지금 고르는 점 수. `points_cut`: 시험 값보다 줄였으면 그 까닭(`too_slow`), 아니면 null
    - `last_eval`: 이 구간 마지막 판정의 재료. 이 구간에 판정이 없으면 null. 계산하기 전에 멈춘 단계의 값은 null. 주파수는 호흡수와 같은 뜻이라 넣지 않는다
      ```json
      {"reason": "irregular", "valid_points": 280, "amp_points": 120, "ratio_points": 30, "amp_max_px": 0.41, "amp_median_px": 0.05,
       "group": 18, "group_amp_px": 0.12, "peak_ratio": 0.48, "peak_at_edge": false, "autocorr": 0.31, "explained": 0.72,
       "excluded": 0, "recent_share": null, "back_px": null, "outside_share": null, "ref_avg": 0.93, "still_amp_px": 0.04}
      ```
      | 필드 | 뜻 | 숫자를 내는 조건 |
      |---|---|---|
      | `reason` | 판정 결과 | `measuring` |
      | `valid_points` | 구간 내내 따라간 측정 점 수 | |
      | `amp_points` | 그중 호흡 대역 봉우리 진폭이 0.03px 이상인 점 | |
      | `ratio_points` | 그중 봉우리 비율도 0.4 이상인 점(무리 후보) | |
      | `amp_max_px`, `amp_median_px` | 측정 점마다 호흡 대역 봉우리 진폭(px)의 최대·가운데값 | |
      | `group` | 마지막으로 고른 무리의 점 수 | 4 이상 |
      | `group_amp_px` | 그 무리의 숨 주기 진폭 평균(px) | |
      | `peak_ratio` | 무리 신호에서 봉우리(와 2배 주파수)가 차지하는 비율 | 0.6 이상 |
      | `peak_at_edge` | 봉우리가 호흡 대역 끝 칸이거나 대역 아래에 더 큰 힘이 있는지. 대역 밖의 숨이나 느린 흐름이 끝 숫자로 붙은 것일 수 있음 | false(true면 `no_periodic_motion`) |
      | `autocorr` | 한 주기 뒤 신호와의 자기상관 | 0.5 이상 |
      | `explained` | 무리 점들의 움직임 중 주성분 하나가 설명한 몫 | 0.5 이상(아니면 `incoherent`) |
      | `excluded` | 정지한 점에 둘러싸이지 않아 뺀 무리 수 | 4 이하(넘으면 `no_reference`) |
      | `recent_share` | 최근 4초 신호 크기 / 구간 전체 | 0.45 이상(아니면 `signal_faded`) |
      | `back_px` | 공통 흔들림의 숨 주기 진폭(px) | 0.1과 `group_amp_px`의 절반 중 큰 값 이하 |
      | `outside_share` | 숨 후보 밖을 보는 점 중 숨 주기로 크게 움직인 점의 비율 | 0.15 이하(또는 그런 점이 4개 미만) |
      | `ref_avg` | 공통 흔들림과 맞는 점(0.5px 안) 비율의 구간 평균 | 0.5 미만인 시각이 20% 이하(아니면 `no_reference`) |
      | `still_amp_px` | 무리 밖 점의 숨 주기 진폭 가운데값(px). 그 자리의 잡음 크기. `group_amp_px`와 견줌 | (조건 아님) |
  - `breath_tuned`: SSE `breath`의 `tuned`와 같다
  - `breath_stabilization_off`: 호흡 측정 때문에 끈 손떨림 보정(`video`, `optical`). 끄지 않았거나 렌즈가 지원하지 않으면 빈 배열
- `breath_view`: 분석 영상(0~1)이 저화질·고화질 영상 안의 어느 사각형인지 {"lq": [x, y, w, h], "hq": […]}(그 영상 기준 0~1). `stream_fov`에서 계산한 값이다. 영상 밖으로 잘린 쪽은 0~1을 벗어난다. 카메라가 꺼져 있으면 null
  - S21U 주 카메라(추정): lq [0, −0.0625, 1, 1.125], hq [0, −0.1667, 1, 1.3333]
  - 분석 좌표 (u, v)는 그 영상에서 (x + u × w, y + v × h)
- `stream_fov`: 스트림마다 화각(센서에서 쓰는 영역) 중 쓰는 부분 [x, y, w, h](화각 기준 0~1). `analysis`(분석 640×480), `lq`(저화질), `hq`(고화질, 꺼져 있으면 없음). 카메라가 꺼져 있으면 null
  - Camera2 규칙으로 계산한 값이다(실기에서 화면을 대 보아 확인하지 않음). RAW가 아닌 스트림은 화각 안에서 자기 가로세로비로 가장 큰 가운데 사각형을 잘라 크기를 맞춘다
  - 줌은 모든 스트림에 같이 적용되므로 이 값은 줌과 관계없다
  - 분석 좌표 (u, v)를 스트림 좌표로: x = (a.x + u × a.w − s.x) / s.w, y = (a.y + v × a.h − s.y) / s.h. a는 `analysis`, s는 `lq` 또는 `hq`. 0~1을 벗어나면 그 영상에서 보이지 않는 곳
  - S21U 주 카메라(센서 4:3으로 추정)의 예: 분석은 화각 전체, 저화질 720×480(3:2)은 위아래 1/18씩 잘림([0, 0.0556, 1, 0.8889]), 고화질 16:9는 위아래 1/8씩 잘림([0, 0.125, 1, 0.75]). 좌우는 셋 다 같다
  - 추정이 틀릴 수 있는 경우: 기기가 손떨림 보정(영상)을 켜면 스트림마다 더 잘라 낼 수 있다(호흡 측정을 켜면 끈다). 제조사 처리로 스트림마다 화각이 다르면 어긋난다
- `lens_missing`: 설정한 `lens_id`를 쓸 수 없어 기본 렌즈로 찍고 있으면 true. 목록에서 사라졌거나, 이번 실행에서 그 렌즈로 카메라가 계속 실패한 경우
- 렌즈·줌·`lens_missing`이 바뀌면 SSE `status`를 바로 보낸다
- 값이 없으면 null

### IFC-06 영상통화 허용: `GET`/`PUT /call-enable`
- 본문 `{"enabled": true}`, 응답 `{"enabled": true}`(공기계에 반영된 값)
- 기준값은 RPi에 있다(REL-03). 공기계는 앱 시작 때 false다.
- RPi는 SSE 연결 직후와 값이 바뀔 때마다 보낸다.
- 꺼지면 새 통화만 막는다. 진행 중인 통화는 끊지 않는다(IFV-04, 사용자 결정).
- SmartThings 스위치를 켜면 1분 동안만 새 통화를 받는다. 시간은 RPi가 재고, 끝나면 RPi가 `{"enabled": false}`를 보낸다. 공기계는 받은 값만 따른다.

### IFC-07 설정: `GET`/`PUT /config`
- 설정은 공기계가 저장한다(TBD-09). RPi는 웹 화면에서 읽고 쓰는 중계만 한다.
- `PUT`은 바꿀 필드만 보내도 된다. 응답은 반영된 전체 설정이다.
- `version`: 바뀔 때마다 1씩 오른다. `PUT`에 `version`을 넣으면 지금 값과 다를 때 409다. 넣지 않으면 검사하지 않는다.
- 모르는 필드나 범위 밖 값은 400이고, 아무것도 바꾸지 않는다.
- 공기계가 저장해 둔 설정 파일에 지금은 없는 필드가 있으면, 읽을 때 그 필드만 버린다.

| 필드 | 기본 | 범위 | 뜻 |
|---|---|---|---|
| `hq_width`, `hq_height` | 1920, 1080 | 320~3840, 240~2160 | 고화질 해상도(지원하지 않으면 1080p, 720p 순) |
| `hq_bitrate` | 4000000 | 0.2M~20M | 고화질 비트레이트 |
| `lq_width`, `lq_height` | 720, 480 | 320~1920, 240~1080 | 저화질 해상도. 이미 저장된 다른 값(예: 예전 기본 848×480)은 그대로 두고, 지원하지 않으면 공기계가 바꿔 쓴다 |
| `lq_bitrate` | 500000 | 0.1M~4M | 저화질 비트레이트 |
| `fps` | 30 | 10~30 | 두 화질 공통 |
| `lq_segment_s` | 60 | 10~600 | 저화질 파일 길이 |
| `pre_buffer_s` | 5 | 0~15 | 사전 버퍼(REC-04, TBD-11) |
| `post_roll_s` | 10 | 2~120 | 마지막 감지 뒤 더 녹화 |
| `max_event_s` | 600 | 30~3600 | 고화질 파일 최대 길이 |
| `total_quota_gb` | 64 | 1~1000 | 전체 녹화 용량(REC-08) |
| `lq_quota_gb` | 38 | 0.5~ (전체보다 작게) | 저화질 용량. 고화질은 나머지 |
| `lq_retention_days` | 7 | 1~365 | 저화질 보관 일수 |
| `min_free_gb` | 2 | 0.5~100 | 기기 최소 여유 공간 |
| `motion_enabled` | true | — | 움직임 감지 |
| `motion_sensitivity` | 50 | 0~100 | 움직임 민감도(CAP-05) |
| `motion_zones` | `"1"` × 48 | 48글자 `0`/`1` | 감지 영역. 8x6 격자, 왼쪽 위부터 행 순서 |
| `sound_enabled` | true | — | 소리 감지 |
| `sound_threshold_dbfs` | -35 | -90~0 | 소리 문턱(TBD-14) |
| `sound_min_ms` | 500 | 100~10000 | 문턱을 넘어야 하는 시간 |
| `record_audio` | true | — | 녹음. false면 녹화(저화질·고화질)와 실시간 스트림의 소리를 무음으로 바꾼다. 소리 감지(`sound_enabled`)와 영상통화는 계속 마이크를 쓴다 |
| `call_accept` | true | — | 영상통화 받기(카메라별, 사용자 결정). false면 RPi가 허용(`call_enabled`)해도 `POST /call/offer`를 403 `call_not_enabled`로 거절한다 |
| `thermal_guard` | true | — | 과열 시 고화질 인코더 끄기(HW-01) |
| `lens_id` | `""` | `GET /lenses`의 `id`, 또는 `""` | 렌즈(CAM-11). `""`는 기본 렌즈 |
| `zoom` | 1.0 | 고른 렌즈의 `zoom_min`~`zoom_max` | 줌 배율 |
| `focus_mode` | `"auto"` | `auto`, `point`, `far` 중 지금 렌즈의 `focus_modes`에 있는 것 | 초점 방식(CAM-12) |
| `focus_x`, `focus_y` | 0.5 | 0~1 | 지점 초점 위치. 저화질 실시간 프레임(회전 적용 전) 기준, 왼쪽 위가 (0, 0) |
| `focus_af` | `"once"` | `once`, `video`, `picture` | 지점 초점의 AF 방식. 웹에는 보이지 않아도 된다(실기 비교·진단용) |
| `night_mode` | `"off"` | `off`, `on`, `auto` | 야간 모드(CAM-15, 사용자 결정 2026-12-29). `auto`는 `night_source`로 고른 밝기(IFC-05 `night_lux`)로 켜고 끔 |
| `night_on_lux` | 5 | 0~1000 | 밝기(고른 소스)가 이 값 이하로 `night_hold_s` 이어지면 켬 |
| `night_off_lux` | 15 | 0~2000, `night_on_lux`보다 큼 | 밝기(고른 소스)가 이 값 이상으로 `night_hold_s` 이어지면 끔 |
| `night_hold_s` | 30 | 5~600(정수) | 조건이 이만큼 이어져야 바꿈 |
| `night_source` | `"camera"` | `camera`, `sensor` | 야간 모드 밝기 소스(사용자 요청 2026-12-29). `camera`는 카메라 추정, `sensor`는 조도 센서. 켜고 끄는 기준(`night_on_lux`·`night_off_lux`)은 같은 값을 쓴다 |
| `noise_mode` | `"auto"` | `auto`, `off`, `high` | 노이즈 제거(CAM-14, 사용자 결정 2026-12-29). `auto`는 카메라 기본값(TEMPLATE_RECORD, 지금까지와 같음), `off`는 끔, `high`는 HIGH_QUALITY |
| `breath_enabled` | false | — | 호흡수 추정(시험판, 참고용·의료기기 아님). 켜면 IFC-02 `breath`를 보낸다 |
| `breath_roi` | null | null 또는 [x, y, w, h](0~1, 너비·높이 0.05 이상, 화면 안) | 호흡을 찾을 범위. 분석 영상(회전 전) 기준. null이면 화면 전체. 영역 안의 점만 숨 후보·화면 표시에 쓰고, 영역 둘레(사방으로 영역 크기만큼)의 점은 흔들림의 기준으로만 쓴다. 그래서 가슴에 꼭 맞게 그려도 잰다. 영역은 침대 안에 그린다(침대 밖의 방이 많이 걸치면 방이 흔들릴 때 잴 수 없다). 거치대를 침대에 붙였으면 영역을 그리는 것이 좋다 |

- 크기는 `GET /lenses`의 `hq_sizes`·`lq_sizes`에서 고르는 것을 권한다. 목록 밖 크기도 받지만, 지원하지 않으면 공기계가 고화질 1920×1080·1280×720, 저화질 720×480·848×480·854×480·640×360·640×480 순으로 되는 것을 쓴다. 실제 값은 IFC-05에 나온다.
- 화질 항목(`hq_*`, `lq_*`, `fps`), `lens_id`, `thermal_guard`를 바꾸면 촬영 파이프라인을 다시 시작한다. 이때 녹화 파일이 하나 끊기고 실시간 연결이 끊긴다.
- `zoom`만 바꾸면 다시 시작하지 않는다. 녹화와 실시간이 끊기지 않는다. 초점 항목(`focus_*`)과 `noise_mode`도 같다.
- `noise_mode`
  - 지금 렌즈가 지원하지 않는 값도 받아 저장한다. 그때는 `auto`로 동작하고 IFC-05 `noise_mode`가 `auto`가 된다. 지원하는 렌즈로 바꾸면 저장한 값을 쓴다
  - 예전 설정 파일(값 없음)은 `auto`로 읽는다. 이 키를 모르는 옛 앱에 보내면 400 `unknown_field:noise_mode`
  - 잘못된 값: 400 `bad_noise_mode`, 문자열이 아니면 400 `not_string:noise_mode`
  - `high`는 처리량이 많아 fps가 떨어질 수 있다. IFC-05 `lq_fps`·`hq_fps`로 확인한다
- 야간 모드(CAM-15, `night_*`)
  - 바꿔도 촬영을 다시 시작하지 않는다. 녹화와 실시간이 끊기지 않는다. `off`·`on`은 바로, `auto`는 유지 시간을 지켜 바뀐다
  - 야간에 하는 일
    - AE 범위를 [fps, fps]에서 [아래, fps]로 넓힌다. 아래는 렌즈가 지원하는 범위(CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES) 중 위쪽이 fps이고 아래쪽이 10 이상인 것 가운데 가장 낮은 값. 맞는 범위가 없으면 [fps, fps] 그대로
    - `noise_mode`가 `auto`면 야간에만 `high`(렌즈가 지원할 때). `off`·`high`를 골랐으면 그 값
  - `auto` 판단
    - 판단값은 `night_source`로 고른다. 두 소스는 숫자가 달라 기준을 소스에 맞춰 정해야 한다
    - `night_source`를 바꾸면 유지 시간(`night_hold_s`)을 처음부터 다시 센다. 바꾸자마자 켜지거나 꺼지지 않는다
    - `sensor`: 조도 센서(TYPE_LIGHT)
      - 화면이 꺼져도 알려 주는 wake-up 조도 센서가 있으면 그것을, 없으면 기본 조도 센서를 쓴다
      - 값이 바뀔 때만 이벤트가 오므로, 화면이 켜진 동안 오래 바뀌지 않은 값도 유효로 본다
      - 화면이 꺼지거나 켜지면 이전 값을 지우고 센서를 다시 등록한다
      - 멈춘 값 거르기
        - 화면이 바뀐 시각보다 먼저 잰 이벤트(SensorEvent.timestamp 기준)는 버린다. on-change 센서는 등록할 때 첫 이벤트를 주는데(Android 센서 HAL 규칙), 센서가 이미 돌고 있으면 SensorService가 저장해 둔 마지막 이벤트를 새 연결에 주므로 화면이 꺼지기 전 값일 수 있다
        - 화면이 꺼져 있을 때: 꺼진 뒤 잰 이벤트가 두 번 이상 오고 값이 서로 달라야 센서가 살아 있다고 보고 쓴다. 그전에는 null. 꺼진 직후 진짜 값 하나가 오고 멈추는 기종도 그 값 하나로 켜고 끄지 않는다
        - 화면이 켜져 있을 때: 새 이벤트 하나면 쓴다. 화면을 켠 뒤 예전 값만 오고 10초 동안 새 이벤트가 없으면, 그동안 값이 바뀌지 않은 것으로 보고 그 예전 값을 쓴다
        - timestamp가 지금보다 1초 넘게 미래면 받은 시각으로 바꾼다. 화면이 바뀐 뒤 "예전"으로 보이는 이벤트가 서로 다른 값으로 두 번 오면 그 기종은 timestamp 시계가 다르다고 보고, 그 뒤로는 받은 시각을 쓴다(저장 이벤트를 다시 주는 것은 한 값뿐)
      - 유효한 값이 없으면 null이고 지금 야간 상태를 유지한다(멈춘 값으로 켜고 끄지 않음). S21U는 화면이 꺼지면 값이 멈춘다는 관찰이 있다
      - 조도 센서가 없는 기종이면 켜지 않는다(IFC-05 `night_reason` `no_sensor`)
    - `camera`: 촬영 중인 카메라로 추정한 장면 밝기. 추정식(분석 영상 한 장마다, 초당 10장)
      - EV100 = log2(N² / t) − log2(S / 100). N: 조리개(LENS_APERTURE, 없으면 렌즈 정보, 그것도 없으면 1.8), t: 노출 시간(초), S: ISO × POST_RAW_SENSITIVITY_BOOST / 100
      - 추정값 = 2.5 × 2^EV100 × (Y선형 / 0.18). Y선형: 분석 영상 휘도 평균을 sRGB 감마를 풀어 0~1로 바꾼 값. 0.18은 AE가 맞추는 18% 회색
      - 화소의 선형 밝기는 장면 밝기 × t × S / N²에 비례하므로, 이 값은 노출이 바뀌어도 거의 그대로다. AE가 한계(최대 노출·ISO)에 닿아 화면이 어두우면 그만큼 낮게 나온다
      - 야간 모드로 노출이 길어져도 같은 장면이면 추정값이 거의 같아 켜짐·꺼짐을 되풀이하지 않는다
    - AE가 찾는 중인 프레임은 빼고, 최근 3초 표본(5개 이상)의 중앙값을 1초마다 판단에 쓴다. 야간 전환 직후 3초는 재지 않는다
    - `night_on_lux`와 `night_off_lux` 사이 값에서는 지금 상태를 유지한다. 불빛이 스치거나 사람이 카메라 앞을 가리는 것은 중앙값과 `night_hold_s`로 거른다
    - `camera`에서 카메라가 추정에 필요한 값(노출 시간·ISO)을 주지 않는 기종이면 켜지 않는다(IFC-05 `night_reason` `no_sensor`). 카메라가 꺼져 있거나 아직 값이 없으면 지금 상태 그대로
    - 녹화·감지에는 손대지 않는다. 촬영 결과와 이미 받는 분석 영상을 읽기만 한다
    - `on`에서 `auto`로 바꾸면 켠 상태에서 판단을 시작한다
  - 전환 직후 3초 동안 움직임 감지를 쉬고 배경을 다시 잡는다(노출이 몇 프레임에 걸쳐 바뀌어 움직임으로 잡히지 않게)
  - 오류: 잘못된 방식 400 `bad_night_mode`, 잘못된 소스 400 `bad_night_source`, 범위 밖 400 `out_of_range:night_*`, `night_off_lux`가 `night_on_lux`보다 크지 않으면 400 `night_lux_order`(한 요청에 둘 다 오면 합친 결과로 판단)
  - 예전 설정 파일(값 없음)은 기본값으로 읽는다. 이 키를 모르는 옛 앱에 보내면 400 `unknown_field:night_mode`
  - fps가 내려가도 키프레임 간격은 약 1초로 둔다(1초가 지나도 키프레임이 아니면 공기계가 다음 프레임을 키프레임으로 요청). IFC-05 `enc_diag`로 확인한다
- 호흡수 추정(`breath_*`, 시험판)
  - 바꿔도 촬영을 다시 시작하지 않는다. 녹화와 실시간이 끊기지 않는다
  - 꺼져 있으면 지금까지와 똑같이 동작한다. 분석하지 않고 손떨림 보정 설정도 건드리지 않는다
  - 켜면
    - 분석 영상의 모든 프레임을 0.1초씩 평균 내 분석한다(움직임 감지처럼 솎아내지 않음. 빠른 진동이 호흡처럼 보이는 것을 막음). 움직임 감지(`motion_enabled`)와 관계없다
    - 손떨림 보정(CONTROL_VIDEO_STABILIZATION_MODE, LENS_OPTICAL_STABILIZATION_MODE)을 지원하는 렌즈에서 끈다. 보정이 화면을 움직이면 호흡과 섞이기 때문이다. 끄면 템플릿 기본값으로 돌린다. 실제로 끈 것은 IFC-05 `breath_stabilization_off`
    - 노출은 고정하지 않는다(야간 모드와 충돌하지 않게)
  - 줌, 렌즈, 초점, 회전, 야간 전환, 손떨림 보정 변경, 촬영 다시 시작 때 처음부터 다시 잰다(최소 15초 `WARMUP`)
  - 기존 움직임 감지와 함께 쓰기(사용자 요청)
    - 공기계의 움직임 감지가 그때그때 움직임이라고 보는 동안(약 0.1초마다 판정) 호흡 측정도 `MOVING`으로 멈춘다. RPi의 30초 유지와는 관계없다
    - 끝나면 추정기의 원래 규칙대로 2초 조용한 뒤 처음부터 다시 잰다
    - 측정 영역이 없으면 감지 구역(`motion_zones`)과 민감도(`motion_sensitivity`)가 그대로 적용된다. 구역 밖의 움직임으로는 멈추지 않는다
    - 측정 영역(`breath_roi`)이 있으면 기존 감지의 판정 대신 같은 판정을 호흡용으로만 따로 돌린다. 영역에 조금이라도 겹치는 칸(8x6 격자)만 본다. 영역 밖의 움직임으로는 측정을 멈추지 않는다. 영역을 바꾸면 배경을 버린다
    - 움직임 감지가 꺼져 있으면(`motion_enabled` false) 같은 판정을 호흡용으로만 따로 돌린다. 구역은 측정 영역에 겹치는 칸, 영역이 없으면 화면 전체
    - 호흡용 판정은 감지 이벤트, 녹화, 알림을 만들지 않는다. 민감도는 설정값. 감지 이벤트에 쓰는 기존 감지기의 구역과 동작은 그대로다
    - 야간 전환 뒤 3초 동안은 감지를 쉬므로 이 연결도 쉰다. 그때는 야간 전환 때문에 어차피 처음부터 다시 잰다
    - 조명이 바뀌어 화면 대부분이 바뀌면 기존 감지는 움직임으로 보지 않는다(배경만 다시 잡음)
    - 추정기 자체 판정은 그대로 둔다. 기존 감지는 작은 몸 움직임을 놓칠 수 있어서다
    - 기존 감지의 판정이 흔들림으로 설명되면 멈추지 않는다: 흔들림의 기준을 믿을 수 있고, 최근 1초에 흔들림(0.1초에 공통 이동 0.2px 이상, 또는 기준과 맞지 않는 점이 25% 넘음)이 있었고, 흔들림을 뺀 뒤 움직인 점이 문턱 아래일 때. 뒤척임처럼 뺀 뒤에도 움직인 점이 남으면 그대로 멈춘다
  - 거치대를 침대에 붙였을 때(카메라와 침대가 함께 움직여 화면에서는 방만 움직임)
    - 숨 후보는 사방이 정지한 점에 둘러싸인 국소적인 움직임이어야 한다(침대 안의 가슴·배). 방은 화면 끝까지 이어져 둘러싸이지 않는다
      - 숨 후보 무리에서 시작해, 같은 주기로 가슴의 절반 넘게 움직이는 이웃 점(측정 점과 영역 둘레의 기준 점)을 이어 덩어리를 만든다
      - 덩어리가 화면 가장자리에 닿거나, 상하좌우 바깥 띠 중 하나라도 정지한 점이 2개 미만이면(화면 끝, 영역 둘레 너머처럼 볼 점이 없는 곳 포함) 둘러싸이지 않은 것이다
      - 둘러싸이지 않은 덩어리는 통째로 빼고 숨 후보를 다시 고른다. 네 번 넘게 빼야 하면 `no_reference`
      - 그래서 영역이 화면 끝에 닿아도, 영역 안에 방이 들어와도 방의 움직임으로는 숫자를 내지 않는다
      - 한계: 침대 안쪽에 갇혀 보이는 방(아기 침대 난간 사이로 보이는 방, 거울, 창)은 둘러싸여 보여 가리지 못한다. 그런 곳은 영역 밖에 두어야 한다
      - 한계: 가슴·배가 화면 가장자리까지 차거나 영역 둘레 너머까지 이어지면 재지 않는다
      - 한계: 이불이 가슴·배의 70%쯤을 덮으면 숨이 이어져도 측정 불가(`NO_SIGNAL`)가 될 수 있다. 덮인 곳의 점을 놓쳐 드러난 곳을 둘러싼 정지한 점이 모자라서다. 측정 불가로 두기로 했다(사용자 결정, 2026-12-30)
    - 숨 후보 밖을 보는 점(영역 둘레의 기준 점, 뺀 면의 점, 영역이 없으면 화면 가장자리 15% 띠의 점)의 15% 넘게 숨 주기로 가슴의 절반 넘게 움직이면 숫자를 내지 않는다(`background_same_rhythm`). 방이 숨과 같은 주기로 흔들려도 숫자를 내지 않는다
    - 흔들림의 기준이 된 점 대부분(50% 넘게)이 공통 흔들림과 맞지 않는 때가 측정 구간의 20% 넘으면 `no_reference`
    - 기준 영상 다시 잡기(`bad_reference`): 움직임(`MOVING`) 없이 기준과 맞는 점이 절반 미만인 표본이 이어지면 기준 영상을 다시 잡고 처음부터 모은다
      - 조건: 최근 5초 표본의 80% 넘게 그렇거나, 측정 구간이 찼고 구간 표본의 20% 넘게 그럼(판정의 `no_reference` 조건과 같음)
      - 거치대가 부딪힌 뒤 천천히 기울어 자리 잡는 것처럼, 기준 영상을 잡은 뒤 점마다 기준과의 차이가 굳어 `no_reference`가 풀리지 않던 때를 푼다
      - 다시 잡는 간격은 30초 이상이다. 다시 잡은 뒤에도 구간 표본의 20% 넘게 그러면(방과 침대가 정말 따로 움직임) 모으는 중이 아니라 `no_reference`로 알린다. 이어서 두 번 넘게 다시 잡은 뒤에는 처음 5초도 `no_reference`다
      - 판정 문턱은 그대로다
    - 영역이 없으면 방의 점도 측정 점이라, 방이 0.1초에 1.5px 넘게 움직이면(예: 1Hz 3px) 움직인 점으로 `MOVING`이 된다. 숫자는 내지 않는다
    - 움직인 점은 이웃에 함께 움직인 점이 둘 이상 있거나, 앞 0.1초에 이어 계속 움직인(두 단계 앞 자리에서도 1.5px 넘게 벗어난) 것만 센다. 줌하면 잡음 덩어리가 커져 가만히 있어도 따로 튀는 점이 생기는데, 이것으로 `MOVING`과 15초 다시 모으기를 되풀이하지 않게 한다. 뒤척임·토닥임은 이웃한 점이 함께 움직여 그대로 멈춘다
      - 한계(전과 같음): 침대 전체를 흔들면 공통 흔들림으로 빠져 재기를 이어 간다. 손바닥 절반 크기의 토닥임은 30fps에서 잡지 못할 수 있다
      - 천천히 시작하는 움직임은 처음 1.5px를 넘은 점이 흩어져 있으면 한 단계(0.1초) 늦게 `MOVING`이 될 수 있다. `MOVING`이 되면 표본을 버리고 15초를 새로 모으는 것은 같다
  - `breath_roi`를 바꾸면 처음부터 다시 잰다
- `breath_tune`: 호흡 측정 시험 값(관리자). 실기에서 설치하지 않고 값을 바꿔 견주려고 둔다. 기본 null
  - null 또는 객체. 바꾼 키만 담고, 없는 키는 기본값. `PUT`은 객체 전체를 바꾼다(키별로 합치지 않음). `{}`는 null로 저장하고 `GET`도 null
  - 바꾸면 처음부터 다시 잰다(옛 숫자를 남기지 않음, IFC-05 `restart_by` `tune`)
  - 기본값이 아닌 조합은 안전 시험(빈 침대·흔들림·잡음만에서 숫자 0)을 통과했다고 볼 수 없다. 화면에 시험 중임을 보인다(SSE `tuned`)
  - "주변도 같은 박자"(`background_same_rhythm`) 검사, 공통 흔들림 검사(0.1초에 공통 이동 4.5px 초과면 `MOVING`. `move_px`와 따로), 숨 후보 밖 비교(`outside_share`)는 바꿀 수 없다

  | 키 | 기본 | 범위 | 뜻 |
  |---|---|---|---|
  | `points` | 300 | 100~600(정수) | 측정 영역에서 고르는 점 수. 300보다 많을 때 처리가 0.1초 묶음을 따라가지 못하면(10초 창의 평균 처리 60ms 초과, 또는 밀려 건너뛴 프레임 5% 이상이 세 창 이어짐) 150개씩 300까지 줄인다(IFC-05 `breath_diag.points_cut`) |
  | `move_px` | 1.5 | 1.0~4.0 | 0.1초에 이보다 많이 움직인 점을 움직인 점으로 본다(분석 영상 px) |
  | `move_share` | 0.03 | 0.01~0.15 | 움직인 점이 측정 점의 이 비율 이상(최소 3개)이면 `MOVING` |
  | `window_min_s` | 15 | 10~20 | 이만큼 모이면 판정한다(초). 준비 시간 |
  | `window_max_s` | 20 | 12~40 | 판정에 쓰는 구간 길이(초). 이보다 오래된 표본은 버린다 |
  | `min_amp_px` | 0.03 | 0.01~0.10 | 점의 숨 주기 진폭이 이보다 작으면 숨 후보로 보지 않는다(px) |
  | `min_ratio` | 0.6 | 0.4~0.8 | 숨 주기의 뚜렷함이 이보다 작으면 `irregular` |
  | `min_autocorr` | 0.5 | 0.3~0.7 | 자기상관이 이보다 작으면 `irregular` |
  | `ref_min_share` | 0.5 | 0.3~0.7 | 공통 흔들림과 맞는 점이 이 비율 미만인 시각을 기준이 어긋난 때로 본다(`no_reference`, `bad_reference`) |
  | `calm_s` | 2 | 0.5~5 | 움직임이 그친 뒤 이만큼 잠잠해야 다시 모은다(초) |
  | `confirm` | 3 | 1~5(정수) | 판정이 이만큼 이어져야 숫자를 낸다 |
  | `bpm_min` | 12 | 10~30 | 찾는 호흡수 하한(분당). 12 미만이면 느린 흔들림(0.15~0.2Hz)이 찾는 범위에 들어온다 |
  | `bpm_max` | 90 | 40~150 | 찾는 호흡수 상한(분당) |
  | `settle` | false | 참·거짓 | 참이면 자리 잡힘 보기. 움직인 뒤 이불이 천천히 자리 잡는 것을 표본에 섞지 않는다(아래). 바로 멎으면 지금과 같은 때에 끝난다 |
  | `join` | false | 참·거짓 | 참이면 이어 재기. 모으는 중이든 숫자를 내는 중이든 짧게 움직였다가 제자리로 돌아오면 앞 표본을 버리지 않고 잇는다(아래) |

  - 이어 재기(`join` 참)
    - 잇는 때: 움직이기 전 모은 실제 표본이 5초 이상, 측정 구간에 이은 빈 구간이 아직 없음, 움직임의 까닭이 `moved`·`detector`, 처음 움직인 때부터 3초 안에 그친 움직임
    - 움직인 동안은 `MOVING`이고 점을 다시 고르지 않는다(같은 기준 영상, 같은 점). 그친 뒤 `calm_s`를 기다리는 것은 같다
    - 그친 뒤 잇는 조건: 움직이기 전 따라가던 측정 점의 80% 넘게 다시 찾음, 그친 뒤 0.5초부터의 표본에서 공통 흔들림과 맞는 점이 모자란 때가 20% 이하, 움직이기 전과 뒤의 점 자리 차이 가운데값 0.6px 이하이고 1.5px 넘는 점이 20% 이하
    - 이으면 점마다 자리 차이를 빼서 앞 표본과 맞춘다. 숨은 그 사이에도 이어지므로 시각은 그대로 두고, 움직인 동안(최대 약 3.5초)은 빈 구간이다. 빈 구간은 측정 구간에 하나만 둔다
    - 구간이 찼는지(`window_min_s`)와 구간 길이(`window_max_s`)는 빈 구간을 뺀 실제 표본 길이로 센다. `WARMUP`의 남은 초도 같다
    - 판정에서 빈 구간은 그 점의 평균으로 채운다(직선으로 잇지 않음. 가짜 느린 물결을 만들지 않게). 추세도 빈 구간을 빼고 구한다
    - 이은 뒤 4초(판정의 최근 구간)를 모을 때까지 `WARMUP`(`collecting`, 남은 초)이고, 숫자는 확인(`confirm`)을 처음부터 다시 거쳐 낸다. 그때 자리 차이를 다시 맞춘다
    - 이은 구간도 판정의 다른 검사를 모두 그대로 거친다
  - 자리 잡힘 보기(`settle` 참)
    - 이어 재기 중: `calm_s`에 제자리가 아니어도 움직인 점의 어긋남이 줄어들고 있으면 0.5초마다 다시 본다(그 사이 `MOVING` `settling`). 늦게 볼 때는 최근 1초 표본으로 자리를 잰다. `calm_s` 뒤 3초 안에 제자리가 되면 잇고(빈 구간 최대 약 6.5초), 아니면 새로 모은다
    - 새로 모을 때: 기다리지 않고 지금처럼 모은다. 1초마다 점의 이동 평균 자리(가장 느린 숨 한 번 길이, 기본 5초. 숨이 거의 지워짐)를 최근 같은 길이의 평균 자리와 견준다. 차이의 가운데값이 문턱(0.2px와 숨 진폭 추정의 0.7배 가운데 큰 것)을 넘는 가장 늦은 때까지 앞부분을 버린다. 움직임으로 새로 모으기 시작한 뒤 10초 안의 표본만 버린다. 버리면 `WARMUP` 남은 초가 다시 는다
    - 10초가 지나면 버리지 않는다(느린 흔들림이 이어지는 장면에서 계속 버리지 않게)
    - 최대 기다림(3초)·살피는 길이(10초)는 바꿀 수 없다
    - 잇지 않으면 전처럼 점을 다시 고르고 15초를 새로 모은다. 까닭은 IFC-05 `breath_diag.join_by`
    - 다시 숫자가 나오기까지(움직임이 그친 뒤, 기본값)
      - 잇지 않으면 약 19초: 잠잠 `calm_s` 2 + 모으기 `window_min_s` 15 + 확인(`confirm` 3번, 1초마다) 2
      - 이으면 약 6.5초: 움직인 뒤 표본은 그친 뒤 0.5초부터 모으고, 그 4초(판정의 최근 구간)가 차면 판정 + 확인 2. 움직이기 전 표본과 합쳐 `window_min_s`가 안 되면 그만큼 늦다
      - 자리 잡힘 보기(`settle` 참)로 늦게 이으면 최대 약 7초

  - 규칙
    - `window_min_s` ≤ `window_max_s`(아니면 `tune_order:window`)
    - `bpm_min` < `bpm_max`(아니면 `tune_order:bpm`. 지금 범위로는 일어나지 않지만 범위를 바꿀 때를 위해 둔다)
    - `window_min_s` × `bpm_min` / 60 ≥ 2: 가장 느린 숨이 구간에 두 번은 들어와야 한다(아니면 `tune_order:cycles`)
  - 오류(400, 아무것도 바꾸지 않음): 모르는 키·숫자가 아님·범위 밖·정수가 아님 `bad_tune:<키>`, 객체가 아님 `bad_tune:breath_tune`, 규칙 `tune_order:window`·`tune_order:bpm`·`tune_order:cycles`
  - 저장해 둔 값이 앱을 바꾼 뒤 범위를 벗어나면 읽을 때 `breath_tune`만 버린다
- `breath_tune_spec`: 읽기 전용(응답에만 있고 저장하지 않는다). `PUT`에 넣으면 400 `bad_tune:breath_tune_spec`. 웹은 기본값·범위를 따로 들고 있지 않고 이것을 쓴다
  ```json
  {"version": 3,
   "keys": {"points": {"type": "int", "default": 300, "min": 100, "max": 600}, "move_px": {"type": "float", "default": 1.5, "min": 1.0, "max": 4.0}},
   "rules": ["window_min_s<=window_max_s", "bpm_min<bpm_max", "window_min_s*bpm_min/60>=2"],
   "presets": {"big_breath": {"move_px": 3.0}, "small_breath": {}}}
  ```
  - `version`: 키·범위·기본값을 바꾸면 오른다
  - `keys`: 위 표의 키 모두. `type`은 `int`·`float`·`bool`. `bool`은 `default`만 있고 `min`·`max`가 없다
  - `rules`: 위 규칙(설명용 문자열)
  - `presets`: 빠른 선택(바꾸는 키만)
    - `big_breath`: `{"move_px": 3.0}`. 숨이 커서 움직임으로 잘못 보이는 장면(합성 장면에서 고름)
    - `small_breath`: 실기에서 견줘 정할 때까지 빈 객체
  - 오류: `breath_enabled`가 참·거짓이 아니면 400 `not_boolean:breath_enabled`, 범위가 잘못되면 400 `bad_roi:breath_roi`
  - 이 키를 모르는 옛 앱에 보내면 400 `unknown_field:breath_enabled`
- `record_audio`
  - 바꿔도 다시 시작하지 않는다. 다음 음성 프레임(약 21ms)부터 적용된다
  - 끄면 오디오 트랙을 빼지 않고 무음을 넣는다. init 세그먼트, `X-Codecs`(avc1 + mp4a), 녹화 파일 구조가 그대로라 RPi 중계와 웹 재생(MSE)은 바꿀 것이 없다
  - 녹화 도중에 바꾸면 한 파일 안에 소리 구간과 무음 구간이 이어진다
  - 마이크는 계속 열려 있다(소리 감지·영상통화). Android의 마이크 사용 표시도 그대로 켜져 있다
- `call_accept`
  - 바꿔도 다시 시작하지 않는다. 바꾸면 SSE `status`를 바로 보낸다
  - 끄면 다음 offer부터 거절한다. 진행 중인 통화는 끊지 않는다
  - RPi도 끈 공기계에 `call_enabled=false`를 보내고 웹의 통화 요청을 거절한다. 공기계 거절은 이중 확인이다
  - 이 키를 모르는 옛 앱은 RPi가 켬으로 본다
- 초점(CAM-12)
  - `auto`: 카메라 기본 연속 AF(지금까지와 같음)
  - `point`: 지점을 가운데로 화각의 10%×10% 영역에 초점을 맞춘다. 방식은 `focus_af`
    - `once`(기본): 그 영역으로 렌즈를 한 번 끝까지 훑어 맞춘 뒤 그 거리에 고정한다. 지점·방식·줌을 바꿀 때, 카메라를 다시 열 때, 30분마다 다시 훑는다. 훑는 동안(1초 안팎) 영상 초점이 흔들린다
    - `video`: 연속 AF(동영상용). 조금씩 부드럽게 움직여, 실기에서 지점을 바꿔도 거의 움직이지 않는 것처럼 보였다
    - `picture`: 연속 AF(사진용). 더 빨리 크게 움직이지만 영상에서 초점이 자주 흔들릴 수 있다
  - `far`: AF를 끄고 초점 거리를 무한대(0 디옵터)에 고정
  - 좌표는 프레임 기준으로 저장한다. 그래서 웹의 회전(자동·수동)이 바뀌어도 같은 대상을 가리킨다. 공기계 자체를 돌리면 장면이 바뀌므로 다시 골라야 한다
  - 웹 화면(시계 방향으로 r° 돌려 보임)에서 누른 점 (u, v) → 보낼 값 (x, y)
    - r = 0: (u, v) / r = 90: (v, 1 − u) / r = 180: (1 − u, 1 − v) / r = 270: (1 − v, u)
    - 화면에 표시할 때는 거꾸로: r = 90: (1 − y, x) / r = 270: (y, 1 − x)
  - 고화질 영상 위에서 고를 때: 고화질(16:9)과 저화질(3:2)은 같은 화각(센서 4:3)에서 각자 가운데를 잘라 내므로 위아래 범위가 다르다. 회전을 되돌린 고화질 좌표 (x, y)를 저화질 좌표로 바꿔 보낸다
    - x는 그대로, y_lq = 0.5 + (y_hq − 0.5) × (lq_width / lq_height) / (hq_width / hq_height). 크기는 IFC-05의 실제 값을 쓴다
    - 두 크기가 모두 센서보다 가로로 넓을 때(지금 쓰는 크기는 모두 해당)의 식이다. 결과가 0~1 밖이면 0~1로 자른다
  - 지금 렌즈가 지원하지 않는 방식: 400 `focus_unsupported`. 렌즈만 바꿔서 새 렌즈가 지원하지 않게 되면 `focus_mode`는 `auto`로 바뀐다(`focus_x`·`focus_y`는 그대로)
  - 렌즈 시험 중에 `auto`가 아닌 방식을 보내면 503 `lenses_not_ready`
  - 잘못된 방식 이름: 400 `bad_focus_mode`, 잘못된 AF 방식: 400 `bad_focus_af`, 범위 밖 좌표: 400 `out_of_range:focus_x`
- 렌즈 필드 검사
  - 목록에 없는 `lens_id`: 400 `lens_unknown`
  - 고른 렌즈 범위 밖 `zoom`: 400 `out_of_range:zoom`
  - `lens_id`만 바꾸고 `zoom`을 보내지 않으면 `zoom`은 1.0을 새 렌즈 범위에 맞춘 값이 된다
  - 렌즈 시험 중에 `lens_id`나 `zoom`을 보내면 503 `lenses_not_ready`. 다른 필드는 그대로 받는다

#### `GET /lenses`
- 이 공기계에서 실제로 쓸 수 있는 렌즈만 돌려준다. 순서는 후면, 전면, 그 밖. 같은 방향 안에서는 화각이 넓은 것부터. 웹은 이 순서로 보여 준다.
```json
{"lenses": [
 {"id": "cam-2", "facing": "back", "kind": "ultrawide", "zoom_min": 1.0, "zoom_max": 4.0, "focal_mm": 2.2, "equiv_mm": 13.0, "optical_x": 0.5, "default": false},
 {"id": "cam-0", "facing": "back", "kind": "wide", "zoom_min": 1.0, "zoom_max": 8.0, "focal_mm": 6.7, "equiv_mm": 24.2, "optical_x": 1.0, "default": true,
  "hq_sizes": [{"w": 3840, "h": 2160, "fps": [30]}, {"w": 1920, "h": 1080, "fps": [15, 24, 30]}],
  "lq_sizes": [{"w": 720, "h": 480, "fps": [15, 24, 30]}, {"w": 640, "h": 480, "fps": [15, 24, 30]}]},
 {"id": "cam-1", "facing": "front", "kind": "wide", "zoom_min": 1.0, "zoom_max": 4.0, "focal_mm": 3.2, "equiv_mm": 17.3, "optical_x": 1.0, "default": false}]}
```
| 필드 | 뜻 |
|---|---|
| `id` | `cam-<카메라 ID>`. `[a-z0-9._-]` 64자 이하. 같은 기기면 앱을 다시 켜도 같다 |
| `facing` | `back`, `front`, `external` |
| `kind` | `ultrawide`(`optical_x` 0.8 미만), `wide`, `tele`(1.5 넘음), `other`(배율을 모름) |
| `zoom_min`, `zoom_max` | 그 렌즈의 줌 배율 범위. 1보다 작을 수 있다(논리 카메라가 줌으로 초광각으로 바꾸는 기종) |
| `focal_mm`, `equiv_mm` | 초점거리, 35mm 환산 초점거리. 모르면 생략 |
| `optical_x` | 같은 방향 기본 렌즈 대비 광학 배율(35mm 환산 초점거리 비). 웹에 "망원 10배"처럼 보일 때 쓴다. 모르면 생략 |
| `default` | `lens_id` `""`일 때 쓰는 렌즈. 하나만 true. 공개 후면 카메라 중 첫 번째 |
| `hq_sizes` | 그 렌즈에서 저화질과 함께 실제로 열어 영상이 나온 고화질 크기. 큰 것부터. 후보: 3840×2160, 2560×1440, 1920×1080, 1280×720 |
| `lq_sizes` | 카메라와 인코더가 지원한다고 알리는 저화질 크기. 큰 것부터. 실제로는 하나(렌즈 시험 때 쓴 것)만 시험한다. 후보: 1280×720, 960×540, 854×480, 848×480, 720×480, 640×480, 640×360, 320×240 |
| `focus_modes` | 그 렌즈에서 고를 수 있는 초점 방식. `auto`는 늘 있음. `point`는 AF 영역(`af_regions` 1 이상)과 동영상용 연속 AF가 있을 때, `far`는 수동 초점 거리를 정할 수 있을 때(`manual_focus`) |
| `af_regions` | 동시에 지정할 수 있는 AF 영역 수(CONTROL_MAX_REGIONS_AF) |
| `manual_focus` | 초점 거리를 직접 정할 수 있는지 |
| `w`, `h`, `fps` | 크기와 그 크기에서 되는 fps(10, 15, 20, 24, 25, 30 중). 카메라 고정 fps 범위, 출력 최소 프레임 간격, 인코더 능력으로 거른 값. 실제 시험은 지금 설정 fps로만 한다 |

- 웹은 `hq_width`·`hq_height`를 `hq_sizes`에서, `lq_width`·`lq_height`를 `lq_sizes`에서 고르고, `fps`는 고른 두 크기의 fps 교집합에서 고른다

- 렌즈 찾기
  - 후보: 공개 카메라, 논리 카메라에 속한 물리 카메라, 공개 목록에 없는 카메라 ID(숨겨진 렌즈) 중 특성을 읽을 수 있는 것. 특성이 같은 후보는 하나만 남긴다(공개 카메라 우선)
  - 후보마다 카메라를 실제로 열어 저화질·고화질 인코더 둘 다 4초 안에 영상이 나오는지 시험한다. 통과한 것만 넣는다
  - 통과한 렌즈는 `hq_sizes` 후보마다 한 번씩 더 열어 본다
  - 시험은 기기 빌드나 시험 방식이 바뀔 때만 다시 하고(앱 업데이트만으로는 다시 하지 않음) 결과를 공기계에 저장한다. 그동안(첫 시작 때 몇 초에서 수십 초) 카메라 시작이 늦고, `GET /lenses`는 503 `lenses_not_ready`
- 보관 항목을 바꾸면 바로 정리한다.

### IFV-01 영상통화 시그널링: `POST /call/offer`, `POST /call/hangup`
- RPi는 스마트폰의 요청을 로그인과 허용 상태를 확인한 뒤 그대로 전달한다(TBD-05).
- `POST /call/offer` 본문 `{"sdp": "<offer>"}`, 응답 `{"sdp": "<answer>"}`
  - ICE 후보는 모두 모아 SDP 하나에 넣는다(trickle 없음). STUN/TURN 없이 집 안 host 후보만 쓴다.
  - 공기계 응답
    - 400: sdp가 비어 있음(`sdp_required`), 본문이 JSON이 아님(`bad_json`), SDP를 읽지 못함(`bad_sdp`)
    - 403: 허용 꺼짐 또는 통화 받기 꺼짐(IFC-07 `call_accept`)(`call_not_enabled`)
    - 409: 이미 통화 중(`call_busy`)
    - 500: 연결 준비 실패(`call_setup_failed`)
- `POST /call/hangup`: 본문은 `{}`(공기계는 읽지 않음), 응답 `{"ok": true}`
- RPi 쪽 확인 순서(스마트폰 → RPi `POST /api/call/offer`)

| 단계 | RPi 확인 | 결과 |
|---|---|---|
| 로그인 | 세션 쿠키 | 없으면 401 |
| 다른 출처 요청 | `Origin`이 RPi 주소와 같은지 | 다르면 403 |
| 허용 상태 | RPi의 `call_enabled`(기준값, REL-03) | 꺼져 있으면 403. 공기계로 보내지 않는다 |
| 형식 | `sdp`가 문자열, 60KB 이하 | 아니면 400 |
| 공기계 응답 | 그대로 전달 | 200·4xx는 같은 상태 코드로 넘기고, 공기계 오류 코드는 `code` 필드로 넘긴다(형식 `[a-z_:]`, 64글자 이하일 때만). 공기계 5xx와 연결 실패는 502 |

- 제약: 브라우저는 HTTPS(또는 `localhost`)에서만 마이크·카메라를 쓰게 한다. 그래서 RPi 웹 화면은 HTTPS(자체 CA)로 연다(PRT-11). 이 인터페이스(공기계 ↔ RPi)는 HTTP를 유지한다(`X-Cam-Token`과 IP 제한, TBD-06 PM 확정). 집 밖 접속을 검토할 때 다시 본다.
- 허용이 꺼져도 진행 중 통화는 유지한다. 1분 허용 시간은 RPi가 관리한다(IFC-06, IFV-04).
- 미디어(영상, Opus 음성)는 스마트폰과 공기계가 직접 주고받는다. 통화 중에도 녹화와 감지는 계속된다(VIEW-08).

### IFC-12 앱 업데이트: `PUT /update/offer`, `PUT /update/apk`
- 목적: RPi에 올린 새 앱을 공기계에 설치한다(CAM-10, SRV-10). 사람이 공기계 화면에서 승인해야만 설치한다. 자동 설치는 없다.
- 방향: 다른 IFC처럼 RPi가 공기계에 요청한다. 공기계는 RPi 주소를 몰라도 된다.
  - 설계의 "공기계가 켜질 때와 주기적으로 새 버전 확인"은 RPi가 이벤트 스트림 연결 때(공기계 앱이 켜질 때)와 새 APK가 올라올 때 제안을 보내는 것으로 한다.
- 흐름

```mermaid
sequenceDiagram
  participant R as RPi 서버
  participant C as 공기계 앱
  participant P as 사람(공기계 화면)
  R->>C: GET /events/stream
  C-->>R: status (app_version)
  Note over R: 올린 APK가 더 새 버전이면
  R->>C: PUT /update/offer
  C-->>R: {"state": "offered"}
  C->>P: 알림과 "업데이트할까요?" 확인 창
  P->>C: 업데이트
  C-->>R: SSE update_request, status (update_state "requested")
  R->>C: PUT /update/apk (Content-Length, X-Update-Sha256)
  Note over C: 크기·SHA-256 확인, 패키지 이름·버전·서명 확인
  C-->>R: {"state": "installing"}
  C->>P: Android 설치 확인 창
  P->>C: 설치
  Note over C: 앱이 바뀌면 시스템이 앱을 다시 띄우고 서비스가 다시 시작
  R->>C: GET /events/stream (다시 연결)
  C-->>R: status (새 app_version, update_state "none")
```

- `PUT /update/offer`
  - 본문: `{"version": "0.4.0", "version_code": 400, "build_date": "2026-12-05", "size": 14940266, "sha256": "<소문자 16진 64글자>"}`
  - `version_code`는 `version`에서 계산한 값과 같아야 한다(주×10000 + 부×100 + 수).
  - 응답 200 `{"state": "offered"}`(지금보다 새 버전) 또는 `{"state": "up_to_date"}`(같거나 낮은 버전, 상태 안 바뀜)
  - 400: `update_bad_version`, `update_bad_version_code`, `update_bad_build_date`, `update_bad_size`, `update_too_large`(100MB 넘음), `update_bad_sha256`
  - 같은 제안을 다시 보내도 진행 중인 상태(요청·받는 중·설치 중)는 그대로다. 다른 버전을 보내면 새 제안으로 바뀌고 사람이 다시 승인해야 한다.
  - 사람이 **나중에**를 누르거나 창·알림을 닫으면 상태는 `offered`로 남고, 공기계가 6시간마다 다시 묻는다(화면이 켜져 있으면 확인 창, 아니면 알림).
- `PUT /update/apk`
  - 헤더: `Content-Length`(필수), `X-Update-Sha256`(제안의 sha256), 본문은 APK 그대로
  - `update_state`가 "requested"일 때만 받는다. 아니면 409 `update_not_requested`
  - 길이나 헤더 해시가 제안과 다르면 400 `update_mismatch`(본문을 받기 전에 거절)
  - 받은 내용의 SHA-256이 다르거나 중간에 끊기면 400 `update_mismatch` 또는 `update_incomplete`, 파일은 지운다.
  - 성공하면 200 `{"state": "installing"}`을 보낸 뒤 설치를 시작한다.
  - 거절할 때도 공기계는 남은 본문을 읽어 버린 뒤 연결을 닫는다(RPi가 응답을 읽을 수 있게).
- 상태(IFC-05의 `update_state`)

| 값 | 뜻 |
|---|---|
| `none` | 제안 없음 또는 최신 |
| `offered` | 새 버전 제안을 받음. 사람의 승인을 기다림 |
| `requested` | 사람이 승인함. RPi가 APK를 보낼 차례 |
| `downloading` | APK를 받는 중 |
| `installing` | 받은 APK를 확인했고 Android 설치 확인 창을 띄움 |
| `failed` | 실패. `update_error`에 코드. 사람이 다시 승인하면 `requested` |

- `update_error` 코드
  - `update_mismatch`, `update_incomplete`: 받은 파일이 제안과 다름, 중간에 끊김
  - `update_bad_apk`: 패키지 이름이나 버전이 제안과 다름
  - `update_bad_signature`: 서명 키가 지금 앱과 다름(설치하면 앱을 지워야 하므로 거절)
  - `update_cancelled`: 사람이 Android 설치 확인 창에서 취소
  - `update_confirm_blocked`: 설치 확인 창을 띄우지 못함
  - `update_install_failed`: 그 밖의 설치 실패
- 권한: 공기계에서 이 앱의 "출처를 알 수 없는 앱 설치"를 한 번 허용해야 한다. 허용 전이면 앱이 확인 창에서 안내하고 설정 화면을 연다.
- 서명 키는 바꾸지 않는다(OPS-09). APK와 버전 정보 JSON은 `gradlew :app:otaPackage`로 만든다(`app/build/ota/homecam-<버전>.apk`, `.json`). JSON 내용이 `/update/offer` 본문과 같다.

### IFC-13 점 움직임 기록: `/breath/rec*`

- 호흡 측정 설정을 PC에서 견주려고 점 움직임을 숫자로 한 번(최대 10분) 기록한다. 참고용 시험 도구이며 의료기기가 아니다
- 지키는 것
  - 영상·사진·소리·화면 조각·밝기 무늬는 넣지 않는다. 호흡수·신뢰도·파형도 넣지 않는다
  - 공기계 메모리에만 둔다. 파일·로그·SSE·`/status`에 내용을 두지 않는다
  - 기본은 꺼짐. RPi는 관리자 요청만 중계하고, 디스크에 쓰지 않고 흘려보낸다
- 인증: 다른 요청과 같은 `X-Cam-Token`

| 요청 | 본문 | 응답 |
|---|---|---|
| `POST /breath/rec/start` | `{"max_s": 60~600}`(없으면 600) | 200 `{"id","max_s"}` / 400 `bad_max_s` / 409 `busy`(기록 중)·`breath_off`(호흡 분석 꺼짐) |
| `POST /breath/rec/stop` | 없음 | 200 상태(아래) |
| `POST /breath/rec/mark` | `{"kind":"count_start"}`, `{"kind":"count_end"}`, `{"kind":"count","n":0~300}`, `{"kind":"count_cancel"}` | 200 `{"t_ns"}` / 400 `bad_mark` / 409 `not_recording`·`no_count` |
| `GET /breath/rec/status` | 없음 | 200 상태 |
| `GET /breath/rec/file` | 없음 | 200 `application/octet-stream`, `Content-Length`, `X-Rec-Id`, `Cache-Control: no-store` / 404 `none` / 409 `recording` |
| `DELETE /breath/rec?id=<id>` | 없음(`id` 선택) | 200 / 404 `none` / 409 `other_id` |

- 상태: `{"state":"idle|recording|ready","id","elapsed_s","max_s","steps","bytes","stop_reason","expires_in_s","config_changed","grid_steps","grid_skipped","grid_lags","marks":[{"kind","t_ns"}]}`
  - `stop_reason`: `stop`(멈춤 요청), `max`(최대 시간), `full`(크기 상한 40MB), `error`(기록 쪽 오류. 측정은 이어 감. 메모리가 모자랐으면 기록을 버려 `state`가 `idle`)
  - `marks`에는 센 횟수(`n`)를 넣지 않는다
  - `config_changed`: 기록 중에 호흡 설정이 바뀜(설정별 견주기가 흐려짐)
  - `grid_steps`·`grid_skipped`: 면 평균 움직임을 적은 묶음 수, 분석이 밀려 건너뛴 묶음 수
  - `grid_lags`: 적는 비교 간격(묶음 수, 묶음 하나 0.1초). `[1,2]`, 상한을 넘을 것 같으면 `[2]`
- 시작하면 지금 측정을 처음부터 다시 잰다(기록이 깨끗한 상태에서 시작하게)
- 지우는 때
  - 내려받아도 저절로 지우지 않는다. 사용자가 PC에 저장됐는지 확인한 뒤 RPi 화면에서 누르면 RPi가 `DELETE /breath/rec?id=<id>`를 보낸다. `id`가 지금 기록과 다르면 409로 지우지 않는다
  - 멈춘 뒤 30분. 내려받는 도중에 만료되면 보내던 것은 끝까지 보낸다
  - `id` 없는 DELETE, 새 기록 시작, 앱 다시 시작
- 세기 표시 규칙(`mark`)
  - `count_start`: 기록 중에만. 열린 세기가 있으면 그 구간을 취소로 닫고 새로 연다
  - `count_end`·`count_cancel`: 열린 세기가 있을 때만. 멈춘 뒤(멈춤 요청·최대 시간·상한·오류)에도 받는다. 멈춘 뒤 끝낸 구간은 기록 범위를 벗어나므로 PC 재생 표에서 쓰지 않는다
  - `count`: `count_end`로 닫혀 아직 횟수가 없는 마지막 구간에 붙는다. 멈춘 뒤에도 받는다
  - 시각 `t_ns`는 공기계가 받은 때를 카메라 시각으로 옮긴 값이다
- 파일(`.hcbr`, 형식 버전 1): little-endian. 머리 `HCBR`, 버전 u16, 길이 붙은 JSON(`format`, `v`, `app_version`, `version_code`, `calc_spec`, `timebase`). 그 뒤 레코드(종류 u8, 길이 u32, 내용)
  - 1 설정(JSON: `tune`, `roi`, `points_cap`, `config`, `zoom`, `lens_id`), 2 점 고르기(점 위치, 측정 점 수. 앞쪽이 측정 점, 나머지가 둘레 점), 3 0.1초 묶음(점별 이동·ok, 평균 밝기, 기기 상태·까닭 코드), 4 다시 잼, 5 세기 표시, 6 끝(결과 전체의 SHA-256 하나), 7 까닭 코드표, 8 면 평균 움직임
  - 점별 이동은 공통 흔들림을 빼기 전, 점을 고른 때부터의 누적 이동이다
  - 면 평균 움직임: 화면 전체를 16×12칸으로 나눠 칸마다 0.1초·0.2초 간격의 이동(dx, dy)만 적는다. 기울기가 너무 약해 풀 수 없는 칸은 표시값으로 둔다. 영상·밝기 무늬·기울기 세기는 적지 않는다(세기만으로도 옷과 침구의 무늬 차이로 몸의 윤곽이 보여서). 판정에는 쓰지 않고 PC 견주기에만 쓴다
  - 면 평균 움직임은 기록 중에만 계산한다. 프레임이 두 장 넘게 밀리면 그 묶음은 건너뛰고(점 쪽은 그대로) 건너뛴 표시만 적는다
  - 내용의 자세한 배치는 `core/BreathRecord.kt`의 `BreathRecFormat`에 적는다
- 크기(10분): 점 약 15MB(영역 없음)~22MB(영역 있음, 기본 점 450개), 면 평균 약 9MB(두 간격). 점을 늘려 40MB를 넘을 것 같으면 0.2초 간격만 남긴다(약 5MB). 상한 40MB

## 4. 연결이 끊기고 다시 붙는 흐름

```mermaid
sequenceDiagram
  participant R as RPi 서버
  participant C as 공기계 앱
  R->>C: GET /events/stream
  C-->>R: status, 이후 detect·status·heartbeat
  R->>C: PUT /call-enable (현재 기준값)
  R->>C: GET /live?q=lq (시청자가 있을 때)
  Note over C,R: 공기계 재부팅·Wi-Fi 끊김
  Note over R: 15초 무소식 → camera_ok=false
  loop 다시 연결될 때까지
    R->>C: GET /events/stream
  end
  C-->>R: status → camera_ok=true
  R->>C: PUT /call-enable (다시 맞춤)
```

- 공기계 앱이 다시 시작하면 `seq`와 `call_enabled`(false)가 처음 값으로 돌아간다. RPi가 연결 직후 `call_enabled`를 다시 보낸다.
- 공기계가 꺼져 있는 동안 녹화 목록·재생 요청은 RPi가 502로 답하고 웹 화면이 안내한다(RPi 쪽 동작).

## 5. 변경 이력
| 날짜 | 내용 |
|---|---|
| 2027-01-01 | IFC-13 점 움직임 기록 추가(PM 확정, RPi 담당과 맞춤): `/breath/rec/start`·`stop`·`mark`·`status`·`file`, `DELETE /breath/rec?id=`. 면 평균 움직임(레코드 8, 상태 `grid_*`) 포함(사용자 동의, PM 전달) |
| 2026-12-04 | 공기계 제안안에 RPi 요청 반영(감지 `event_id`, 실시간 조각 0.5초 이하, 설정 `version`). 두 담당 합의. RPi 첫 초안(`rpi-server/IFC-draft.md`)을 이 파일로 대체 |
| 2026-12-04 | PM 결정 반영: 실시간 fMP4 + MSE 확정, 통화 시그널링 RPi 전달·미디어 직접 연결 |
| 2026-12-04 | 통화 허용 정리: 진행 중 통화는 항상 유지, 1분 허용은 RPi가 관리 |
| 2026-12-04 | IFV-01: SDP 형식 오류를 400 `bad_sdp`로 정함. RPi 쪽 확인 순서와 HTTPS 제약을 옮겨 옴 |
| 2026-12-04 | PM 확정(TBD-02). 이 파일을 유일한 기준으로 정함 |
| 2026-12-04 | TBD-06 확정(공기계 ↔ RPi HTTP 유지). RPi 판에서 오류 코드 `code` 전달 규칙과 요구사항 대응표를 옮겨 옴 |
| 2026-12-04 | IFC-05에 `app_version`, `build_date` 추가(PM 요청) |
| 2026-12-04 | SSE `status`를 영상통화 시작·끝에도 바로 보냄(에뮬레이터 종단 시험에서 RPi 상태가 최대 10초 늦던 것) |
| 2026-12-05 | IFC-01 실시간 조각을 0.1초 이하로 줄임(실제 공기계에서 지연·끊김 개선). 합의 상한 0.5초는 그대로 |
| 2026-12-05 | IFC-01 새 연결이 붙으면 키프레임을 바로 요청(첫 화면 지연 개선) |
| 2026-12-05 | IFC-01 영상·음성 시각 기준을 맞춤(공기계가 잠든 시간만큼 음성이 앞서던 문제). 새 연결 첫 조각의 음성 시작을 키프레임에 맞춤 |
| 2026-12-05 | IFC-12 앱 업데이트 추가: `PUT /update/offer`, `PUT /update/apk`, IFC-05 `update_*` 필드, SSE `update_request`. RPi 담당과 합의(PM 요청, CFG-06) |
| 2026-12-05 | IFC-07 `focus_af`(지점 초점 AF 방식, 기본 once = 한 번 훑어 맞춘 뒤 고정), IFC-05 `focus_af`·`focus_diag` 추가(실기에서 지점 초점이 움직이지 않는 것처럼 보인 문제, PM 요청) |
| 2026-12-05 | IFC-05 `device_orientation`: 자세 확정을 센서 시각으로 세고, 센서 묶음을 0.5초로, 유지 판정을 2초에서 1초로 줄여 회전 반응을 약 4.6초에서 약 1.8초로 당김(필드 형식 변화 없음, 사용자 결정) |
| 2026-12-06 | IFC-05 `start_reason` `restart`의 뜻 넓힘(앱 감시 알람 포함), `last_crash` 뒤 자동 복구 설명. 필드 형식 변화 없음(PM 요청: 0.3.7 비정상 종료 뒤 11시간 멈춤) |
| 2026-12-06 | IFC-07 `record_audio`(녹음 켜기/끄기, 기본 켬), IFC-05 `record_audio` 추가. 끄면 트랙은 두고 무음을 넣는다(사용자 결정, PM 요청) |
| 2026-12-06 | IFC-07 `call_accept`(통화 받기, 카메라별, 기본 켬), IFC-05 `call_accept` 추가. 끄면 offer를 403 `call_not_enabled`로 거절하고 진행 중 통화는 유지(사용자 결정, PM 승인, RPi 합의) |
| 2026-12-06 | IFC-05 `thermal_status`: Android 9(API 28) 공기계에서는 -1(모름). 그때 과열 판정은 `battery_temp_c` 기준(Note8 지원, PM 결정) |
| 2027-01-01 | IFC-07 `breath_tune.settle`(자리 잡힘 보기, 기본 거짓)·`breath_tune_spec` `version` 3, IFC-02 `reason` `settling`, IFC-05 `breath_diag.settle_by`·`trimmed_s_max` 추가(PM 확정). 앱의 `join_by` 목록을 이 문서에 맞춤(`short_pre`가 빠져 있었음), `presets.big_breath` 값 `{"move_px": 3.0}`(PM 확정), 다시 숫자가 나오기까지의 시간을 코드에 맞춤(잇지 않으면 약 19초, 이으면 약 6.5초) |
| 2027-01-01 | IFC-07 `breath_tune.join`(이어 재기, 참·거짓, 기본 거짓, 모으는 중에도 이음)·`breath_tune_spec` `version` 2, IFC-05 `breath_diag.join_by` 추가(사용자 요청, PM 요청) |
| 2027-01-01 | IFC-07 `breath_tune`(호흡 측정 시험 값, 관리자)·`breath_tune_spec`(기본값·범위·빠른 선택, 읽기 전용), SSE `breath`에 `tuned`·`move_cause`·`moved_ago_ms`, IFC-05 `breath_tuned`·`breath_diag.tune`·`points_used`·`points_cut`·`restart_by` `tune`·`too_slow` 추가(사용자 요청, PM 확정) |
| 2027-01-01 | 호흡: 움직인 점은 이웃에 함께 움직인 점이 둘 이상 있거나 이어서 움직인 것만 셈(줌에서 따로 튀는 점으로 MOVING이 되풀이되던 것, PM 요청). IFC-05 `breath_diag`에 `scattered_avg`·`scattered_max` 추가 |
| 2027-01-01 | 호흡: 움직임 없이 기준과 맞는 점이 모자란 때가 이어지면 기준 영상을 다시 잡음(`restart_by` `bad_reference`, 30초 간격). 판정 문턱은 그대로(실기에서 `no_reference`가 풀리지 않던 것, PM 요청) |
| 2026-12-31 | IFC-05 `camera_caps`(하드웨어 수준, 최대 처리 스트림 수, 4:3 YUV 크기와 30fps 여부, 큰 YUV를 더한 넷 구성 지원 여부) 추가. 읽기만 함(분석용 영상 확대 조사, PM 요청) |
| 2026-12-31 | 호흡: 재는 범위 아래 끝을 0.3Hz에서 0.2Hz(분당 12회)로 넓힘(사용자 요청, PM 결정). 범위 끝에 붙은 봉우리는 숫자를 내지 않음. IFC-05 `last_eval`에 `still_amp_px` 추가. 실기 잡음에서 0.5px 미만은 잴 수 없다는 한계를 적음 |
| 2026-12-31 | IFC-05 `breath_diag`에 판정 단계 진단 `step_by`·`evals`·`eval_by`·`restart_by`·`last_eval` 추가(실기에서 숫자가 나오지 않는 원인을 가리려고, PM 요청). 주파수는 넣지 않음 |
| 2026-12-30 | 호흡: 거치대를 침대에 붙였을 때 방의 흔들림을 숨으로 재지 않게 함(숨 후보가 정지한 점에 둘러싸여야 함, 숨 후보 밖의 같은 주기 검사, `no_reference`). 영역 둘레를 흔들림의 기준으로 씀. 흔들림으로 설명되는 기존 감지의 판정으로는 멈추지 않음. 유한하지 않은 값은 보내지 않음(`invalid_value`, BRS-05) |
| 2026-12-30 | 호흡 메시지에 `roi`·`watch`·`tracks`(측정 근거 표시) 추가. 측정 영역이 있으면 영역 밖의 움직임으로 측정을 멈추지 않음(사용자 결정) |
| 2026-12-30 | 호흡 메시지에 `warmup_left_s`(측정 구간이 찰 때까지 남은 초) 추가(사용자 요청) |
| 2026-12-30 | 호흡: 움직임 감지가 꺼져 있어도 호흡 측정이 켜져 있으면 기존 움직임 판정을 호흡용으로만 돌림(이벤트·녹화·알림 없음, 구역은 화면 전체) |
| 2026-12-30 | 호흡 움직임 판정: 놓친 점으로는 `MOVING`을 만들지 않고, 점을 다시 고른 직후 놓친 점은 뺌. 점을 믿고 따라갈 수 없으면 `NO_SIGNAL`(`unstable_features`, `too_dark`). IFC-05 `breath_diag`에 `fps`·`bucket_frames_avg`·`luma_avg`·`luma_min` 추가(S21U 어두운 방에서 MOVING이 끝나지 않음, 사용자 승인) |
| 2026-12-30 | 호흡: 기존 움직임 감지가 움직임으로 보는 동안 `MOVING`(사용자 요청), IFC-05 `breath_diag`(MOVING 까닭 진단, PM 요청) |
| 2026-12-30 | 호흡수 추정 시험판(PM 요청): IFC-07 `breath_enabled`(기본 끔)·`breath_roi`, SSE `breath`(호흡 메시지, RPi 담당과 공통 계약), IFC-05 `breath_*`·`breath_view`·`stream_fov` 추가. 호흡 `wave.end_media_us`(RPi 요청) |
| 2026-12-29 | IFC-07 `night_source`(야간 모드 밝기 소스 camera·sensor, 기본 camera, 사용자 요청) 추가. IFC-05 `night_source`는 고른 소스, `night_lux`는 고른 소스의 값으로 바꾸고 `night_camera_lux` 추가, `night_sensor_lux`는 화면이 꺼져도 새 이벤트면 냄. sensor는 wake-up 조도 센서 우선, 화면 꺼짐·켜짐에 값을 지우고 다시 등록. 화면이 바뀌기 전에 잰 이벤트는 버리고, 화면이 꺼진 동안은 서로 다른 값 두 개가 와야 유효(PM 검토) |
| 2026-12-29 | 야간 모드 판단을 조도 센서에서 카메라 추정 장면 밝기로 바꿈(S21U 실기에서 화면이 꺼지면 조도 값이 멈춤). IFC-05 `night_lux` 뜻 바꿈, `night_source`·`night_sensor_lux` 추가, `no_sensor` 뜻 바꿈, 밝기가 크게 바뀌면 상태를 바로 보냄(PM 요청) |
| 2026-12-29 | IFC-07 야간 모드 `night_mode`·`night_on_lux`·`night_off_lux`·`night_hold_s`(조도 센서, 촬영 다시 시작 없음), IFC-05 `night_active`·`night_lux`·`night_reason`·`night_fps_range`·`enc_diag` 추가(사용자 결정, PM 요청) |
| 2026-12-29 | IFC-07 `noise_mode`(노이즈 제거 auto·off·high, 기본 auto, 파이프라인 다시 시작 없음), IFC-05 `noise_modes`·`noise_mode`·`capture_diag`(실제 노이즈 제거·노출 시간·ISO) 추가(사용자 결정, PM 요청) |
| 2026-12-06 | IFC-05 `device_model`(공기계 모델 짧은 이름) 추가. 앱 화면 버전 줄에도 표시(사용자 요청) |
| 2026-12-05 | IFC-07 초점 지정 추가(CAM-12, PM 요청): 설정 `focus_mode`·`focus_x`·`focus_y`(프레임 좌표), `GET /lenses`의 `focus_modes`·`af_regions`·`manual_focus`, IFC-05 `focus_*`, 오류 `focus_unsupported`·`bad_focus_mode` |
| 2026-12-05 | IFC-05에 `last_auto_start`(자동 시작 단계 기록), `last_crash`(마지막 비정상 종료) 추가, 자동 시작 때 "눌러서 시작" 알림(PM 결정. 0.3.3 업데이트 뒤 자동 시작이 안 된 원인을 가리려고) |
| 2026-12-05 | IFC-05에 `start_reason` 추가(PM 결정. 0.3.3 업데이트 뒤 다시 붙기까지 2분 걸린 원인을 가리려고) |
| 2026-12-05 | 공통 규칙에 접근 제한 추가(SECR-02): Wi-Fi 주소·루프백에만 바인드, 허용 IP(403 `ip_not_allowed`), 토큰 실패 제한(429 `too_many_failures`), SSE `access` 접속 기록 |
| 2026-12-05 | IFC-05: 마지막 자세를 저장해 다시 시작·업데이트 뒤 누워 있어도 씀(사용자 결정), `orientation_source` 추가 |
| 2026-12-05 | IFC-05에 `orientation_state` 추가(자세 감지 진단, PM 결정. 실기에서 자세가 null일 때 adb 없이 원인을 가리려고) |
| 2026-12-05 | IFC-05에 `upright_rotation`, `device_orientation` 추가(PM 요청, 웹 화면 회전 "자동"). 녹화·실시간 파일에는 회전 정보를 넣지 않음 |
| 2026-12-05 | IFC-07 저화질 기본 크기를 848×480에서 720×480으로 바꿈(PM 결정. 실제 공기계가 848×480을 지원하지 않음). 저장된 값은 그대로 |
| 2026-12-05 | IFC-07 `GET /lenses`에 렌즈별 `hq_sizes`·`lq_sizes`(크기와 fps) 추가, IFC-05에 실제 `hq_width`·`hq_height`·`lq_width`·`lq_height`·`fps` 추가(PM 요청, 웹 설정 콤보박스). 렌즈 시험은 앱 업데이트마다 하지 않음 |
| 2026-12-05 | IFC-07 렌즈 선택 추가: `GET /lenses`, 설정 `lens_id`·`zoom`, IFC-05 `lens_id`·`zoom`·`lens_missing`. RPi 담당과 합의(PM 요청, CAM-11) |

## 6. 요구사항과 설계 대응
| 요구 | 설계 |
|---|---|
| VIEW-03(실시간 지연), VIEW-05(여러 명 시청) | IFC-01 |
| VIEW-04(타임라인과 꺾쇠, 고화질 재생) | IFC-03, IFC-04 |
| REC-07(RPi 저장 없음) | IFC-04 |
| REC-04(사전 버퍼), REC-08(녹화 용량) | IFC-07 |
| NOTI-02(감지 30초 유지, 반복 알림 방지) | IFC-02 |
| NOTI-03(공기계 연결 끊김) | IFC-08 |
| VIEW-08(영상통화 허용, 양방향 통화) | IFC-06, IFV-01 |
| REL-03(통화 허용 기준값은 RPi) | IFC-06 |
| STO-05(녹화 id) | IFC-03 |
| CAP-05(움직임 민감도), HW-01(과열) | IFC-07 |
| CAP-07(렌즈 선택) | IFC-07 `GET /lenses`·`lens_id`·`zoom`, IFC-05 `lens_*` |
| CAP-08(초점) | IFC-07 `focus_*`, `GET /lenses`의 `focus_modes`, IFC-05 `focus_*` |
| CAP-10(노이즈 제거) | IFC-07 `noise_mode`, IFC-05 `noise_modes`·`noise_mode` |
| CAP-11(야간 모드) | IFC-07 `night_*`, IFC-05 `night_*` |
| CFG-10(진단 표시) | IFC-05 `capture_diag`·`enc_diag` |
| 설정·상태 화면 | IFC-05, IFC-07 |
| 호흡수 추정(시험판, 요구사항 번호는 문서에서 정함) | IFC-07 `breath_*`, IFC-02 `breath`, IFC-05 `breath_*`·`stream_fov` |
| 보안(토큰, 공기계 주소, HTTPS) | IFC-09, IFC-10, IFV-01 제약 |
| CFG-06(앱 업데이트, 사람 승인) | IFC-12, IFC-05 `update_*` |
| 호흡 설정 견주기(점 움직임 기록, 요구사항 번호는 문서에서 정함) | IFC-13 |
