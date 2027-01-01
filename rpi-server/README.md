# 홈캠 RPi 서버

공기계 홈캠의 RPi 쪽 서버. 녹화는 저장하지 않고 공기계에서 받아 중계한다(REC-07).

- 기술 선택과 이유: [TECH.md](TECH.md)
- 공기계 ↔ RPi 인터페이스(합의, 하나뿐인 기준): [android-app/IFC.md](../android-app/IFC.md)

## 1. 하는 일
| 경로 | 대상 | 내용 |
|---|---|---|
| `GET /hub/status` | 허브 드라이버(IFH-01) | 메모리 상태만 응답. 30초 유지, `*_seq`, `call_enabled`, `call_allow_remaining_s`, `camera_ok`, `rtsp`(카메라별 연결·배터리 포함, 5.15). `wait`·`since`(tag)를 주면 바뀔 때까지 기다렸다 답함 |
| `POST /hub/call-enable` | 허브 드라이버(IFH-02) | `X-Hub-Token` 헤더 필수. 켜면 60초(`call.allow_s`)만 허용, 다시 켜면 연장, 끝나면 RPi가 끔. 바뀐 값을 공기계에 바로 전달 |
| `/api/*` | 스마트폰 웹 화면(IFW) | 로그인, 상태, 타임라인, 녹화 재생 중계, 설정, 실시간 영상, 영상통화 시그널링 전달 |
| `/`, `/login` | 스마트폰 브라우저 | 웹 화면(보기·설정·상태 탭) |
| `rtsp://<RPi>:8554/<카메라 id>` | SmartThings 앱 카메라 그룹(ST-04) | 공기계 저화질 H.264(설정하면 AAC)를 다시 인코딩하지 않고 RTSP로. `[rtsp] enabled` 일 때만(기본 끔, 5.15) |

- `/hub/`는 설정의 `hub.allow` 목록 주소만 받는다. 운영에서는 SmartThings 허브의 IP만 적는다(RPi 자신의 IP가 아님). 루프백은 이 PC 시험(3.2절)에서만 넣는다
  - 서버가 시작할 때 `hub.allow`에 RPi 자신의 주소가 있거나 비어 있으면 WARN을 남긴다. 거절된 허브 요청은 웹 상태 탭 "허브 요청" 줄에 보인다
- 포트 두 개(TBD-06, 6·7장)
  - HTTPS `tls.port`(기본 8443): 스마트폰 웹 화면과 `/api/*`. `/hub/`는 받지 않는다(404)
  - 같은 포트로 평문 HTTP가 오면(주소창에 `주소:8443`만 친 경우) 같은 호스트·경로의 `https://`로 308만 보내고 닫는다. 다른 내용·쿠키는 주지 않고, 요청 머리를 5초 안에 다 보내지 않으면 끊는다
  - HSTS(NET-06): `tls.hsts_max_age`를 0보다 크게 두면 HTTPS 응답에 `Strict-Transport-Security: max-age=<값>`을 넣는다. 자체 CA 라 `includeSubDomains`·`preload`는 넣지 않는다
    - 기본은 0(끔). HSTS는 포트가 아니라 호스트 단위라 같은 호스트의 다른 http 서비스(센서 수집기)가 막힐 수 있어 기본은 끔. 홈캠 전용 호스트 이름을 쓸 때만 켠다
    - IP 주소로 접속하면 브라우저가 HSTS를 무시하므로, 지금처럼 IP로 쓸 때는 켜도 효과가 없다
  - HTTP `server.port`(기본 8081): 허브 드라이버의 `/hub/*`만. 그 밖의 요청은 HTTPS 포트의 같은 경로로 보낸다(308)
  - HTTPS를 끄면(`tls.enabled = false`, 이 PC 시험용) HTTP 포트 하나에서 모두 받는다
- 공기계 앱은 HTTP 서버만 한다. RPi가 클라이언트로 붙는다(SSE 이벤트 스트림, 실시간 fMP4, 녹화 목록·파일, 설정).

### 1.1 웹 API
| 경로 | 내용 |
|---|---|
| `POST /api/login`, `POST /api/logout` | 로그인(웹 비밀번호). 로그인한 세션은 손님 |
| `POST /api/elevate`, `POST /api/demote` | 관리자 암호로 관리자 되기(30분), 손님으로 돌아가기. 손님이 관리자 전용 API를 부르면 403 `elevate: true`(5.13) |
| `GET /api/state`, `GET /api/system` | 감지·공기계 상태, RPi 상태(버전·빌드 일자, HTTPS 인증서 남은 날, CA 지문 포함) |
| `GET /api/ca.crt` | 스마트폰에 설치할 공개 CA 인증서 내려받기(로그인 뒤에만) |
| `GET /api/timeline?from=&to=` | 저화질 구간과 고화질 이벤트(최대 2일 범위) |
| `GET /api/media/<id>`, `GET /api/thumb/<id>` | 녹화 파일·썸네일 중계(Range) |
| `GET /api/live?q=lq\|hq` | 실시간 fMP4 중계(기본 저화질). 헤더 `X-Homecam-Mime`에 코덱 |
| `GET/PUT /api/config` | 공기계 설정 읽기·쓰기 |
| `POST /api/call/offer`, `POST /api/call/hangup` | 영상통화 시그널링 전달(TECH.md 3장). 허용이 꺼져 있으면 403, 통화 중이면 409 |

## 2. 폴더
| 파일 | 용도 |
|---|---|
| `homecam/server.py` | HTTP 서버, 연결·본문 도우미, 허브·웹 API 문(검사 순서) |
| `homecam/routes.py` | 경로 표: (메서드, 경로, 권한, 처리 함수). 표에 없으면 거부 |
| `homecam/handlers/` | 경로별 처리 함수(hub·auth·status·settings·media) |
| `homecam/state.py` | 감지·영상통화 허용·공기계 연결 상태(메모리) |
| `homecam/camclient.py` | RPi → 공기계 호출, SSE 이벤트 스트림 |
| `homecam/live.py` | 실시간 fMP4 중계(연결 하나 → 시청자 여러 명) |
| `homecam/rtsp.py` | SmartThings 앱용 RTSP(실시간 중계에 붙어 H.264·AAC 를 RTP 로, 5.15) |
| `homecam/auth.py` | 비밀번호 해시, 세션 쿠키, 로그인 제한 |
| `homecam/sysinfo.py` | RPi 온도·메모리·전압 부족 |
| `homecam/version.py` | 버전(저장소 루트 `VERSION`)과 빌드 일자(설치본의 `BUILD_DATE`, 없으면 `dev`) |
| `homecam/web/` | 웹 화면 정적 파일 |
| `sim/camsim.py` | 공기계 시뮬레이터(`android-app/IFC.md`대로. 통화는 가짜 answer) |
| `tests/` | 자동 시험(unittest) |
| `deploy/` | systemd 유닛, journald 설정, 설치 스크립트, HTTPS 인증서 스크립트(`make-certs.sh`) |
| `config.example.toml` | 설정 예시(비밀값 없음) |

## 3. 이 PC(Windows)에서 실행
- 준비: Python 3.11 이상. 추가 패키지 없음
- 녹화 재생과 실시간 영상까지 시험하려면 ffmpeg가 필요하다(3.1절). 없으면 그 둘만 빼고 동작한다

### 3.1 ffmpeg 받기(`.tools/`, 저장소에 올리지 않음)
- 출처: GitHub `BtbN/FFmpeg-Builds` 릴리스 `latest`의 `ffmpeg-master-latest-win64-gpl.zip`(약 200MB)
- 같은 릴리스의 `checksums.sha256`으로 확인한다
- zip 안의 `bin/ffmpeg.exe`, `bin/ffprobe.exe`만 `rpi-server/.tools/ffmpeg/`에 둔다. 시뮬레이터가 알아서 찾는다
- 시스템에 설치하거나 PATH를 바꾸지 않는다

```powershell
Get-FileHash .tools\dl\ffmpeg-master-latest-win64-gpl.zip -Algorithm SHA256
```

### 3.2 시험용 설정 만들기
- `config.example.toml`을 `config.dev.toml`로 복사하고 아래만 바꾼다(이 파일은 저장소에 올리지 않는다)
  - `[server] host = "127.0.0.1"`
  - `[web] password_hash`: 아래 명령 결과
  - `[hub] allow = ["<허브 IP>"]`, `token`: 아래 명령 결과
    - 이 PC에서 허브 경로를 직접 시험(4.2절)할 때만 허브 IP 자리에 루프백 주소를 넣는다. 서버가 시작할 때 "RPi 자신의 주소" WARN이 나오는 것은 이 경우 정상이다
    - RPi 운영 설정에는 루프백이나 RPi 자신의 IP를 넣지 않는다
  - `[camera] base_url = "http://127.0.0.1:8090"`, `token`: 아래 명령 결과
  - `[tls] enabled = false`(HTTPS는 4.4절에서 따로 시험)

```powershell
python -m homecam hash-password
```

```powershell
python -m homecam gen-token
```

### 3.3 서버와 시뮬레이터 켜기
- 터미널 두 개에서 `rpi-server` 폴더 기준으로 실행한다

```powershell
python sim/camsim.py --config config.dev.toml --auto 90
```

```powershell
python -m homecam serve --config config.dev.toml
```

- 시뮬레이터(공기계 흉내)
  - `camera.base_url` 주소에서 HTTP 서버를 연다. 토큰도 같은 설정 파일에서 읽는다
  - 지난 48시간의 가짜 저화질 녹화(1분 단위, 끊긴 구간 2곳)와 가짜 고화질 이벤트를 만든다
  - SSE: heartbeat 5초, status 10초. `--auto 90`이면 평균 90초마다 무작위 감지
  - 창에 `m` = 움직임 감지, `s` = 소리 감지(같은 event_id로 1초 간격 3번 보냄), `q` = 끝
  - ffmpeg가 있으면 녹화 파일을 요청 때 만들어 `.sim-cache/`에 두고, `/live`는 0.5초 조각 fMP4를 낸다
- 브라우저에서 `http://127.0.0.1:8081/` → 로그인

## 4. 시험 방법

### 4.1 자동 시험
```powershell
python -m unittest discover -s tests -t .
```
- 감지 유지·카운터(ST-10), 짧은 감지 보존, 같은 event_id 반복 보고(카운터 1번만), 공기계 연결 판정
- 허브 IP 제한, 토큰 헤더(쿼리 토큰 거절), 영상통화 허용의 공기계 즉시 전달
- 영상통화 허용 시간: 60초 뒤 자동 꺼짐과 공기계 알림, 다시 켜기로 연장, 꺼진 뒤 새 통화 403, 진행 중 통화는 끊지 않음
- 영상통화 시그널링: 로그인·출처·허용 확인, answer 전달, 통화 중 409, 끊기
- SSE 감지·상태 반영, 로그인 필요 여부, 다른 출처 요청 거절, 타임라인·설정 중계, 영상통화 허용 꺼짐 시 403
- ffmpeg가 있을 때: 녹화 Range 재생, 실시간 두 시청자 동시 중계

### 4.2 손으로 하는 허브 경로 시험
- 서버와 시뮬레이터를 켠 상태에서(토큰은 설정 파일 값)

```powershell
curl.exe -s http://127.0.0.1:8081/hub/status
```

```powershell
curl.exe -s -X POST -H "X-Hub-Token: <hub.token>" -H "Content-Type: application/json" -d '{\"enabled\": true}' http://127.0.0.1:8081/hub/call-enable
```

- 확인할 것
  - 시뮬레이터 창에서 `m` → `/hub/status`의 `motion`이 `active`, `motion_seq` + 1(감지 메시지가 3번 와도 1만 오름)
  - 30초 뒤 `inactive`, 카운터는 그대로
  - `call-enable` 뒤 시뮬레이터 창에 "영상통화 허용 = True", 60초 뒤 "False". 그동안 웹 화면 위에 "통화 허용 N초"
  - 시뮬레이터를 끄고 15초 뒤 `camera_ok`가 false, 다시 켜면 몇 초 안에 true

### 4.3 웹 화면 시험(스마트폰 크기)
- 보기: 실시간 영상(지연 약 1초), 타임라인을 끌면 그 시각의 저화질 재생, 꺾쇠나 이벤트 목록을 누르면 고화질 재생, "실시간" 버튼으로 돌아옴
- 영상통화(WEB-03): HTTPS로 접속해야 한다(4.4절). 시뮬레이터는 가짜 answer만 내므로 실제 연결은 4.5절 방법으로 본다
  - 허용이 꺼져 있으면 "영상통화" 버튼이 눌리지 않고 안내가 나온다. 허브 흉내로 켜면(4.2절) "지금 걸 수 있습니다 (N초 남음)"
  - 누르면 전체 화면: 공기계 영상, 내 카메라 작은 화면, 통화 시간, 마이크·카메라 끄기, 끊기
  - 통화 중에는 실시간 영상(MSE)을 멈추고, 끊으면 다시 붙는다
- 설정: 공기계 설정(IFC-07 필드)을 읽고 바뀐 값만 저장(버전이 1 오름). 범위 밖 값은 공기계 오류 코드를 보여 줌
- 상태: 공기계 배터리 온도·저장 공간·화질별 사용량, 감지 누적, 허브 마지막 조회

### 4.4 HTTPS 시험(이 PC)
- 자동 시험 `tests/test_tls.py`: openssl로 임시 CA를 만들어 HTTPS 포트 접속, CA 없는 클라이언트 거절, HTTP 포트의 웹 요청 308(HTTPS 포트로), 허브는 HTTP 포트만, Secure 쿠키, 로그인 뒤 CA 내려받기, 깨진 핸드셰이크, HTTPS 포트에 온 평문 HTTP의 308을 확인한다
- 손으로 할 때: `config.dev.toml`을 복사한 `config.devtls.toml`(저장소에 올리지 않음)에 `[tls]`를 넣고 인증서를 만든다
  - 경로는 `.dev-tls/`(저장소에 올리지 않음). Git Bash에서는 `MSYS_NO_PATHCONV=1`이 필요하다

```powershell
$env:MSYS_NO_PATHCONV = '1'; $env:PYTHON = 'python'; & "C:\Program Files\Git\bin\sh.exe" deploy/make-certs.sh init config.devtls.toml
```

- 앱 안 브라우저나 일반 브라우저는 이 CA를 믿지 않아 경고가 난다. Windows 인증서 저장소에는 넣지 않는다

### 4.5 영상통화 끝에서 끝 시험(이 PC)
- 머리 없는 Chrome(임시 프로필, 개발 인증서 공개키만 신뢰, 가짜 카메라·마이크)으로 했다. 시험 스크립트는 저장소에 넣지 않았다
  - 탭 A = 스마트폰 웹 화면, 탭 B = 공기계 흉내(진짜 WebRTC answer 를 만듦)
  - A 의 offer 는 실제 RPi 서버(로그인·허용 확인)와 시뮬레이터를 거치고, 응답의 가짜 answer 만 B 의 answer 로 바꿔 넣었다
- 확인한 것
  - 허용 전 버튼 꺼짐, 허브 흉내로 켠 뒤 버튼 켜짐과 남은 초
  - "통화 중" 표시, 공기계 영상 640x480과 음성 트랙 수신, 내 카메라 미리보기
  - 공기계 쪽이 스마트폰의 음성과 영상을 받음(양방향)
  - 마이크 끄기·켜기, 끊기 → 화면 닫힘, 실시간 영상 다시 붙음, 공기계 `call_active` false

### 4.6 RPi 부하 시험(RT-31)
- 목적: RPi(특히 코어 1개, 낮은 클럭으로 제한한 RPi)가 고화질 실시간 2명을 버티는지, 같이 도는 서비스가 밀리지 않는지 본다
- 실제 공기계가 없으면 이 PC의 시뮬레이터를 공기계 대신 RPi에 붙인다
  - 시뮬레이터 실시간 영상: 설정 값 크기·비트레이트(기본 고화질 1920x1080 4Mbps, 저화질 848x480 0.5Mbps, 30fps). 실제 공기계 기본값과 같다
  - 영상 왼쪽 위에 이 PC 시각(밀리초)이 찍힌다. 지연 측정용
  - 시뮬레이터는 공기계의 녹화(29fps 이상) 항목은 확인하지 못한다. 그 항목은 실제 공기계로 다시 본다

```mermaid
flowchart LR
  S["이 PC: camsim<br/>PC 주소:8090"] -- "fMP4 1개(화질마다)" --> R["RPi 홈캠 서버"]
  R -- "HTTPS 8443" --> A["스마트폰 1<br/>q=hq"]
  R -- "HTTPS 8443" --> B["스마트폰 2(또는 PC 브라우저)<br/>q=hq"]
```

- 준비
  - 이 PC: 시뮬레이터용 설정(예: `config.dev-load.toml`, 커밋 안 됨)에 `[camera] base_url = "http://<이 PC 주소>:8090"`, `[camera] token` = RPi 설정과 같은 값
  - 이 PC: Windows 방화벽에서 `python`의 8090 받기를 집 대역에만 허용한다(처음 실행 때 뜨는 창에서 "개인 네트워크")
  - RPi: `[camera] base_url`을 `http://<이 PC 주소>:8090`으로 바꾸고 재시작. 시험이 끝나면 공기계 주소로 되돌린다
  - 시뮬레이터 실행: `python -X utf8 sim/camsim.py --config config.dev-load.toml`

- 진행(10분)
  - 스마트폰 2대(없으면 1대 + PC 브라우저)로 로그인하고 실시간 화질을 고화질로 둔다
  - 시청 화면은 시험 내내 보이게 둔다. 웹은 화면이 숨겨지면(탭 전환, 창 최소화, 다른 창에 완전히 가려짐, 스마트폰 화면 꺼짐) 실시간 연결을 스스로 끊고, 다시 보이면 곧 다시 붙는다. 그래서 보는 순간에는 영상이 움직여도 그 사이에는 중계가 없다
    - PC 브라우저 창 2개는 터미널·다른 창에 가려지지 않게 나란히 둔다
  - 끊김 원인을 볼 때: RPi 설정 `[log] live_debug = true`로 재시작하면 시청 연결 하나하나의 시작·끝(이유, 시간, 평균 Mbps)이 로그에 남는다. 시험이 끝나면 끈다
    - 끝 이유: "브라우저가 끊음"(화면 숨김·화질 바꾸기·새로고침 포함), "따라오지 못함(대기열 넘침)", "공기계 연결 끊김", "15초 동안 영상 조각 없음", "준비 안 됨(공기계 영상 없음)"
    - 웹이 503을 받은 때와 타임라인 502의 원인(연결 거부, 시간 초과, 공기계 응답 상태)은 `live_debug`와 상관없이 INFO 로그에 남는다
    - "중계 멈춤(시청자 없음)"은 마지막 시청자가 떠나고 10초 동안 아무도 붙지 않았을 때 찍힌다
  - 첫 화면이 늦을 때: 웹 화면은 진단을 두 번 보낸다. `stage` "load"는 페이지를 불러온 직후, "play"는 첫 재생 1초 뒤다. 15초 안에 재생되지 않으면 "timeout", 그 전에 화면을 떠나면 "leave"로 보낸다. RPi INFO 로그의 `웹 진단:` 줄에 다음이 있다: 페이지 탐색과 리소스별(theme.js, style.css, app-core.js·app-start.js, /api/state) 연결·TLS·TTFB 시각, 바로 앞 로그인 화면의 연결 시간(`login`), 실시간 단계별 시간(응답, 첫 데이터, 첫 프레임, 재생), video 이벤트(waiting, stalled, error 등)와 MSE 상태, 코덱 지원, 브라우저 종류. 로그인한 화면만 보내고, 16KB·10분에 20번까지만 남긴다
  - 영상·소리가 어긋날 때: 중계는 공기계에 연결할 때마다 INFO 로그에 `트랙 시각: 영상 시작 …초, 소리 시작 …초(차이 …), 편집 목록 …`을 남긴다. 받은 끝 시각 차이가 0.3초 넘게 바뀌면 다시 남긴다. 같은 값(`relay`)이 `웹 진단:` 줄에도 붙는다. 이 값은 공기계가 붙인 타임스탬프이고, 웹은 이 시각대로 재생한다
  - RPi에서 시작 값을 적고, 10분 뒤 다시 적는다

```powershell
systemctl show homecam -p CPUUsageNSec -p MemoryCurrent -p MemoryPeak
```

```powershell
vmstat 10 60
```

```powershell
vcgencmd get_throttled; vcgencmd measure_temp
```

  - 홈캠 CPU 평균(%) = (끝 `CPUUsageNSec` − 시작 값) ÷ (경과 초 × 10⁹) × 100. 코어가 1개면 그대로 전체 대비 비율이다
  - 전체 CPU: `vmstat`의 `us + sy` 평균(`id`가 남은 몫)
  - 지연: 스마트폰 화면의 영상 시각과 이 PC 시계를 같이 사진으로 찍어 뺀다(스마트폰과 PC 시계는 인터넷 시각으로 맞아 있어야 한다). 1분마다 3번
  - 끊김: 웹 영상이 멈추거나 "다시 연결"이 뜬 횟수. PC 브라우저면 개발자 도구에서 `video.getVideoPlaybackQuality()`의 `droppedVideoFrames`
  - 같이 도는 서비스: 시험 전후 `systemctl is-active <서비스들>`와 그 서비스 로그의 경고 수

| 지표 | 합격 기준 | 근거 |
|---|---|---|
| RPi 전체 CPU 평균(`us + sy`) | 70% 이하 | RT-31, RISK-04 |
| 실시간 지연 | 2초 이하(평균), 3초를 넘는 때 없음 | VIEW-03(1~2초) |
| 끊김 | 10분 동안 영상 멈춤·재연결 0번 | RT-31 |
| 홈캠 메모리 | `MemoryPeak` 80MB 이하(`MemoryMax` 96MB는 그대로 둔다. 같은 RPi 서비스들의 메모리 상한 합 약 576MB 안) | SRV-T8 |
| RPi 남은 메모리 | `free -m`의 `available`이 시험 내내 150MB 이상. 한 번이라도 밑돌면 실패 | 공동 사용(센서 쪽 기준) |
| 전원·온도 | `get_throttled` 0x0 유지(전압 부족이 한 번이라도 생기면 실패), 온도 80℃ 미만 | 해당없음(하드웨어) |
| 같이 도는 서비스(센서 수집기) | 모두 active, 시험 중 새 경고 없음. 수집 CLI 1회가 15초를 넘거나 저장 간격이 10분을 넘으면 실패 | 공동 사용(센서 쪽 기준, 센서 로그로 확인) |

- 기준을 넘으면: 저화질(q=lq)로 같은 시험을 해서 어디까지 되는지 적고 PM에 알린다. CPU가 원인이면 TLS 암호화 몫이 큰지(HTTP와 비교) 본다
- 홈캠의 CPU 양보(`Nice`, `CPUWeight`)는 지금 두지 않았다. 센서 쪽 기준을 넘으면 그때 정한다(PM 결정 대기)

## 5. RPi 배포 절차(사용자·PM 확인 뒤에만)
- 이 절은 절차만 적는다. 실제 배포는 사용자와 PM이 확인한 뒤에 한다
- IP, 토큰, 비밀번호는 이 문서에 적지 않는다. `<…>` 자리에 실제 값을 넣는다

```mermaid
flowchart TD
  A["5.1 사용자: SD카드에 OS 설치"] --> B["5.2 사용자: 공유기 DHCP 예약<br/>RPi·공기계·허브"]
  B --> C["5.3 사용자: SSH 접속 확인"]
  C --> D["5.4 코드 복사, install.sh"]
  D --> E["5.5 설정 파일 채우기<br/>비밀번호 해시, 토큰, IP"]
  E --> F["5.6 HTTPS 인증서 만들기"]
  F --> G["5.7 서비스 시작과 확인"]
  G --> H["5.8 연결: 공기계 앱, 허브 드라이버,<br/>스마트폰 CA 설치(6장)"]
```

### 5.1 사용자: SD카드에 OS 설치
- 준비물: Raspberry Pi 3B, microSD카드(16GB 이상, 가능하면 고내구성), 5V 2.5A 전원, PC
- PC에 Raspberry Pi Imager를 설치하고 연다
- 장치 "Raspberry Pi 3", 운영체제 "Raspberry Pi OS (other) → Raspberry Pi OS Lite (64-bit)"를 고른다
- "설정 편집"에서 다음을 넣는다
  - 호스트 이름: 예) `homecam`
  - 사용자 이름과 비밀번호: 홈캠 웹 비밀번호와 다른 값
  - 무선 LAN: 집 Wi-Fi 이름과 비밀번호, 국가 `KR`(유선 연결이면 생략)
  - 로케일: 시간대 `Asia/Seoul`
  - 서비스 탭: "SSH 사용" 켜기. 가능하면 "공개 키 인증만 허용"과 PC의 공개 키
- SD카드에 쓰고, RPi에 꽂아 전원을 넣는다. 첫 부팅은 몇 분 걸린다

### 5.2 사용자: 공유기 DHCP 예약(주소 고정)
- 공유기 관리 화면 → DHCP(또는 "고정 IP 할당", "주소 예약")에서 세 기기의 주소를 고정한다
  - RPi: 홈캠 서버. 이 주소가 HTTPS 인증서(`[tls] san_ips`)와 스마트폰 접속 주소가 된다
  - 공기계: RPi 설정 `camera.base_url`에 들어간다(IFC-10)
  - SmartThings 허브: RPi 설정 `hub.allow`에 들어간다(SEC-04)
- 기기 목록에서 MAC 주소로 기기를 찾는다. 공기계는 Android Wi-Fi 설정에서 "기기 MAC 사용"(무작위 MAC 끄기)으로 바꾼 뒤 예약한다
- 예약한 뒤 각 기기를 다시 연결해 새 주소를 받게 한다
- 집 네트워크 대역(CIDR, 예: `<앞 세 자리>.0/24`)을 적어 둔다. 설치 때 `HOMECAM_LAN`으로 쓴다
- 손님용 Wi-Fi가 있으면 손님 기기는 그쪽에 연결하게 한다(공기계 ↔ RPi는 HTTP, TECH.md 4장)

### 5.3 사용자: SSH 접속 확인
- PC PowerShell에서 접속한다(처음 접속 때 지문을 묻으면 `yes`)

```powershell
ssh <사용자>@<RPi 주소>
```

- 접속한 뒤 패키지를 최신으로 하고, 필요한 것을 확인한다

```powershell
sudo apt update && sudo apt full-upgrade -y && sudo apt install -y ufw openssl
```

```powershell
python3 --version
```

- Python 3.11 이상이어야 한다(Bookworm 이상이면 충족)

### 5.4 코드 복사와 설치
- PC에서 `rpi-server` 폴더의 필요한 것만 RPi로 복사한다(`.tools/`, `.sim-cache/`, `.dev-tls/`, `config.dev*.toml`은 필요 없다)
- 받을 폴더를 먼저 만든다(처음 한 번)

```powershell
ssh <사용자>@<RPi 주소> mkdir -p rpi-server
```

```powershell
scp -r VERSION rpi-server/homecam rpi-server/deploy rpi-server/config.example.toml <사용자>@<RPi 주소>:~/rpi-server/
```

- RPi에서 설치 스크립트를 돌린다

```powershell
sudo HOMECAM_LAN=<집 대역 CIDR> sh ~/rpi-server/deploy/install.sh
```

- 하는 일
  - 버전 기록: 저장소 루트 `VERSION`을 `/opt/homecam/VERSION`으로, 설치한 날을 `/opt/homecam/BUILD_DATE`(YYYY-MM-DD)로. `VERSION`을 빠뜨리면 멈춘다
  - 시스템 사용자 `homecam`, 코드 `/opt/homecam`, 설정 `/etc/homecam/config.toml`(없을 때만 만듦, 권한은 매번 homecam 600)
  - 인증서 폴더 `/etc/homecam/tls`(root:homecam 750), CA 개인키 폴더 `/etc/homecam/ca`(root 700). 서버 개인키 `server.key`가 있으면 homecam 600으로 맞춤
  - systemd 유닛(`MemoryMax=96M`, 집 대역만 통신), 홈캠 전용 journald 네임스페이스(`/etc/systemd/journald@homecam.conf`, 메모리 로그, 다른 서비스 로그는 그대로), ufw(집 대역에서 8443·8081, 설정 파일의 포트를 읽음. 8080은 열지 않음)
- 이 시점에는 설정이 비어 있어 서비스가 "설정 오류"로 멈춰 있다. 정상이다
- `install.sh`는 ufw 규칙만 넣고 ufw를 켜지는 않는다(SSH가 끊길 수 있어서). 처음 한 번 사용자가 직접 켠다
  - SSH(22)를 집 대역에 먼저 열고 켠다. 순서를 바꾸면 SSH가 끊긴다

```powershell
sudo ufw allow from <집 대역 CIDR> to any port 22 proto tcp comment ssh
```

```powershell
sudo ufw default deny incoming && sudo ufw enable && sudo ufw status
```

  - `status`에 22·8443·8081 세 줄이 모두 집 대역으로만 보이면 된다

### 5.5 설정 파일 채우기
- 웹 비밀번호 해시와 토큰 두 개를 만든다(RPi에서)

```powershell
cd /opt/homecam && python3 -m homecam hash-password
```

```powershell
cd /opt/homecam && python3 -m homecam gen-token
```

- `hash-password`는 웹(손님) 암호를 받는다. 10자 이상(5.14와 같은 규칙)
- `gen-token`은 두 번 돌려 허브용과 공기계용을 따로 만든다. 두 값은 서로 달라야 한다
- 설정 파일을 연다

```powershell
sudo nano /etc/homecam/config.toml
```

| 위치 | 넣을 값 |
|---|---|
| `[web] password_hash` | `hash-password` 결과 |
| `[web] admin_password_hash` | 직접 고치지 않는다. `set-admin-password.sh`로 넣는다(5.13). `[web]` 밖에 두면 서버가 시작하지 않는다 |
| `[hub] allow` | `["<SmartThings 허브 IP>"]`(5.2절에서 고정한 허브 주소 하나). [hub] allow에는 SmartThings 허브의 IP를 적는다(RPi 자신의 IP가 아님). 틀리면 허브 조회가 403으로 거부되고 연결 이상이 열린다 |
| `[hub] token` | 허브용 토큰. SmartThings 드라이버 설정 `hubToken`에도 같은 값 |
| `[camera] base_url` | `http://<공기계 주소>:8080` |
| `[camera] token` | 공기계용 토큰. 공기계 앱 설치 화면에도 같은 값 |
| `[tls] san_ips` | RPi 고정 주소 하나. 예: `["<RPi 주소>"]` |
| `[call] allow_s` | 통화 허용 시간(기본 60초). 보통 그대로 |
| `[audit] keep_days`, `max_mb` | 감사 로그 보관 일수(기본 90일)와 합계 상한(기본 60MB). 보통 그대로. 하루 상한은 `max_mb ÷ keep_days`(기본 약 680KB)이다. 옛 설정에 `max_mb = 20`이 적혀 있으면 하루 약 227KB라, 지우거나 60으로 바꾼다(켤 때 일반 로그에 경고가 남는다) |

- 토큰과 비밀번호 해시는 메시지, 문서, 사진으로 남기지 않는다

### 5.6 HTTPS 인증서 만들기

```powershell
sudo sh /opt/homecam/make-certs.sh init
```

- 마지막에 나오는 "CA 지문"을 종이 등에 적어 둔다. 스마트폰에 CA를 설치할 때 비교한다(6장)
- CA 개인키(`/etc/homecam/ca/ca.key`)는 RPi 밖으로 옮기지 않는다. SD카드를 백업할 때도 따로 잘 보관한다

### 5.7 서비스 시작과 확인

```powershell
sudo systemctl restart homecam
```

```powershell
systemctl status homecam --no-pager
```

```powershell
sudo journalctl --namespace=homecam -n 30 --no-pager
```

- 로그에 "홈캠 서버 <버전> (빌드 <설치한 날>)"과 "웹 HTTPS 포트 8443, 허브 HTTP 포트 8081"이 보이면 된다. "설정 오류"가 나오면 그 줄의 항목을 고친다
- "설정 점검: [hub] allow 에 RPi 자신의 주소" WARN이 나오면 `[hub] allow`를 허브 IP로 고친다
- PC에서 허브 경로가 막혀 있는지 확인한다(PC는 `hub.allow`에 없으므로 403이 정상)

```powershell
curl.exe -s -o NUL -w "%{http_code}" http://<RPi 주소>:8081/hub/status
```

- 로그는 메모리에만 있고 재부팅하면 사라진다(SD카드 쓰기 줄이기)

### 5.8 연결
- 공기계 앱: 설치 화면에 공기계용 토큰을 넣는다(`android-app/README.md`). 몇 초 뒤 웹 상단 "공기계"가 초록이 된다
- SmartThings 허브 드라이버: 기기 설정 `rpiAddress` = `<RPi 주소>:8081`, `hubToken` = 허브용 토큰(`edge-driver/README.md`)
- 가족 스마트폰: 6장대로 CA를 설치하고 `https://<RPi 주소>:8443` 을 홈 화면에 추가한다
- 끝난 뒤 확인
  - 웹 "상태" 탭: 공기계 "정상", 허브 마지막 조회가 몇 초 전, HTTPS 인증서 남은 기간, 맨 아래 "홈캠 <버전> · 빌드 <설치한 날>"
  - 공기계 앞에서 움직이면 SmartThings 기기의 움직임이 바뀐다
  - SmartThings에서 "영상통화 허용"을 켜고 1분 안에 웹에서 "영상통화"를 누르면 연결된다

### 5.9 고치거나 다시 설치할 때
- 코드만 바꿀 때: 5.4의 복사와 `install.sh`를 다시 한다. 설정과 인증서는 그대로 남는다
- 설정을 바꾼 뒤: `sudo systemctl restart homecam`
- 세 겹 제한(SEC-04): 앱 허용 목록(`hub.allow`) + systemd `IPAddressAllow`(집 대역) + ufw(집 대역에서만 8081·8443)

### 5.10 토큰 바꾸기(새었을 때, PRT-10)
- 비밀값 보관 규칙
  - 토큰과 웹 비밀번호 해시는 `/etc/homecam/config.toml`에만 둔다. 권한 600, 소유자 `homecam`(서비스 계정)
  - 서버 개인키 `server.key`도 600, 소유자 `homecam`. CA 개인키는 root 600(5.6)
  - 권한이 바뀌었으면 `install.sh`를 다시 돌리면 맞춰진다
- 토큰은 두 개이고 서로 따로 바꾼다. 새 값은 메시지, 문서, 사진으로 남기지 않는다
  - 허브용 토큰: RPi `[hub] token` = SmartThings 드라이버 `hubToken`
  - 공기계용 토큰: RPi `[camera] token` = 공기계 앱 설치 화면의 토큰

```mermaid
flowchart LR
  A["1. RPi: gen-token"] --> B["2. RPi 설정 파일에 넣기"]
  B --> C["3. 서비스 재시작"]
  C --> D["4. 허브 드라이버 hubToken"]
  C --> E["4. 공기계 앱 설치 화면"]
  D --> F["5. 확인"]
  E --> F
```

1. RPi에서 새 토큰을 만든다(바꿀 토큰마다 한 번)

```powershell
cd /opt/homecam && python3 -m homecam gen-token
```

2. 설정 파일의 `[hub] token` 또는 `[camera] token`을 새 값으로 바꾼다

```powershell
sudo nano /etc/homecam/config.toml
```

3. 서비스를 다시 시작한다. 이때부터 옛 토큰은 거절된다

```powershell
sudo systemctl restart homecam
```

4. 상대 쪽도 같은 값으로 바꾼다
   - 허브용: SmartThings 앱 → 홈캠 기기 → 설정 → 허브 토큰(`hubToken`). 드라이버는 다음 스위치 명령부터 새 값을 쓴다
   - 공기계용: 공기계 앱 설치 화면에서 토큰을 넣고 저장한다(`android-app/README.md`)
5. 확인
   - 허브용: SmartThings에서 "영상통화 허용"을 켠다. 웹 "상태" 탭의 "영상통화 허용"이 "켜짐"이면 된다. 안 바뀌면 허브 토큰이 서로 다르다
   - 공기계용: 몇 초 뒤 웹 상단 "공기계"가 초록, 상태 탭 연결이 "정상"이면 된다. "끊김"이 이어지면 공기계 토큰이 서로 다르다
   - 로그에 토큰 값은 나오지 않는다: `sudo journalctl --namespace=homecam -n 30 --no-pager`
- 3과 4 사이에는 바꾸는 쪽이 잠깐 끊긴다(허브 명령 거절, 또는 공기계 연결 끊김). 4를 마치면 저절로 돌아온다
- 웹 비밀번호를 바꿀 때: `set-web-password.sh`를 쓴다(5.14)

### 5.11 다른 서비스가 있는 RPi에 같이 올릴 때
- 예: 센서 수집기가 이미 도는 RPi. 5.1~5.3(OS, SSH)은 이미 되어 있으므로 건너뛴다
- 겹칠 수 있는 곳과 처리

| 겹치는 곳 | 처리 |
|---|---|
| 허브 HTTP 포트 8080(다른 서비스가 씀) | 홈캠 허브 포트를 8081로: 설치 때 `HOMECAM_HUB_PORT=8081`. 새로 만드는 설정 파일 `[server] port`와 ufw 규칙에 들어간다. 허브 드라이버 `rpiAddress`도 `<RPi 주소>:8081` |
| 웹 HTTPS 포트 8443 | 비어 있는지 먼저 확인한다(`sudo ss -ltnp`). 쓰이고 있으면 `[tls] port`와 `HOMECAM_WEB_PORT`를 같이 바꾼다 |
| journald | 홈캠은 전용 네임스페이스(`LogNamespace=homecam`)에 메모리로만 쓴다. 전역 설정(`journald.conf.d`)과 전역 journald 재시작은 하지 않으므로 다른 서비스의 로그 정책은 그대로다 |
| ufw | 이미 켜져 있으면 규칙만 더한다(`homecam-web`, `homecam-hub`). `ufw enable`, `reset`, `disable`, 기본 정책 변경은 하지 않는다. 기존 규칙(SSH 등)은 그대로 |
| 서비스·계정·폴더 이름 | `homecam.service`, 계정 `homecam`, `/opt/homecam`, `/etc/homecam`. 다른 서비스와 이름이 겹치는지 확인한다 |
| CPU·메모리 | 홈캠은 `MemoryMax=96M`. CPU 상한은 두지 않았다. 4.6절 부하 시험으로 다른 서비스가 밀리지 않는지 본다 |
| apt | `apt full-upgrade`는 하지 않는다(다른 서비스에 영향). `ufw`, `openssl`이 없을 때만 `apt install` |

- 설치 명령(5.4 대신)

```powershell
sudo HOMECAM_LAN=<집 대역 CIDR> HOMECAM_HUB_PORT=8081 sh ~/rpi-server/deploy/install.sh
```

- 설정 파일이 이미 있으면 `HOMECAM_HUB_PORT`가 `[server] port`를 바꾸지 않는다. 직접 `port = 8081`로 고친다. ufw 규칙은 설정 파일의 포트로 만들고, 설정이 8080이면 install.sh가 멈춘다(SECR-10)
- [hub] allow에는 SmartThings 허브의 IP를 적는다(RPi 자신의 IP가 아님). 틀리면 허브 조회가 403으로 거부되고 연결 이상이 열린다
- 확인: 로그에 "허브 HTTP 포트 8081", `sudo ss -ltnp`에 8080은 원래 서비스, 8081·8443은 `python3`

### 5.12 공기계 앱 업데이트 올리기(OTA)
- RPi가 새 APK를 공기계에 알리고, 사람이 공기계 화면에서 승인하면 보낸다. 웹 상태 탭의 "앱 업데이트"에서 진행을 본다(웹에는 버튼이 없다)

```mermaid
sequenceDiagram
  participant P as PM(이 PC)
  participant R as RPi 홈캠 서버
  participant C as 공기계 앱
  P->>R: scp APK, publish-apk.sh(app.apk + offer.json)
  R->>C: PUT /update/offer(버전, 크기, SHA-256)
  Note over C: 사람이 공기계에서 "업데이트" 누름
  C-->>R: 상태 update_state = requested
  R->>C: PUT /update/apk(X-Update-Sha256)
  Note over C: 크기·해시 확인, 설치 확인 창
```

- 올리기(버전은 앱 `versionName`과 같게)

```powershell
scp <APK 파일> <사용자>@<RPi 주소>:~/homecam-app.apk
```

```powershell
sudo sh /opt/homecam/publish-apk.sh ~/homecam-app.apk <버전 예: 0.4.0>
```

- 서버는 30초 안에 알아챈다(재시작 필요 없음). 저장 위치: `/var/lib/homecam/ota/`(app.apk, offer.json, homecam 계정만 읽음)
- 서버는 offer.json의 크기·SHA-256이 app.apk와 맞을 때만 제안한다. 공기계 앱 버전이 같거나 높으면 제안하지 않는다
- 공기계가 다시 연결될 때마다 제안을 다시 보낸다(앱이 다시 켜져 잊었을 수 있음). 보내기에 실패하면 30초 뒤, 사람이 다시 승인하면 다시 보낸다
- 멈추기: `sudo sh /opt/homecam/publish-apk.sh --remove`
- 로그: `sudo journalctl --namespace=homecam -f`에서 "앱 업데이트"
- 이 PC 시험: camsim은 `/update/offer`, `/update/apk`를 앱과 같은 규칙으로 받는다. 승인은 `POST /sim/update-approve`(X-Cam-Token)로 흉내 낸다

### 5.13 손님 모드(관리자 암호)
- 웹 비밀번호로 로그인하면 손님이다. 손님은 실시간 보기·소리·공기계 고르기·격자만 쓴다
- 녹화·영상통화·설정·상태는 관리자 암호를 넣어야 쓴다. 관리자는 30분 뒤 손님으로 돌아간다
  - 관리자 암호를 한 번이라도 틀리면 그 세션은 바로 로그아웃된다(다시 로그인부터)
  - 같은 주소에서 5번 틀리면 15분 잠기고, 다시 잠길 때마다 두 배(최대 하루). 잠긴 동안 손님 화면에 남은 시간이 보인다
- 관리자 암호 정하기·바꾸기(RPi에서, 사용자가 직접 입력)

```powershell
sudo sh /opt/homecam/set-admin-password.sh
```

  - 12자 이상, 웹 비밀번호와 달라야 한다. 설정 파일에는 해시만 들어간다
  - 바꾸면 모든 기기가 다시 로그인해야 한다
  - 바꾸기 전 설정은 `/root/homecam-config.admin.<시각>.bak`(권한 600)에 두고, 이 백업은 최근 2개만 남긴다
- 관리자 암호가 비어 있으면 모두 손님이고 관리자로 올릴 수 없다
  - 서버 시작 로그에 경고가 남고, 손님 화면에 위 명령이 보인다. 명령으로 암호를 넣으면 서비스가 다시 시작한다
- 배포 순서(옛 판에서 올릴 때)
  - 새 판 코드를 RPi에 복사한다(5.4)
  - 저장소 사본에서 `sudo sh deploy/set-admin-password.sh`로 암호를 먼저 넣는다
  - `install.sh`를 실행한다. 관리자 암호가 비어 있으면 `install.sh`가 안내를 내고 멈춘다

### 5.14 웹(손님) 암호 바꾸기
- 웹 로그인 암호(손님 암호)를 사용자가 RPi에서 직접 바꾼다. 웹 화면에는 바꾸는 기능이 없다

```powershell
sudo sh /opt/homecam/set-web-password.sh
```

- 새 암호를 두 번 넣는다(화면에 안 보임)
  - 10자 이상, 관리자 암호와 달라야 한다(0.3.17까지는 8자)
  - 이미 쓰고 있는 10자 미만 암호는 로그인·서버 시작에서 막지 않는다. 다음에 바꿀 때부터 10자 규칙이 적용된다
  - 설정 파일 `[web] password_hash`만 바뀐다. 해시는 화면에 나오지 않는다
- 홈캠만 다시 시작한다. 모든 기기가 로그아웃되므로 새 암호로 다시 로그인한다
- 다시 시작할 때 감사 로그에 `pw_changed`(`kind` = `web`, `how` = `changed`)가 남는다. 관리자 암호도 같다(`kind` = `admin`, `how` = `set`/`changed`/`cleared`)
  - 상태 폴더 `passwords.sha256`에 해시의 지문(sha256 앞 16자)만 두고 비교한다. 해시와 암호는 남기지 않는다
  - 설정 파일을 직접 고쳐 바꿔도 같게 남는다
  - 지문 파일이 없거나 깨졌으면(처음 시작, 누가 지움) 지금 값을 기준으로 잡고 `pw_baseline`(`why` = `missing`/`corrupt`)을 남긴다. 그 앞의 변경은 알 수 없다는 표시다
  - 지문 파일을 쓰지 못하면(디스크 가득·권한) 서비스 로그에 WARNING이 남는다. 이때는 다시 시작할 때마다 같은 `pw_changed`가 되풀이될 수 있다
- 바꾸기 전 설정은 `/root/homecam-config.web.<시각>.bak`(권한 600)에 두고, 이 백업은 최근 2개만 남긴다
  - 되돌리려면 그 파일을 `/etc/homecam/config.toml`로 복사하고(`root:homecam`, 0640) 홈캠을 다시 시작한다
- 저장소 사본에서는 `sudo sh deploy/set-web-password.sh`로 실행한다

### 5.15 SmartThings 앱 영상(RTSP, ST-04)
- SmartThings 앱 카메라 그룹에서 공기계 실시간 영상을 본다. 집 Wi-Fi 안에서만 된다
- RPi가 공기계 저화질 실시간 중계(웹 보기와 같은 것)에 붙어 RTSP로 낸다
  - 다시 인코딩하지 않는다. 공기계 연결은 웹 시청과 합쳐 카메라마다 하나다
  - 주소: `rtsp://homecam:<RTSP 암호>@<RPi 주소>:8554/<카메라 id>`(카메라 id는 `[[camera]] id`, 예 `cam1`)
  - 허브 드라이버는 `/hub/status`의 `rtsp`(`enabled`, `port`(꺼지면 0), 카메라별 `id`·`name`·`ok`)를 보고 카메라마다 자식 기기를 맞춘다
    - 카메라별 값(`rtsp.cams[]`). RTSP를 꺼도 목록과 아래 값은 늘 보낸다
      - `ok`: RTSP 영상을 낼 수 있는지. RTSP가 꺼지면 늘 false라 연결 판단에는 쓰지 않는다
      - `online`: 공기계 이벤트 연결. true(연결) / false(끊김) / null(서버가 막 켜져 아직 모름)
        - 판정은 `camera_ok`와 같다. 마지막 소식(5초마다 오는 heartbeat 포함) 뒤 `offline_after_s`(기본 15초)가 지나면 false
        - 실제로 끊긴 뒤 false가 되기까지 15~20초. heartbeat 두 번까지 빠져도 true로 남아, 잠깐 끊겼다 붙는 것으로는 바뀌지 않는다
        - 서버가 켜진 뒤 15초 안에 소식이 없으면 false. null로 계속 남지 않는다
        - 값이 바뀌면 긴 조회 tag가 바뀐다. 다른 공기계가 이미 끊겨 합친 `camera_ok`가 false 그대로여도 바뀐다
      - `battery`: 배터리 잔량 정수 0~100. `plugged`: 전원 연결 true/false
        - 둘 다 끊겼을 때(`online`이 true가 아닐 때), 앱이 모를 때(-1), 범위를 벗어날 때 null
        - 긴 조회 tag에 넣지 않는다. 다른 까닭으로 답할 때 최신 값이 같이 간다
    - `camera_ok`는 모든 공기계를 합친 값 그대로다. 한 대라도 끊기면 false, 모두 모를 때만 null
    - 주소의 경로는 드라이버가 `"/" + id`로 만든다. 응답에는 경로와 암호를 넣지 않는다
    - 카메라는 앞에서 8대까지, `name`은 64바이트까지(넘으면 잘라 보냄)
    - 드라이버는 처음 보는 `id`의 카메라 기기를 자동으로 만들고, 목록에서 빠져도 지우지 않는다(빈 주소만 냄)
  - 공기계 `id`(`[[camera]] id`)를 바꾸면 SmartThings는 다른 카메라로 본다. 카메라 기기가 새로 생기고 카메라 그룹을 다시 묶어야 한다
- 켜기: RTSP 전용 암호를 정한다(웹·관리자 암호와 다르게)

```powershell
sudo sh /opt/homecam/set-rtsp-password.sh
```

- 새 암호를 두 번 넣는다(화면에 안 보임)
  - 12~64자, 영문·숫자·`._~-`만(주소에 그대로 넣기 때문). 무작위 20자 이상을 권한다
  - 이 암호는 SmartThings 클라우드를 거친다(RISK-12). 웹·관리자 암호와 같으면 어느 쪽 스크립트에서든 거절한다
  - SmartThings 계정 구성이 바뀌면(장소 멤버가 빠지는 등) RTSP 암호도 바꾼다
  - 설정 파일 `[rtsp]`에 Digest 값(`digest_ha1`)과 해시(`password_hash`)만 들어가고 `enabled = true`가 된다
  - ufw에 RTSP 포트를 집 대역에서만 연다(규칙 이름 `homecam-rtsp`). 8080과 다른 규칙은 건드리지 않는다
  - 바꾸기 전 설정은 `/root/homecam-config.rtsp.<시각>.bak`(권한 600), 최근 2개만 남긴다
  - 같은 암호를 SmartThings 드라이버 설정에도 넣는다
- 설정 `[rtsp]`
  - `auth`: `digest`(기본). 앱이 Digest를 못 하면 `basic`(암호가 집 Wi-Fi에 평문으로 지나감)
  - `audio`: 소리 트랙(기본 끔). 소리 무음 공기계는 켜도 넣지 않는다
  - `allow`: 받을 주소(비면 사설 대역, 시작할 때 WARNING). 실기 시험에서 실제로 붙는 곳(허브 등)을 확인한 뒤 그 주소로 좁힌다
  - `max_sessions`(8), `max_per_cam`(4): 동시 시청 상한. 넘으면 `453`
- 동작
  - TCP(interleaved)만 받는다. UDP를 달라면 `461`
  - 공기계 영상이 8초 안에 없으면 `503`. 보는 중에 공기계가 끊기면 연결을 닫고, 앱이 다시 붙는다
  - 연결 뒤 10초 안에 인증하지 못하면 끊는다. 인증 뒤에는 60초 동안 요청이 없으면 끊는다(보는 중에는 쓰기가 10초 막힐 때 끊음)
  - 요청 줄·헤더 한 줄 1024바이트, 헤더 32개, 머리 8KB, 본문 1KB까지. 넘으면 오류로 답하고 끊는다
  - 동시 연결은 16개, 같은 주소에서 8개까지
  - 암호를 5번 틀리면 그 주소를 15분 잠그고, 다시 잠길 때마다 두 배(최대 24시간)
  - 감사 로그: `rtsp_start`·`rtsp_end`(카메라, 허브/그 밖, 시간, 보낸 양), `rtsp_denied`(`wrong`, `locked_ip`, `not_allowed`)
- 남은 위험: SmartThings 계정·클라우드가 뚫리고 동시에 집 안에 발판이 있으면 실시간 영상(저화질)이 보인다. 녹화와 설정에는 닿지 못한다
- 사생활 모드(SRV-09)는 아직 없다. 구현할 때 RTSP도 막고(`503`) 켜지는 순간 열린 연결을 끊는다(`RtspServer.blocked`, `close_all`)

## 6. 가족 Android 스마트폰에 CA 설치(한 번만)
- 왜: 브라우저는 HTTPS에서만 마이크를 허락한다. 양방향 영상통화에 필요하다(TBD-06)
- 순서
  1. 스마트폰을 집 Wi-Fi에 연결하고 Chrome에서 `https://<RPi 고정 IP>:8443` 을 연다(`http://<RPi 고정 IP>:8081` 으로 들어가도 이 주소로 넘어간다)
  2. "연결이 비공개로 설정되어 있지 않습니다"가 나오면 "고급" → "(안전하지 않음)으로 이동"을 누른다(처음 한 번만)
  3. 로그인 → "상태" 탭 → "HTTPS 인증서" 칸의 "CA 인증서 받기"를 누른다. `homecam-ca.crt`가 내려받아진다
  4. 같은 칸의 CA 지문이 RPi에서 `make-certs.sh` 가 보여 준 값과 같은지 본다. 다르면 설치하지 않는다
  5. 설정 → 보안 및 개인정보 보호 → 기타 보안 설정 → 기기에 저장된 인증서 설치(또는 "인증서 설치") → **CA 인증서**
     - 메뉴 이름은 제조사와 Android 버전에 따라 다르다. 설정 검색에서 "인증서"를 찾으면 빠르다
     - "CA 인증서를 설치하면…" 경고가 나오면 "그래도 설치"를 누른다
  6. `homecam-ca.crt`를 고르고, 화면 잠금(PIN 등)을 확인한다
  7. Chrome을 완전히 닫았다가 다시 열고 `https://<RPi 고정 IP>:8443` 에 들어가 경고 없이 열리는지 본다
- 확인: 설정 → 보안 → 신뢰할 수 있는 자격 증명 → "사용자" 탭에 "Homecam Local CA"(새로 만든 CA는 "Homecam Local CA 2026-12"처럼 만든 달이 붙음)가 있다
- 지우기: 같은 화면에서 그 CA → 삭제
- 주의
  - CA 인증서 파일은 공개해도 되는 것이다. CA 개인키(`/etc/homecam/ca/ca.key`)는 RPi 밖으로 옮기지 않는다
  - 새 스마트폰마다 같은 순서로 설치한다

## 7. HTTPS 인증서 기간과 갱신
| 항목 | 기간 | 갱신 |
|---|---|---|
| CA(`ca.crt`, `ca.key`) | 10년(3650일) | 만료 전에 CA를 새로 만들고 모든 스마트폰에 다시 설치 |
| 서버 인증서(`server.crt`, `server.key`) | 800일(Android Chrome 상한 825일보다 짧게) | `sudo sh /opt/homecam/make-certs.sh renew` → `sudo systemctl restart homecam`. 같은 CA라 스마트폰 재설치 없음 |

- 남은 기간은 웹 "상태" 탭에 나온다. 60일 아래면 "곧 만료"로 표시한다
- 확인 명령: `sudo sh /opt/homecam/make-certs.sh show`
- RPi 고정 IP가 바뀌면 `[tls] san_ips`를 고치고 `renew` 한다
- 공기계 ↔ RPi(`X-Cam-Token`)는 HTTP 그대로다(TECH.md SRV-T12)

## 8. CA 교체(이름 제약 넣기, SECR-04)
- 왜: 예전 CA에는 이름 제약이 없어, CA 키가 새면 가족 스마트폰에서 아무 사이트의 HTTPS나 위장할 수 있다. 새 CA는 집 대역 IP(와 정한 이름)에만 인증서를 낼 수 있다
- 언제: PM·사용자가 정한 때. RPi에서 sudo가 필요하고, 스마트폰마다 새 CA를 다시 설치해야 한다
- 교체 중에는 스마트폰 Chrome에 경고가 나온다(새 CA를 설치하기 전까지)

```mermaid
flowchart TD
  A["1 백업: /etc/homecam/ca, /etc/homecam/tls"] --> B["2 설정: [tls] ca_permitted(집 대역), 필요하면 VPN 대역·이름"]
  B --> C["3 install.sh 로 새 make-certs.sh 설치"]
  C --> D["4 make-certs.sh rotate-ca"]
  D --> E["5 systemctl restart homecam"]
  E --> F["6 스마트폰마다: 경고 넘기고 로그인, 새 CA 받기·지문 확인·설치, 옛 CA 삭제"]
  F --> G["7 확인 뒤 옛 CA 파일(.old-날짜) 지우기"]
  D -. 문제가 생기면 .-> R["되돌리기: 백업을 풀고 restart"]
```

- 순서(RPi)
  1. 백업: `sudo tar -C /etc/homecam -czf /root/homecam-certs-$(date +%F).tgz ca tls`
  2. 설정: `/etc/homecam/config.toml` 의 `[tls]` 에 `ca_permitted = ["<집 대역 CIDR>"]`
     - 나중에 VPN 으로 접속할 계획이면 VPN 대역도 같이 넣고, 이름으로 접속할 계획이면 `ca_permitted_names = ["<도메인>"]`
     - 넣지 않으면 `san_ips` 각 주소 하나만 허용(RPi 주소가 바뀌면 CA를 다시 바꿔야 함)
  3. 새 스크립트 설치: `sudo HOMECAM_LAN=<집 대역 CIDR> sh deploy/install.sh`(서비스도 다시 시작됨)
  4. 교체: `sudo sh /opt/homecam/make-certs.sh rotate-ca`
     - 예전 CA는 `ca.key.old-<날짜>`, `ca.crt.old-<날짜>` 로 남는다
     - 끝에 나오는 새 CA 지문을 적어 둔다. `CA 이름 제약: 있음` 이 보여야 한다
  5. 적용: `sudo systemctl restart homecam`
- 순서(스마트폰마다)
  1. Chrome 에서 홈캠 주소를 연다. 경고가 나오면 "고급" → "(안전하지 않음)으로 이동"
  2. 로그인 → 상태 탭 → "CA 인증서 받기". 화면의 CA 지문이 4에서 적은 값과 같은지 본다
  3. 6장 순서대로 새 CA를 설치한다
  4. 신뢰할 수 있는 자격 증명 → 사용자 탭에서 옛 "Homecam Local CA"(달이 붙지 않은 것)를 지운다
  5. Chrome 을 다시 열어 경고 없이 열리는지 본다
- 마무리: 모든 스마트폰을 마치면 `sudo rm /etc/homecam/ca/ca.key.old-* /etc/homecam/tls/ca.crt.old-*`
- 되돌리기(교체 뒤 문제가 생겼을 때)
  1. `sudo tar -C /etc/homecam -xzf /root/homecam-certs-<날짜>.tgz`
  2. `sudo systemctl restart homecam`
  3. 옛 CA를 지운 스마트폰은 옛 CA를 다시 설치해야 한다
- 확인: `sudo sh /opt/homecam/make-certs.sh show` 에 `CA 이름 제약: 있음`

## 9. 아직 안 된 것
- 음성만 듣기(WEB-06), 말 걸기(WEB-07), 감지 영역 편집, 썸네일 표시
- 영상통화는 실제 공기계 앱과 아직 맞춰 보지 않았다(시뮬레이터는 가짜 answer)
- 실제 Android 스마트폰에 CA를 설치해 보는 시험은 하지 않았다(이 PC에서는 머리 없는 Chrome으로 보안 출처와 마이크 허락을 확인)
- 실기기(RPi 3B, 공기계, Android 스마트폰) 시험은 하지 않았다
- RTSP(5.15)는 이 PC에서 ffmpeg·ffprobe로만 확인했다. SmartThings 앱 카메라 그룹, Digest 지원 여부, RPi 부하는 아직이다
