# 홈캠 Edge 드라이버

Aeotec SmartThings 허브 v3에 설치하는 LAN Edge 드라이버다. 허브가 집 안 RPi의 `/hub/` 경로를 직접 읽고 써서, 홈캠 상태를 SmartThings 기기 하나로 보여 준다. 영상은 공기계마다 카메라 기기를 하나씩 두어 SmartThings 앱 카메라 그룹으로 본다(ST-04).

- 운영 중에는 SmartThings CLI나 클라우드 토큰을 쓰지 않는다(ST-09). CLI는 설치할 때 PC에서만 쓴다.
- 수집기 드라이버와 따로 만들고, 같은 채널에 올린다(DRV-01, ST-07).
- 설계 근거: `docs/requirements.md` 3.5장·5장, `docs/design.md` DRV-01~09, IFH-01~03

## 앱에 보이는 항목 (DRV-03)

| 항목 | capability | 값 | 근거 |
|---|---|---|---|
| 움직임 | `motionSensor` | 감지됨(active) / 감지 안 됨(inactive) | ST-01, ST-10 |
| 소리 | `soundSensor` | 감지됨(detected) / 감지 안 됨(not detected) | ST-01, ST-10 |
| 영상통화 허용 | `switch` | 켜짐 = 새 통화 허용(켠 뒤 1분 동안), 꺼짐 = 차단 | ST-05, REL-03, REL-04 |
| 연결 이상 | `contactSensor` | 닫힘 = 정상, 열림 = 이상 | NOTI-03 |
| 새로고침 | `refresh` | 상세 화면을 아래로 당기면 바로 다시 읽음 | — |

- 모두 표준 capability라 `capabilities:create`, presentation, 번역 등록이 필요 없다.
- 기기 이름은 "홈캠" 하나다. 스위치 이름은 앱이 정한 "전원"처럼 보일 수 있다(미확인). 헷갈리면 루틴 이름으로 구분한다.

### 카메라 기기 (ST-04)

| 항목 | capability | 값 |
|---|---|---|
| 영상 | `videoStream` | 카메라 그룹이 보기 시작하면(startStream) RPi RTSP 주소를 `InHomeURL`로 낸다. 집 밖 주소(`OutHomeURL`)는 빈 값 |
| 배터리 | `battery` | 공기계 배터리 잔량 0~100%. RPi `rtsp.cams[].battery`가 바뀔 때만 낸다 |
| 연결 | `contactSensor` | 닫힘 = 공기계 연결됨, 열림 = 끊김. RPi `rtsp.cams[].online`. RPi를 읽지 못해도 열림 |
| 충전기 | `powerSource` | `mains` = 충전기 꽂힘, `battery` = 빠짐. RPi `rtsp.cams[].plugged` |

- 공기계마다 하나. 이름은 "홈캠 <공기계 이름>"(RPi `[[camera]] name`). 처음 만들 때만 정하고, 그 뒤에는 사용자가 바꾼다.
- 감지·소리·영상통화 허용은 카메라 기기에 없다. 모두 "홈캠" 기기 하나가 맡는다.
- 홈캠 기기의 연결 이상은 그대로 둔다(RPi 읽기 실패, 또는 공기계가 한 대라도 끊김). 공기계별 끊김은 카메라 기기의 연결로 본다.
- 배터리(`battery`)
  - RPi가 `rtsp.cams[].battery`(정수 0~100)를 주면 카메라 기기마다 낸다. RTSP가 꺼져 있어도 낸다
  - 값이 바뀔 때만 낸다. 보낸 값은 persist로 저장한다
  - null이거나 필드가 없으면(옛 RPi) 내지 않는다. 앱에는 마지막 값이 남는다
  - 정수 0~100이 아니면(실수, 문자열, 범위 밖) 그 값만 무시하고 카메라마다 경고를 한 번 남긴다. 응답의 다른 값은 그대로 반영한다
  - 프로필에 battery가 아직 없는 기기에는 내지 않고 경고를 한 번 남긴다
- 연결(`contactSensor`)과 충전기(`powerSource`)

  | RPi 값 | 카메라 기기 |
  |---|---|
  | `online` true / false | 연결 닫힘 / 열림 |
  | `online` null 또는 필드 없음(옛 RPi) | 내지 않음 |
  | RPi 읽기 실패(연속 3회, 홈캠 기기의 연결 이상과 같은 기준) 또는 RPi 주소 없음 | 모두 열림 |
  | `plugged` true / false | 충전기 `mains` / `battery` |
  | `plugged` null | 내지 않음 |

  - 값이 바뀔 때만 낸다. 보낸 값은 persist로 저장한다(battery와 같음)
  - true/false가 아니면 그 값만 무시하고 카메라마다 경고를 한 번 남긴다
  - RPi 읽기 실패로 여는 것은 닫힘을 낸 적이 있는 기기만이다. `online`을 보내지 않는 옛 RPi의 카메라 기기는 건드리지 않는다
  - 실패 횟수는 저장하지 않는다. 드라이버가 다시 시작한 직후에는 열지 않는다. 새로 만든 카메라 기기도 기본값을 내지 않는다
  - 새로고침의 실패는 세지 않는다(홈캠 기기와 같음)
  - 회복하면 RPi 값으로 다시 맞춘다. `online`이 아직 null이면(RPi가 막 켜짐) 열림을 그대로 둔다
  - `device:offline()`은 쓰지 않는다. 루틴 조건으로 쓸 수 없고, 앱이 offline 기기에 명령을 보내지 않는다는 보고가 있어 영상 재생이 막힐 수 있다
  - 공기계가 끊겨도 startStream은 주소를 낸다. 영상을 줄 수 있는지는 RPi가 판단한다
- 프로필에 capability가 없는 기기(프로필 갱신 전)
  - 그 capability만 내지 않고 capability마다 경고를 한 번 남긴다
  - 드라이버가 시작된 뒤 기기마다 한 번 `try_update_metadata({profile = "homecam-camera.v1"})`로 같은 프로필을 다시 붙여 본다. 기기는 지우거나 새로 만들지 않는다
- 1단계 시험(`prototypes/st-video-test`)에서 카메라 그룹 재생이 확인된 구성(LAN 기기, `videoStream`, 범주 Camera)을 따른다.

## 동작

```mermaid
sequenceDiagram
  participant S as SmartThings 앱
  participant H as 허브 드라이버
  participant R as RPi 서버
  loop 답을 받으면 바로 다시 (기다리는 조회)
    H->>R: GET /hub/status?wait=5&since=tag + X-Hub-Nonce + X-Hub-Sig(요청 서명)
    Note over R: 감지 상태가 바뀌면 바로, 아니면 wait초 뒤 답함
    R-->>H: 상태 JSON(tag, wait_s, RPi nonce 포함) + X-Hub-Sig
    H->>S: 바뀌었거나 seq가 올랐을 때만 이벤트
  end
  S->>H: 영상통화 허용 on/off
  H->>R: POST /hub/call-enable + X-Hub-Nonce(RPi nonce) + X-Hub-Sig
  R-->>H: {"enabled": true, "call_allow_remaining_s": 60} + X-Hub-Sig
  H->>S: 응답 값대로 스위치 상태
  Note over R: 60초 뒤 RPi가 스스로 끔
  H->>R: 만료 시각 + 1초에 GET /hub/status
  H->>S: 스위치 off
```

### 조회 (DRV-05, DRV-06, DRV-08)
- 기다리는 조회: RPi가 요청을 잡고 있다가 감지 상태가 바뀌면 바로 답한다. 허브에 포트를 열지 않는다.
  - 드라이버가 `wait`(기다릴 초)와 `since`(직전 응답의 `tag`)를 쿼리로 보낸다. `wait` = `pollSeconds`, 최대 25초
  - 기다리는 요청은 쿼리까지 넣어 서명한다(`X-Hub-Sig`, 아래 [서명](#서명)). 소켓 timeout은 `wait` + 5초
  - `tag`: RPi가 motion, motion_seq, sound, sound_seq, call_enabled, camera_ok로 만든 hex. `wait_s`: RPi가 실제로 적용한 기다림(0~25)
  - 답을 받으면 처리하고 바로 다시 건다. 요청 시작 간격은 1초 이상 둔다(바뀜 답이 연달아 바로 와도)
  - `wait`를 조회 주기와 같게 두는 까닭: RPi 전원이 꺼지면 잡힌 연결은 timeout까지 아무 신호가 없다. 이렇게 하면 연결 이상 판단 시간과 요청 수가 예전 주기 조회보다 늘지 않는다
- 조회 주기로 읽는 경우(요청 시작 간격 = `pollSeconds`, 이미 그만큼 걸렸으면 바로)
  - 실패한 뒤. 다음 요청은 기다리지 않는 조회(쿼리 없음, timeout 5초)
  - 응답에 `tag`·`wait_s`가 없음(기다리기를 모르는 옛 RPi)
  - RPi가 기다리기를 거절함(`wait_s: 0`. 까닭 `wait_result`는 바뀔 때만 logcat에 경고)
  - 바뀐 것 없이 기다릴 시간보다 1초 넘게 일찍 온 답
- 조회는 기기 스레드와 따로 도는 cosock 작업이 한다. 기다리는 동안에도 스위치 명령, 새로고침, startStream, 만료 조회는 바로 처리된다
- 함께 돈 조회의 순서 뒤바뀜(LPS-04): 요청이 도는 사이 다른 응답이 먼저 반영됐으면, 이 응답이 더 오래된 것으로 보일 때 버리고 바로 다시 읽는다
  - seq가 하나라도 줄었음 → 버림(RPi 재시작으로 보고 기준을 다시 잡으면 다음 응답에서 같은 감지 알림이 한 번 더 나가므로)
  - seq가 하나라도 올랐음 → 반영
  - seq는 같은데 `tag`가 다름(유지 시간 끝 등, 어느 쪽이 새것인지 모름) → 버림
  - 함께 돈 요청이 없을 때의 seq 감소는 예전처럼 RPi 재시작으로 본다
- 주소·토큰·주기 설정을 바꾸거나 기기를 지우면 옛 작업은 지금 요청이 끝나는 대로 멈추고, 그 응답은 반영하지 않는다. 새 작업은 바로 시작한다(RPi는 같은 허브 IP의 옛 기다림을 바로 돌려보냄)
- 실패로 세는 경우: 연결 실패·timeout, HTTP 200이 아님, 서명이 없거나 틀림, JSON이 아님, `ok`가 `true`가 아님, 응답이 16KB를 넘음, 필드 형식·범위가 틀림
- 허브 토큰이 비어 있으면 조회하지 않고 실패로 센다(서명을 확인할 수 없음)
- 응답 검사(SECR-08)
  - 응답 본문은 16KB(16384바이트)까지만 받는다. 넘으면 받기를 멈추고 응답을 버린다. 실제 응답은 200바이트 안팎이다
  - 필드 검사: `motion`은 active/inactive, `sound`는 detected/not detected, `*_seq`는 0 이상 정수, `call_enabled`·`camera_ok`는 true/false, `call_allow_remaining_s`는 0~86400 정수. null은 통과한다(값 없음)
  - 하나라도 틀리면 응답을 통째로 버리고 필드 이름만 로그에 남긴다(값은 남기지 않음). 모르는 필드는 무시한다
  - 스위치 POST 응답의 `call_allow_remaining_s`가 틀리면 그 값만 버리고 기본 60초로 만료 조회를 잡는다
  - `nonce`(RPi가 낸 1회용 값)는 16~64자 hex, `tag`는 소문자 hex 16자(RPi와 같은 규칙, LPS-05), `wait_s`는 0~25 정수
- 서명과 재전송 방지 (SECR-08, 아래 [서명](#서명))
- 움직임·소리
  - 값이 바뀌면 이벤트를 보낸다.
  - `*_seq`가 오르면 값이 그대로여도 감지 이벤트를 `state_change`로 한 번 더 보낸다. 루틴 알림이 다시 울린다(ST-10).
  - `*_seq`가 올랐는데 이미 inactive면(조회 주기가 RPi의 최소 유지 시간보다 긴 경우) active를 보낸 뒤 바로 inactive를 보낸다. 짧은 감지를 놓치지 않기 위함이다.
  - `*_seq`가 줄면 RPi가 다시 시작한 것으로 보고 기준만 새로 잡는다(이벤트 없음).
  - 값이 null이면 보내지 않는다.
- 영상통화 허용: 조회할 때마다 RPi의 `call_enabled`에 스위치를 맞춘다(REL-03). 스위치 명령을 처리하는 동안과, 조회 도중 명령이 끝난 경우에는 맞추지 않는다(명령 전 값으로 되돌리지 않게).
- 연결 이상
  - 3회 연속 조회 실패 → 열림(기본 주기로 약 15~20초. 기다리는 중에 RPi가 꺼지면 첫 실패가 timeout 10초 뒤에 나고, 그 뒤 두 번은 주기 조회)
  - RPi 주소가 비었거나 형식이 틀림 → 바로 열림(기기를 새로 만든 직후 포함)
  - 조회 성공 + `camera_ok: true` → 닫힘
  - 조회 성공 + `camera_ok: false`(공기계 소식 15초 넘게 없음) → 열림(TBD-10, PM 확정)
  - 조회 성공 + `camera_ok: null`(RPi가 켜진 직후 15초) → 그대로 둔다. RPi가 꺼졌다 켜진 경우 열림이 이어지다가 `camera_ok`가 true가 되면 닫힌다.
- RPi 재시작: seq는 0, `call_enabled`는 꺼짐으로 돌아온다. 드라이버는 seq 기준만 새로 잡고(감지 이벤트 없음), 스위치는 RPi 값(꺼짐)에 맞춘다.
- 마지막으로 보낸 값과 seq는 persist로 저장한다. 드라이버·허브가 다시 시작해도 같은 값을 다시 올리지 않는다.
- 새로고침
  - 모든 항목을 비교 없이 다시 보낸다. 3초 안에 다시 당기면 건너뛴다.
  - 새로고침의 실패는 연속 실패 횟수에 넣지 않는다.

### 스위치 명령 (DRV-07)
- on/off 명령이 오면 `POST /hub/call-enable`을 보낸다. timeout 5초.
  - 헤더: `X-Hub-Nonce`(RPi nonce), `X-Hub-Sig`, `Content-Type: application/json`, `Content-Length`
  - 본문: `{"enabled":true}` 또는 `{"enabled":false}`
  - 마지막 조회에서 받은 RPi nonce가 60초 안이고 아직 안 썼으면 그것을 쓴다. 없으면 먼저 조회해 새로 받는다
- 성공(HTTP 200 + 서명 맞음 + `enabled`가 boolean): 응답 값대로 스위치를 보낸다. 요청과 다르면 로그를 남긴다.
- 실패: 1초 뒤 1회 재시도한다. 그래도 실패하면 스위치를 이전 상태로 되돌린다(REL-04).
- 요청 없이 바로 되돌리는 경우: RPi 주소 없음, 허브 토큰 없음, 앞 명령 처리 중
- 토큰은 서명 키로만 쓰고 보내지 않는다. URL과 로그에도 넣지 않는다(SEC-05).

### 서명 (SECR-08)
- 키는 기기 설정의 허브 토큰(RPi `[hub] token`과 같은 값). 토큰 자체는 네트워크로 보내지 않는다.
- 서명 = HMAC-SHA256(토큰, 서명 문자열)의 소문자 hex. 헤더 `X-Hub-Sig`
- 서명 문자열: 다음 네 줄을 `
`으로 이음
  1. `homecam-hub-v1`(형식 버전)
  2. `GET /hub/status` 또는 `POST /hub/call-enable`. 기다리는 요청의 서명에서만 쿼리까지 넣는다(`GET /hub/status?wait=5&since=<tag>`)
  3. nonce
  4. 본문 바이트 그대로(조회 응답, 쓰기 요청, 쓰기 응답)
- 조회: 드라이버가 매번 새 nonce(32자 hex)를 `X-Hub-Nonce`로 보낸다. RPi는 그 nonce로 응답에 서명한다. 녹화한 옛 응답은 nonce가 달라 맞지 않는다.
- 기다리는 요청: 드라이버 nonce로 요청에도 서명한다(본문 없음). RPi는 서명이 맞는 요청만 잡고 있고, 같은 nonce를 다시 받으면 기다리지 않는다. 응답 서명은 쿼리 없이 `GET /hub/status`로 한다.
- 쓰기: 조회 응답의 `nonce`(RPi가 낸 1회용 값)로 요청에 서명한다. RPi는 쓴 nonce를 다시 받지 않는다(재전송 방지). 응답도 같은 nonce로 서명된다.
- 서명이 없거나 틀린 응답은 버리고 실패로 센다. 조회면 연속 3회에 연결 이상 열림, 쓰기면 재시도 뒤 되돌림
- SHA-256과 HMAC은 `src/hmac_sha256.lua`(순수 Lua 5.3)로 계산한다. 허브 Lua에는 해시 모듈이 없다(공식 Lua 레퍼런스 기준).
- 남은 위험: 본문은 암호화하지 않는다. 같은 LAN에서 감지 상태를 엿볼 수는 있다. 위조와 재전송은 막는다.

### 카메라 기기 만들기와 영상 주소 (ST-04)

```mermaid
sequenceDiagram
  participant H as 홈캠 기기(드라이버)
  participant R as RPi /hub/status
  participant C as 카메라 기기
  participant A as SmartThings 앱 카메라 그룹
  H->>R: 주기 조회(서명 확인)
  R-->>H: rtsp {enabled, port, cams[id, name, ok]}
  H->>C: 처음 보는 id면 카메라 기기 만들기(homecam-cam-<id>)
  A->>C: startStream
  C->>C: 계정·암호(홈캠 기기 설정) + RPi 호스트 + rtsp.port + /<id>
  C-->>A: stream.InHomeURL (기록에 안 보임)
  A->>R: RTSP DESCRIBE/PLAY (Digest)
```

- 짝짓기: 카메라 기기의 네트워크 id는 `homecam-cam-<id>`. `<id>`는 RPi 설정의 공기계 id(`rtsp.cams[].id`)다.
  - RPi에서 공기계 id를 바꾸면 SmartThings에서는 다른 카메라가 된다. 새 기기가 생기고 카메라 그룹을 다시 묶어야 한다.
- 만들기: 조회 응답이 `rtsp.enabled = true`이고 처음 보는 id가 있으면 자동으로 만든다. 주변 기기 검색은 필요 없다.
  - 만든 id와 이미 있는 기기의 id는 홈캠 기기에 기억해 둔다(persist).
  - 사용자가 지운 카메라 기기는 조회 때 다시 만들지 않는다. 홈캠 기기를 새로 고침하거나 주변 기기 검색을 하면 다시 만든다.
- 지우기: 드라이버가 자동으로 지우지 않는다(카메라 그룹이 깨지지 않게).
  - RPi 목록에서 빠지거나 RTSP가 꺼지면, 주소를 내고 있던 카메라 기기는 다음 조회 때 빈 값으로 지운다.
- 주소: `rtsp://<계정>:<암호>@<RPi 호스트>:<rtsp.port>/<id>`
  - RPi 호스트는 `rpiAddress`에서 포트를 뗀 값. 경로는 id로만 만든다.
  - 마지막 조회가 조회 주기 × 2보다 오래됐으면 먼저 한 번 읽는다. 읽지 못하면 빈 주소를 낸다.
  - 빈 주소를 내는 경우: RTSP 꺼짐, RPi 목록에 없는 카메라, 계정·암호 설정 없음이나 형식 오류, RPi 주소 없음, rtsp 값 오류, 홈캠 기기 없음.
  - 공기계가 끊겨 `ok = false`여도 주소는 낸다. 이때 막는 것은 RPi(503)다.
  - stopStream이면 빈 주소를 낸다.
- 암호 가림
  - 주소에는 RTSP 암호가 들어 있다. 이벤트는 `displayed = false`로 앱 기록에 보이지 않게 하고, 로그에는 `rtsp://***@<호스트>:<포트>/<id>`만 남긴다.
  - 주소 자체는 SmartThings 클라우드와 앱을 거친다(`videoStream`의 방식이라 바꿀 수 없음). 그래서 RTSP 암호는 웹·관리자 암호와 따로 둔다(RPi가 같은 값을 거절함).
  - `displayed = false`는 앱 기록에서만 숨긴다. 주소는 기기 상태로 클라우드에 남아, 같은 위치의 구성원, 기기 읽기 권한이 있는 SmartApp·연동 서비스, API 토큰으로 읽을 수 있다(RTS-09). 드라이버는 stopStream, RTSP 꺼짐, 목록에서 빠짐일 때 빈 값으로 지운다
  - `rtspPassword`(와 `hubToken`)의 `stringType: password`는 화면에서 가리기만 한다. 값은 기기 설정으로 클라우드에 저장된다(RTS-11)
  - 주소 이벤트를 내다 오류가 나면 오류 메시지에 주소가 섞일 수 있어, 로그에는 고정 문구만 남기고 빈 주소를 낸다(RTS-10)
- rtsp 값 검사(SECR-08). 틀리면 그 조회의 rtsp만 버리고(감지·스위치는 반영), 같은 오류는 한 번만 로그에 남긴다.
  - `enabled` bool, `port` 1~65535 정수(켜져 있을 때만 본다. 꺼져 있으면 RPi는 0을 보낸다)
  - `cams` 배열, 최대 8개. 원소마다 `id` `[a-z0-9_-]{1,16}`이고 겹치지 않음, `ok`는 없거나 bool. RPi는 `path`를 보내지 않는다(있으면 `"/" .. id`여야 함)
  - `name`은 기기 이름에만 쓴다. 문자열이 아니거나 비었거나 64바이트 초과, 제어 문자가 있으면 id로 이름을 짓는다(막지 않음)
  - `rtsp`가 없으면(RTSP 이전 RPi) 꺼짐으로 본다
- 서명이 틀린 응답은 지금처럼 통째로 버린다. 그래서 다른 기기가 RPi인 척 카메라 기기를 만들게 할 수 없다.

### 영상통화 허용 자동 꺼짐
- 스위치를 켜면 RPi가 정한 시간(`call.allow_s`, 기본 60초) 동안만 새 통화를 받는다. 진행 중인 통화는 스위치가 꺼져도 유지된다.
- 기준 시계는 RPi다. 시간이 지나면 RPi가 `call_enabled`를 false로 바꾸고, 드라이버는 조회 때 스위치를 맞춘다(REL-03).
- 만료 조회 타이머(표시용): 조회 주기가 길어도 꺼짐이 늦게 보이지 않도록, 남은 시간 + 1초 뒤에 한 번 더 조회한다.
  - 남은 시간은 POST 응답과 `/hub/status`의 `call_allow_remaining_s`에서 얻는다. 없으면 60초로 가정한다.
  - 조회한 남은 시간이 타이머 예정과 2초 넘게 다르면 다시 잡는다.
  - 켜진 상태에서 다시 켜면 그대로 POST한다. RPi가 시간을 새로 시작하고, 타이머도 새로 잡는다.
  - 끄기 명령, 조회에서 꺼짐 확인, 기기 삭제 때 타이머를 취소한다.
- 허브가 다시 시작하는 동안 만료되면, 첫 조회에서 RPi 값(꺼짐)에 맞춘다. 아직 허용 중이면 남은 시간으로 타이머를 다시 잡는다.

## 설정 (DRV-04)

기기 → 오른쪽 위 메뉴 → 설정

| 이름 | 설정 키 | 형식 | 기본 |
|---|---|---|---|
| RPi 주소 (IP:포트) | `rpiAddress` | 문자열. `http://`와 끝의 `/`는 붙여도 지운다 | 빈 값 |
| 조회 주기 (초) | `pollSeconds` | 정수 3~600 | 5 |
| 허브 토큰 | `hubToken` | 문자열(가려서 표시). RPi 설정과 같은 값 | 빈 값 |
| RTSP 계정 이름 | `rtspUser` | 영문·숫자·`._-` 1~32자. RPi `[rtsp] user`와 같은 값. 앞뒤 공백은 지움 | 비우면 `homecam` |
| RTSP 암호 | `rtspPassword` | 문자열(가려서 표시). RPi `set-rtsp-password`로 정한 값. 12~64자, 영문·숫자·`._~-` | 빈 값 |

- 주소가 비었거나 형식이 틀리면 조회하지 않고 연결 이상을 열림으로 보인다. logcat에 경고를 한 번 남긴다.
- 주소, 주기, 토큰을 바꾸면 바로 새로 읽기 시작한다.
- 조회 주기는 기다리는 조회의 최대 기다림(25초 넘으면 25초)이고, 기다리기가 안 될 때의 조회 간격이다.
- 허브 토큰은 조회 서명 확인에도 쓴다. 비어 있거나 RPi와 다르면 조회가 실패해 연결 이상이 열린다.
- RTSP 계정·암호는 카메라 기기가 startStream 때 읽는다. 카메라 기기에는 설정이 없다.

## 설치 절차 (사용자가 PC에서 직접)

### 사용자가 할 순서 (한눈에)
- 실행 시점은 PM이 사용자와 정한다. 아래 순서대로 하고, 막히면 그 단계에서 멈춘다.
1. **CLI 로그인**(RISK-02)
   - PowerShell에서 `smartthings edge:channels` 실행 → 브라우저 로그인 창에서 SmartThings 계정으로 로그인
   - 채널 목록이 나오면 성공. `redirect_uri` 오류나 401이 나오면 멈추고 PM에 알린다(수집기 세션과 함께 해결)
2. **채널 확인**
   - 목록에서 수집기 드라이버가 쓰는 채널 id를 적어 둔다. 새 채널은 만들지 않는다
3. **패키징·배정·설치**
   - `iot_smartphone` 폴더에서 버전 표기를 갱신한다: `powershell -ExecutionPolicy Bypass -File edge-driver/tools/set-version.ps1`([버전 표기](#버전-표기))
   - `smartthings edge:drivers:package edge-driver` → 드라이버 id를 적어 둔다
   - `smartthings edge:channels:assign <driver-id> --channel <channel-id>`
   - `smartthings edge:drivers:install <driver-id> --hub <hub-id> --channel <channel-id>`
   - `smartthings edge:drivers:installed --hub <hub-id>`에 `Homecam RPi`가 보이면 성공
4. **기기 추가·설정**
   - SmartThings 앱 → 기기 추가(+) → 주변 기기 검색 → "홈캠" 기기가 생김
   - 기기 설정: RPi 주소 = 허브용 HTTP 주소 `<RPi IP>:8081`(웹 HTTPS 포트 8443 아님, 아래 [준비](#준비)의 RPi 포트 참고), 조회 주기 5, 허브 토큰 = RPi 설정 `[hub] token`
5. **logcat 확인**
   - `smartthings edge:drivers:logcat` → 허브와 `Homecam RPi` 선택
   - 아래 [확인 순서](#확인-순서) 1~8을 차례로 한다. 4번(영상통화 허용 켜기)이 RISK-05(Lua POST) 확인이다
   - 결과(통과한 순서 번호, 실패한 로그 줄)를 PM에 알린다. 로그에 토큰 값은 나오지 않는다

각 단계의 자세한 설명은 아래 1~5절에 있다.

### 준비
- PC에 SmartThings CLI 로그인. 지금 PC는 토큰 갱신이 401로 실패하고 있다(RISK-02). 먼저 로그인부터 해결한다.
  - 로그: `%LOCALAPPDATA%\@smartthings\cli\Log\smartthings.log`
  - 수집기 세션 "[PM] SmartThings 센서 데이터 분석기 개발"과 해결책을 함께 본다.
- 허브와 RPi의 IP를 공유기 DHCP 예약으로 고정(SEC-04)
- RPi에서 `/hub/` 경로를 허브 IP에만 열고, 토큰을 정해 둔다(IFH-03, RPi 담당 세션 참고)
- RPi 포트: 허브 주소의 포트 = RPi 설정 `[server] port`. 드라이버는 이 포트를 http로 부른다
  - 이 집 RPi는 8081이다. 8080은 SmartThings 센서 수집기가 쓴다(서버 기본값 8080은 다른 서비스가 없는 RPi용)
  - 이 포트는 `/hub/*`만 받는다. 그 밖 경로는 308로 웹 HTTPS 주소로 보낸다
  - 스마트폰 웹은 HTTPS(RPi 설정 `[tls] port`, 기본 8443)로 받으며, 그 포트에서 `/hub/*`는 404다(PM 확정)
  - RPi 구현대로 HTTP와 HTTPS 포트를 나눈 서버에 붙인 연동 시험 18개 통과(2026-12-04)
- 채널: 수집기 드라이버가 쓰는 채널을 그대로 쓴다. 새로 만들지 않는다.

### 1. 로그인 확인

```powershell
smartthings edge:channels
```

- 채널 목록이 나오면 로그인 상태다. 수집기 채널의 id를 적어 둔다.
- 브라우저 로그인 창이 뜨거나 401이 나오면 로그인부터 다시 한다.

### 2. 패키징과 업로드

`iot_smartphone` 폴더에서 실행한다. 먼저 버전 표기를 갱신한다([버전 표기](#버전-표기)).

```powershell
powershell -ExecutionPolicy Bypass -File edge-driver/tools/set-version.ps1
```

```powershell
smartthings edge:drivers:package edge-driver
```

- 성공하면 드라이버 id와 버전이 나온다. 드라이버 이름은 `Homecam RPi`, packageKey는 `homecam-rpi-hub`다.
- 수집기 드라이버(`stcollector-rpi-status`)와 packageKey가 달라 서로 덮어쓰지 않는다.

### 3. 채널 배정과 허브 설치

```powershell
smartthings edge:channels:assign <driver-id> --channel <channel-id>
```

```powershell
smartthings edge:drivers:install <driver-id> --hub <hub-id> --channel <channel-id>
```

- 허브는 수집기 때 이미 이 채널에 등록돼 있으므로 `edge:channels:enroll`은 필요 없다. `smartthings edge:channels:enrollments <hub-id>`에 채널이 없을 때만 한다.
- id 없이 실행하면 목록에서 고를 수 있다.
- 확인: `smartthings edge:drivers:installed --hub <hub-id>`에 `Homecam RPi`가 보여야 한다.
- 드라이버를 고친 뒤에는 2단계와 `edge:channels:assign`을 다시 하고, 바로 반영하려면 `edge:drivers:install`도 다시 한다.

### 4. 앱에서 기기 추가

1. SmartThings 앱 → 기기 추가(+) → **주변 기기 검색**
2. 드라이버가 "홈캠" 기기를 하나 만든다. 이미 있으면 새로 만들지 않는다.
   - 수집기 드라이버도 검색에 응답하지만 이미 기기가 있어 새로 만들지 않는다.
3. 기기 설정에서 RPi 주소, 조회 주기, 허브 토큰을 입력한다.
4. 영상을 볼 때(ST-04): RPi에서 RTSP를 켠 뒤(`set-rtsp-password`), 홈캠 기기 설정에 같은 RTSP 계정·암호를 넣는다.
   - 다음 조회 때 공기계마다 "홈캠 <공기계 이름>" 카메라 기기가 생긴다.
   - SmartThings 앱에서 이 카메라 기기들로 카메라 그룹을 만든다(두 대 이상).

### 5. 루틴

- 움직임 알림: 조건 "홈캠 → 움직임 → 감지됨", 실행 "내게 알림 보내기"
- 소리 알림: 조건 "홈캠 → 소리 → 감지됨"
- 연결 이상 알림: 조건 "홈캠 → 열림/닫힘 → 열림". 회복 알림은 "닫힘"으로 하나 더 만든다.
- 공기계별 알림(카메라 기기). 앱 표시 이름은 앱이 정해 조금 다를 수 있다
  - 끊김: 조건 "홈캠 <공기계 이름> → 열림/닫힘 → 열림". 회복 알림은 "닫힘"으로 하나 더 만든다
  - 충전기 빠짐: 조건 "홈캠 <공기계 이름> → 전원 → 배터리"
  - 배터리 낮음: 조건 "홈캠 <공기계 이름> → 배터리 → 20% 이하". 충전 중에 울리지 않게 하려면 조건 "전원 → 배터리"를 함께 넣는다(모든 조건 충족)
  - 쓰지 않는 공기계(꺼 둔 것)의 카메라 기기에는 루틴을 만들지 않는다. 끊김이 열린 채로 있다
- 공기계별 알림 되돌리기
  - 루틴만 지우거나 끈다. 카메라 기기와 카메라 그룹은 그대로 둔다
  - 드라이버를 앞 버전(`battery`·연결·충전기가 없는 판)으로 되돌릴 때: 앞 버전 패키지를 다시 올리고 같은 채널로 설치한다. 기기는 지우지 않는다. 이 항목을 쓰던 루틴은 먼저 지운다(조건이 사라짐)

## 확인 방법 (logcat)

```powershell
smartthings edge:drivers:logcat
```

- 허브와 드라이버(`Homecam RPi`)를 고른다. PC와 허브가 같은 LAN에 있어야 한다.
- 특정 드라이버만 보려면 `smartthings edge:drivers:logcat <driver-id> --hub-address <허브 IP>`

### 확인 순서

| 순서 | 할 일 | logcat에 보여야 할 것 |
|---|---|---|
| 0 | logcat을 켠 뒤 드라이버 설치·재시작 | `홈캠 Edge 드라이버 <버전> (<빌드 일자>) 시작`, `홈캠 기기 시작, 드라이버 <버전> (<빌드 일자>)`. 버전이 루트 `VERSION`과 같은지 본다 |
| 1 | 기기 설정에 주소 입력 | `홈캠 상태 읽기 시작: 최대 5초 간격(바뀌면 바로)` |
| 2 | 아무것도 안 함 | 실패 로그가 없어야 한다(정상 조회는 로그를 남기지 않음) |
| 3 | 공기계 앞에서 움직임 | `motion 감지 (seq N → N+1)`, 앱의 움직임이 감지됨으로 |
| 4 | 앱에서 영상통화 허용 켜기 | `영상통화 허용 on (60초 뒤 자동 꺼짐)`. RISK-05(Lua POST) 확인 |
| 5 | 1분 기다림 | `영상통화 허용을 RPi 값에 맞춤: off`, 앱의 스위치가 꺼짐으로 |
| 6 | RPi 웹 서비스 중지 | `RPi 상태 읽기 실패 1~3회`, 앱의 열림/닫힘이 열림으로 |
| 7 | RPi 웹 서비스 다시 시작 | `RPi 상태 읽기 회복`, 닫힘으로 |
| 8 | 기기 설정의 토큰을 틀리게 바꾸고 스위치 켜기 | `HTTP 401 (토큰 확인)` 2회, `… 실패, off로 되돌림` |

### 로그별 원인

| 로그 | 원인 |
|---|---|
| `RPi 주소 설정이 비었거나 올바르지 않습니다` | 설정이 비었거나 경로·공백이 섞임. `IP:포트`만 넣는다. 연결 이상이 열림으로 보인다 |
| `RPi가 기다리는 조회를 받지 않음(<까닭>)` | RPi가 기다리기를 거절해 조회 주기로 읽는 중. `busy`: 동시 기다림 상한, `unsigned`·서명 문제: 토큰 확인, 그 밖: RPi 버전 확인 |
| `연결 실패: timeout`, `connection refused` | RPi 꺼짐, 서비스 중지, 주소·포트 오타, 허브 IP가 ufw·systemd 허용 범위 밖 |
| `HTTP 403`, `HTTP 404` | RPi 앱 단 허용 목록에 허브 IP 없음, 또는 RPi가 아직 `/hub/` 경로가 없는 버전 |
| `RPi가 ok=false로 응답` | RPi 서버 내부 상태 이상. RPi 로그 확인 |
| `응답 형식 오류` | JSON이 아닌 응답. RPi 버전 확인, 또는 주소에 웹 HTTPS 포트를 넣음 |
| `응답 값 오류: <필드>` | RPi 응답의 그 필드가 IFH-01 형식과 다름. RPi 버전 확인. 주소가 RPi가 아닌 다른 기기일 수도 있다 |
| `응답이 너무 커서 버림(16384바이트 초과)` | 주소가 RPi `/hub`가 아닌 다른 서비스를 가리킴, 또는 RPi 이상 |
| `연결 실패: closed` 등 연결 직후 끊김 | 주소에 웹 HTTPS 포트를 넣음. `[server] port`(이 RPi는 8081)로 바꾼다 |
| `HTTP 404` (`/hub/status`) | 주소에 웹 HTTPS 포트를 넣었을 때도 나올 수 있다. `[server] port`로 바꾼다 |
| `HTTP 308` | `/hub/` 밖 경로를 부름(드라이버는 그러지 않음). RPi 버전 확인 |
| `… (토큰·서명 확인)` | 쓰기가 401. 기기 설정의 허브 토큰과 RPi 토큰이 다름, 또는 nonce가 오래됨(재시도에서 새로 받음) |
| `서명 불일치(토큰 확인, 또는 RPi가 아닌 응답)` | 기기 설정의 허브 토큰과 RPi 토큰이 다름. 같다면 RPi가 아닌 곳의 응답 |
| `서명 없음(RPi 버전 확인)` | RPi가 서명을 넣지 않는 옛 버전, 또는 RPi가 아닌 곳의 응답 |
| `nonce 받기 실패: …` | 쓰기 전 조회가 실패함. 뒤의 이유를 본다 |
| `조회 응답에 nonce 없음(RPi 버전 확인)` | RPi가 쓰기용 nonce를 주지 않는 옛 버전 |
| `허브 토큰 설정 없음` | 기기 설정에 허브 토큰을 넣지 않음. 조회도 하지 않는다 |
| `응답에 enabled 없음` | `/hub/call-enable` 응답 형식이 IFH-02와 다름 |
| `RPi가 요청과 다른 값을 반영함` | RPi가 요청을 거절하고 현재 값을 돌려줌 |
| `응답 값 오류: rtsp…(카메라 영상 주소를 내지 않음)` | RPi 응답의 rtsp 값이 형식과 다름. 감지·스위치는 그대로 동작한다. RPi 버전 확인 |
| `카메라 기기 만들기: <id>` | RPi 목록에 처음 보는 공기계가 있어 카메라 기기를 만듦 |
| `카메라 <id> startStream → rtsp://***@…` | 카메라 그룹이 보기 시작해 주소를 냄(정상) |
| `카메라 <id> startStream: 빈 주소를 냄 (<까닭>)` | 까닭대로 고친다. `RTSP 암호 설정 없음`·`형식 오류`는 홈캠 기기 설정, `RPi의 RTSP가 꺼져 있음`은 RPi `[rtsp] enabled`, `RPi 설정에 없는 카메라`는 RPi 공기계 id가 바뀌었는지 본다 |
| 앱 화면이 안 나오는데 위 로그가 정상 | RPi 감사 로그의 `rtsp_denied`(암호 다름, RPi와 홈캠 기기 설정의 계정·암호 확인)와 RTSP 허용 주소를 본다 |

## 버전 표기

- 버전의 단일 기준은 저장소 루트 `VERSION` 파일이다(예: `0.1.0`).
- `src/init.lua` 맨 위의 두 상수가 드라이버 버전과 빌드 일자다.
  - `local DRIVER_VERSION = "0.1.0"`
  - `local BUILD_DATE = "2026-12-04"`
- 표기되는 곳
  - 드라이버 시작 로그 1줄: `홈캠 Edge 드라이버 0.1.0 (2026-12-04) 시작`
  - 기기 시작 로그: `홈캠 기기 시작, 드라이버 0.1.0 (2026-12-04)`
  - 기기 정보의 모델: `homecam-rpi 0.1.0 (2026-12-04)`. 새 기기는 만들 때, 이미 있는 기기는 버전이 바뀐 뒤 처음 시작할 때 `try_update_metadata`로 바꾼다. 앱의 기기 정보 화면에 보이는지는 미확인이다. 설정 화면에는 고정 문구만 둘 수 있어 넣지 않았다
- 패키징 전에 갱신한다(`iot_smartphone` 폴더에서)

```powershell
powershell -ExecutionPolicy Bypass -File edge-driver/tools/set-version.ps1
```

- `VERSION`과 오늘 날짜로 두 줄만 바꾼다. 다른 날짜를 쓰려면 `-Date 2026-12-04`를 붙인다.
- 바꾸지 않고 맞는지만 보려면 `-Check`를 붙인다. `VERSION`과 다르면 종료 코드 1이다.
- 스텁 시험(`stub_test.py`)도 `init.lua`의 버전이 루트 `VERSION`과 같은지 확인한다.
- 커밋은 PM이 한다. 갱신한 `init.lua`를 PM에 알린다.

## 파일

| 파일 | 내용 |
|---|---|
| `config.yml` | 드라이버 이름, packageKey(`homecam-rpi-hub`), 권한(`lan`, `discovery`) |
| `profiles/homecam.yml` | 기기 프로필(`homecam.v1`)과 설정 항목 |
| `profiles/homecam-camera.yml` | 카메라 기기 프로필(`homecam-camera.v1`, `videoStream`) |
| `src/init.lua` | 기기 생성, 기다리는 조회·주기 조회, 이벤트, 스위치 명령, 서명 확인, 카메라 기기 |
| `src/hmac_sha256.lua` | 순수 Lua 5.3 SHA-256·HMAC-SHA256(허브에 해시 모듈이 없어 넣음) |
| `tests/stub_env.py` | SmartThings 라이브러리 스텁. 아래 두 시험이 함께 씀 |
| `tools/set-version.ps1` | 패키징 전에 `init.lua`의 버전·빌드 일자를 루트 `VERSION`과 날짜로 갱신 |
| `tests/stub_test.py` | 가짜 HTTP로 `init.lua`를 돌려 보는 시험(238개, 카메라 기기 73개, 기다리는 조회 45개, 배터리 16개, 연결·충전기 26개 포함) |
| `tests/hmac_test.py` | `hmac_sha256.lua`를 Python `hashlib`·`hmac`과 맞춰 보는 시험(RFC 4231 시험 벡터 포함) |
| `tests/rpi_test.py` | 실제 RPi 서버(`rpi-server/`)와 camsim 또는 실제 공기계 앱에 붙여 보는 시험(camsim 모드 24개) |

### PC 시험

- 두 시험 모두 Lua 5.3(lupa)으로 `init.lua`를 실행한다.

```powershell
python -m pip install lupa
```

**가짜 HTTP 시험**

```powershell
python -X utf8 edge-driver/tests/stub_test.py
```

- 이벤트 순서와 값, `state_change`, POST 요청 모양, 실패·재시도·되돌림, 설정 처리, 응답 크기 상한과 필드 검사를 확인한다.

**RPi 서버 연동 시험**

- `rpi-server/README.md` 3장대로 시험용 설정을 만들고 서버를 켠다. 설정에서 바꿀 것
  - `[hub] allow = ["127.0.0.1"]`
  - `[detect] hold_s = 4`, `[call] allow_s = 10`(서버 하한)
  - `[camera] base_url = "http://127.0.0.1:<빈 포트>"`
  - HTTPS까지 켜려면 `[tls]`에 시험용 인증서와 빈 `port`를 넣는다. 시험은 `[server] port`만 부른다
- 공기계 시뮬레이터(`rpi-server/sim/camsim.py`)는 시험이 직접 켜고 끈다. 따로 켜 두지 않는다.
- 허브 토큰은 환경 변수로 준다(명령줄 기록에 남기지 않음).

```powershell
$env:HOMECAM_HUB_TOKEN = Read-Host "hub.token"
```

```powershell
python -X utf8 edge-driver/tests/rpi_test.py --addr 127.0.0.1:8080 --config <설정 파일> --hold 4 --allow 10
```

- 드라이버가 만든 요청을 Python `http.client`로 실제 서버에 보낸다. 1분 남짓 걸린다.
- 확인하는 것
  - 감지: 새 감지, 같은 event_id 재보고, 소리, 유지 시간 종료, 조회 사이 짧은 감지
  - 영상통화 허용: 켜기와 RPi 반영, 만료 타이머, 다시 켜기(연장), 만료 뒤 꺼짐, 허브 재시작 중 만료, 틀린 토큰(401) 재시도와 되돌림, 끄기, RPi 쪽 변경에 맞추기
  - 카메라 기기: RPi `rtsp.cams[]`의 battery·online·plugged를 battery·연결·충전기로 냄, 같은 값 반복 안 냄, 앱이 모름(-1)이면 내지 않음(camsim `/sim/battery`), 공기계 끊김·회복에 카메라 기기도 열림·닫힘
  - 연결 이상: 공기계 끊김(`camera_ok: false`)과 회복
- camsim 감지가 안 될 때는 `--no-detect`로 감지 부분만 건너뛴다.
- 토큰과 시간 값은 `--config`로 준 개발 설정 파일(`rpi-server/config.dev*.toml`, 커밋 안 함)에서 읽는다. 환경 변수(`HOMECAM_HUB_TOKEN`, `HOMECAM_CAM_TOKEN`)가 있으면 그것을 먼저 쓴다. 토큰은 출력하지 않는다.
- `--hold`, `--allow`, `--offline`을 빼면 설정 파일 값을 쓴다.

**실제 공기계 앱 모드**

- `--camera-url`을 주면 camsim을 띄우지 않고, 이미 떠 있는 공기계 앱(에뮬레이터 + `adb forward`)과 RPi 서버를 쓴다.
- 준비
  - 공기계 앱: 에뮬레이터에서 실행하고 `adb forward`로 PC 포트에 연결한다. 설정의 `[camera] base_url`과 같은 포트로 맞춘다.
  - RPi 서버: 같은 개발 설정으로 켠다. 시험 시작 때 `camera_ok`가 `true`여야 한다.

```powershell
python -X utf8 edge-driver/tests/rpi_test.py --addr 127.0.0.1:<허브 포트> --config <개발 설정 파일> --camera-url http://127.0.0.1:<앱 포트>
```

- 소리 감지는 앱 설정(IFC-07 `PUT /config`)으로 만든다.
  - 시험 전 값을 저장하고, 소리 문턱을 -90 dBFS, 최소 길이를 100 ms로 낮춘다.
  - 감지가 오면(최대 20초) 저장한 값으로 되돌린다. 시험이 실패해도 끝날 때 되돌린다.
- 움직임 감지는 `--adb <adb 경로>`를 주면 에뮬레이터 화면을 두 번 돌려(`adb emu rotate`) 만든다. 끝나면 두 번 더 돌려 원래 방향으로 둔다.
- 실제 앱 모드에서 건너뛰는 시험(출력 끝 "건너뜀" 목록에도 나옴)
  - 움직임 감지 → active, 유지 시간 뒤 inactive: `--adb`가 없을 때만 건너뛴다.
  - 같은 event_id 재보고 → 이벤트 없음: camsim의 재보고에 기댄다.
  - 조회 사이 짧은 감지 → active 뒤 inactive: 감지 길이를 정할 수 없다.
  - 공기계 끊김 → 열림, 공기계 회복 → 닫힘: 시험이 앱을 끄지 않는다.
  - 조건부: 문턱을 낮춰도 20초 안에 소리 감지가 없으면(에뮬레이터 마이크 무음) 소리 감지와 해제를 건너뛴다. 되돌린 뒤에도 감지가 이어지면(주변 소음) 소리 해제를 건너뛴다.
- 영상통화 허용 시험은 camsim 모드와 같다. 허용 시간만큼 기다리므로 3~4분 걸린다(허용 60초 기준).
- 2026-12-04 결과(에뮬레이터, 공기계 앱 0.2.0, `--adb` 사용): 15개 통과, 5개 건너뜀, 실패 없음
  - 건너뜀: 같은 event_id 재보고, 조회 사이 짧은 감지, 공기계 끊김·회복, 소리 감지
  - 소리 감지: 에뮬레이터 마이크 바닥 소음이 앱 문턱 하한 -90 dBFS보다 낮아 감지가 없었다. 사람이 PC 마이크 앞에서 소리를 내야 확인된다.
- 2026-12-04 결과
  - 1분 자동 꺼짐 반영 전: 15개 통과
  - 반영 뒤: 18개 통과(연달아 세 번 실행). camsim 감지 오류가 고쳐진 뒤 감지 5개까지 확인
- camsim은 진행 중인 공기계 이벤트 안의 감지를 같은 event_id로 잇는다. 이때 RPi seq가 오르지 않으므로 드라이버도 이벤트를 보내지 않는다. 시험은 RPi seq를 보고 기대값을 정한다.
- 허브의 Lua 소켓 동작은 확인하지 못한다. 아래 미확인 항목은 logcat으로 본다.

## 확인 못 한 점

- Lua POST(`ltn12.source.string`, `Content-Length` 헤더)가 허브에서 동작하는지(RISK-05). 수집기 드라이버는 GET만 검증했다.
  - PC 연동 시험으로 확인한 것: 드라이버가 만드는 URL·헤더·본문을 RPi 서버가 받고, 서버 응답을 드라이버가 읽는다.
  - RPi 서버는 `Content-Length`가 없으면(chunked) 411로 거절한다. 허브의 `socket.http`가 이 헤더를 그대로 보내는지는 logcat으로 본다.
- `cosock.socket.sleep`이 허브 런타임에서 재시도 대기에 쓰이는지
- 응답 크기 상한: 허브의 `socket.http`가 sink 오류(nil, 오류)에서 받기를 멈추는지. LuaSocket 표준 동작이며 PC에서는 스텁으로만 봤다. 멈추지 않아도 드라이버는 상한을 넘은 응답을 버린다
- 서명(SECR-08)
  - 순수 Lua HMAC이 허브에서 걸리는 시간. PC(lupa)에서는 응답 하나에 0.4 ms 안팎. 조회마다 한 번이라 허브가 수십 배 느려도 문제없을 것으로 봄. logcat에서 조회 간격이 밀리지 않는지 본다
  - 허브 `socket.http`가 돌려주는 응답 헤더 이름(소문자 `x-hub-sig`로 찾고, 없으면 원래 이름으로 찾음)
  - `src/hmac_sha256.lua`를 `require "hmac_sha256"`로 불러오는지(Edge 드라이버 `src/`의 다른 파일은 모듈로 불러올 수 있음)
- 설정의 `stringType: password`가 Edge 기기 설정에서 가려 보이는지
- 같은 값 이벤트에 `state_change = true`를 붙였을 때 루틴이 다시 실행되는지(ST-10의 seq 증가 알림)
- 스위치 명령 처리 중에 같은 기기의 조회 타이머가 동시에 도는지. 돌더라도 `cmd_gen`으로 오래된 값을 무시한다.
- JSON 모듈 경로: `st.json`을 먼저 쓰고 없으면 `dkjson`을 쓴다(수집기 드라이버와 같음).
- 카메라 기기(ST-04)
  - 조회 중(주변 기기 검색 밖)에 부른 `try_create_device`로 LAN 기기가 만들어지는지. 안 되면 주변 기기 검색 때 만들어지므로 그때 검색을 한 번 누른다
  - 드라이버가 만든 카메라 기기로 카메라 그룹을 만들고 재생되는지(1단계는 시험 드라이버의 같은 구성으로 확인)
  - 카메라 그룹을 여닫을 때 startStream·stopStream이 오는 때. 앱이 다시 붙을 때 startStream을 새로 보내는지
  - RTS-09(실기 시험): 재생을 끝낼 때 앱이 stopStream을 실제로 보내는지. 오지 않으면 startStream 뒤 짧은 시간(예: 2분)에 빈 값으로 지우는 타이머를 검토하고, 지운 뒤에도 재생이 이어지는지 본다
  - PC 연동 시험으로 확인한 것: 실제 RPi 서버의 `rtsp` 값으로 카메라 기기를 만들고, 드라이버가 낸 주소의 계정·암호로 RPi RTSP Digest 인증을 통과함
- 카메라 기기 배터리
  - 같은 이름(`homecam-camera.v1`)의 프로필에 `battery`를 더한 패키지를 설치하면 이미 있는 카메라 기기도 따라가는지. 커뮤니티 보고로는 따라가지만 공식 문서로는 미확인. 앱에 늦게 보이면 앱을 껐다 켜 본다
  - 따라가지 않으면 드라이버가 기기마다 한 번 `try_update_metadata({profile = "homecam-camera.v1"})`로 같은 프로필을 다시 붙인다(공식 문서: LAN 기기도 profile 변경 지원). 같은 프로필 다시 붙이기가 실제로 갱신을 일으키는지는 미확인
  - 배터리가 더해진 뒤에도 카메라 카드, 카메라 그룹 재생, 기존 루틴이 그대로인지(범주와 ocfDeviceType은 그대로 둠)
  - `battery`는 CLI로 루틴 조건(0~100 숫자)을 확인했다. 앱에서 실제로 골라 알림이 오는지는 미확인
  - `powerSource`는 CLI로 루틴 조건(battery, dc, mains, unknown)을 확인했다. 앱에 보이는 이름은 미확인
- 카메라 기기 연결·충전기
  - `contactSensor`·`powerSource`를 더한 뒤 대시보드 카드 모양, 카메라 그룹 목록과 재생이 그대로인지
  - 카메라 기기를 여는 화면에서 영상 대신 열림/닫힘이 앞에 보이는지(capability 순서는 videoStream이 먼저)
  - 같은 이름 프로필 갱신이 이미 있는 기기 3개에 언제 반영되는지(battery와 같음)
- 기다리는 조회
  - `cosock.spawn` 작업 안에서 낸 이벤트·`set_field`·`try_create_device`가 기기 스레드에서 한 것과 같이 동작하는지
  - 잡힌 요청이 도는 동안 스위치 명령·새로고침·startStream이 바로 처리되는지(logcat 시각으로 본다)
  - 소켓 timeout(기다림 + 5초)이 허브 `socket.http`에서 그대로 걸리는지. RPi 전원을 끄고 연결 이상 열림까지 걸린 시간을 잰다(예상 약 20초)
  - `cosock.socket.gettime`이 없으면 `socket.gettime`, 그것도 없으면 `os.time`(1초 단위)을 쓴다. 어느 것을 쓰는지는 동작에 영향이 작다(요청 간격 계산만)
  - PC 연동 시험으로 확인한 것: 실제 RPi 서버(작업 트리)에 서명한 기다리는 요청이 받아지고, 감지 → 드라이버 이벤트 지연을 잼. 옛 RPi 서버(기다리기 없음)에서도 기존 연동 시험 18개 통과
