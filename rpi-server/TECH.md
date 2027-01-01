# RPi 서버 기술 선택과 이유

- 작성: RPi 서버 담당 세션, 2026-12-04 (PM 결정 반영: 실시간 시청은 fMP4만, 영상통화는 WebRTC 직접 연결, 통화 허용 1분, 웹 HTTPS)
- 기준: Raspberry Pi 3B(1GB RAM, 4코어 Cortex-A53), Raspberry Pi OS Lite, SD카드 쓰기 줄이기

## 1. 선택 요약
| ID | 항목 | 선택 | 대안과 버린 이유 |
|---|---|---|---|
| SRV-T1 | 서버 언어 | Python 3.11+ 표준 라이브러리만(`http.server`, `tomllib`, `hashlib.scrypt`) | Node.js·Go: 설치·빌드 부담. aiohttp·FastAPI: pip 설치와 메모리 증가. 수집기 서버와 같은 방식이라 운영 관례를 그대로 쓴다 |
| SRV-T2 | 실시간 영상 중계 | 공기계 `/live`의 fMP4를 RPi가 연결 하나로 받아 여러 브라우저에 나눠 보냄, 브라우저는 MSE 재생 | RPi에 미디어 서버 두기: 프로세스·UDP 포트가 늘고 공기계에 RTSP 송출이 필요해 접음(PM 결정). 사용자는 Android만이라 MSE로 충분 |
| SRV-T3 | 녹화 재생 중계 | 공기계 MP4를 Range 요청 그대로 흘려보냄(64KB씩, 저장 없음) | RPi 캐시: REC-07(저장 안 함)과 SD카드 수명에 어긋남 |
| SRV-T4 | 공기계 연결 | RPi가 항상 클라이언트. SSE(`/events/stream`)를 붙잡고 감지·상태·하트비트를 받음 | 공기계가 RPi로 POST: 공기계 앱에 클라이언트 기능이 따로 필요해 접음(안드로이드 담당 제안 채택) |
| SRV-T5 | 웹 화면 | 정적 HTML·CSS·JS 한 벌(빌드 도구 없음). 타임라인은 canvas | React 등: 빌드 체인이 생기고 RPi에서 이득 없음 |
| SRV-T6 | 로그인 | scrypt 비밀번호 해시 + 서명 쿠키(HttpOnly, SameSite=Strict), IP별 5회 실패 시 5분 잠금 | 세션 DB: 디스크 쓰기 생김 |
| SRV-T7 | 설정 파일 | TOML(`/etc/homecam/config.toml`, 소유자 `homecam` 0600. 토큰·비밀번호 해시가 여기만 있음, PRT-10) | 환경 변수나 별도 비밀 저장소: RPi 한 대에 과함 |
| SRV-T8 | 운영 | systemd 서비스 하나(homecam), `Restart=always`, `MemoryMax=96M`, 보안 제한 옵션 | — |
| SRV-T9 | 로그 | 홈캠 전용 journald 네임스페이스(`LogNamespace=homecam`, `journald@homecam.conf`: `Storage=volatile`, 16MB 한도). 허브 조회·접근 로그는 남기지 않음. 같은 RPi의 다른 서비스 로그·전역 journald 설정은 건드리지 않음 | 전역 journald 설정(`journald.conf.d`): 다른 서비스 로그까지 메모리로 바뀜. 파일 로그: SD카드 쓰기 |
| SRV-T10 | 영상통화 | 스마트폰 브라우저 ↔ 공기계 앱 WebRTC 직접 연결. RPi는 offer/answer를 HTTP 한 번으로 전달하고 로그인·출처·`call_enabled`만 확인(`android-app/IFC.md` IFV-01, 아래 3장) | RPi가 미디어 중계: CPU·메모리 부담. WebSocket 시그널링: trickle 없이 한 번 주고받으면 충분 |
| SRV-T11 | 영상통화 허용 시간 | 허브가 켜면 RPi가 60초(설정)를 재고 끝나면 스스로 끔. 남은 초를 허브·웹에 알림(3.1절) | 허브 드라이버가 시간을 잼: 허브와 RPi 시계가 어긋나고 기준값이 둘이 됨 |
| SRV-T12 | 웹 HTTPS | 자체 CA + 서버 인증서(EC P-256). 웹은 HTTPS 포트(8443), 허브 `/hub/`는 HTTP 포트(8080)만(PM 결정, 4장) | 한 포트에서 첫 바이트로 가르기: 처음 구현했으나 PM 결정으로 포트를 나눔(규칙이 단순). 443·80: root 권한 필요. 공개 인증서(Let's Encrypt): 집 안 IP에는 발급 안 됨. 역방향 프록시(nginx): 프로세스·메모리 추가 |

## 2. 실시간 영상 경로(기본, fMP4)

```mermaid
flowchart LR
  CAM["공기계 앱<br/>GET /live?q=lq<br/>fMP4 H.264+AAC, 0.5초 조각"] -- "HTTP 연결 1개" --> HC["홈캠 서버<br/>init + 마지막 키프레임 조각을<br/>메모리에 보관"]
  HC -- "GET /api/live (로그인 쿠키)" --> P1["스마트폰 1<br/>MSE"]
  HC -- "같은 조각을 나눠 보냄" --> P2["스마트폰 2<br/>MSE"]
```

- 영상을 변환하지 않고 받은 조각을 그대로 나눠 보낸다. 시청자가 늘어도 CPU 부담이 작다(VIEW-05).
- 로그인한 사람만 `/api/live`를 받는다(SEC-02). TCP 하나만 쓰므로 방화벽 열 포트가 웹 포트 하나다.
- 늦게 들어온 시청자는 init과 마지막 키프레임부터의 조각을 먼저 받아 바로 재생을 시작한다.
- 따라오지 못하는 시청자는 끊고, 브라우저가 3초 뒤 다시 붙는다.
- 브라우저는 재생 위치가 받은 끝보다 1.5초 넘게 뒤지면 끝 근처로 건너뛴다.

## 3. 영상통화 경로

```mermaid
flowchart LR
  P["스마트폰 브라우저"] -- "POST /api/call/offer<br/>로그인·출처·call_enabled 확인" --> R["RPi 홈캠 서버"]
  R -- "POST /call/offer (X-Cam-Token)" --> C["공기계 앱"]
  P <-. "WebRTC 영상·음성 양방향<br/>(집 안 직접 연결)" .-> C
```

- RPi는 미디어를 지나가게 하지 않는다. 메모리·CPU 부담이 시그널링 한 번뿐이다
- 웹 화면(WEB-03, `app-call.js`의 `call`)
  - 허용이 켜져 있을 때만 "영상통화" 버튼이 눌린다(2초마다 `/api/state`)
  - `getUserMedia`: 음성(에코 제거) + 앞 카메라 640x480. 카메라를 못 쓰면 음성만 보내고 영상은 받기만 한다(`recvonly`)
  - `RTCPeerConnection({iceServers: []})`: 집 안 host 후보만. ICE 를 다 모으거나 3초가 지나면 offer 를 보낸다
  - 연결 끊김: `disconnected` 8초 지속 또는 `failed`면 끝내고 안내. 페이지를 닫으면 `keepalive` 로 끊기를 보낸다
  - 통화 중에는 실시간 영상(MSE)을 멈춰 공기계·RPi 부담을 줄인다
- 공기계 쪽 형식은 `android-app/IFC.md`(IFV-01). RPi 쪽 확인 순서

| 단계 | RPi 확인 | 결과 |
|---|---|---|
| 출처 | `Origin`이 RPi 주소와 같은지 | 다르면 403 |
| 로그인 | 세션 쿠키 | 없으면 401 |
| 허용 | RPi의 `call_enabled`(기준값, REL-03) | 꺼져 있으면 403. 공기계로 보내지 않음 |
| 형식 | `sdp`가 문자열, 60KB 이하 | 아니면 400 |
| 공기계 응답 | 그대로 전달 | 403·409·400은 그대로(오류 코드는 `code`로), 5xx·연결 실패는 502 |

- 끊기(`/api/call/hangup`)는 허용이 꺼져 있어도 전달한다

### 3.1 영상통화 허용 시간(SRV-T11)
- 허브 스위치를 켜면(`POST /hub/call-enable {"enabled": true}`) 지금부터 `call.allow_s`(기본 60초) 동안만 새 통화를 받는다
- 켜진 동안 다시 켜기가 오면 시간을 새로 시작한다. 끄기는 바로 꺼짐
- 시간은 RPi가 잰다(monotonic 시계, REL-03). 0.5초마다 확인해 끝나면 `call_enabled = false`로 바꾸고 공기계에 `PUT /call-enable`
- `/hub/status`와 `/hub/call-enable` 응답에 `call_allow_remaining_s`(정수 초, 올림, 꺼져 있으면 0)
- 진행 중인 통화는 끊지 않는다(사용자 결정). 공기계도 새 통화만 막는다
- RPi가 다시 켜지면 꺼짐에서 시작한다. 디스크에 저장하지 않는다
- 공기계에 보내는 일은 스레드 하나가 차례로 하고, 보낼 때의 RPi 값을 읽는다. 켜기·끄기가 빨리 이어져도 순서가 뒤바뀌지 않는다
- 브라우저 마이크는 HTTPS에서만 쓸 수 있다. 그래서 웹을 HTTPS로 한다(4장)

## 4. 웹 HTTPS(SRV-T12, TBD-06 사용자 결정: 자체 인증서 설치)

```mermaid
flowchart LR
  P["가족 Android 스마트폰<br/>Chrome + 설치한 CA"] -- "HTTPS (TLS 1.2 이상)" --> S["홈캠 서버<br/>8443 HTTPS: 웹, /api/"]
  P2["8080 으로 온 웹 요청"] -- "308 → https://…:8443" --> P
  H["SmartThings 허브"] -- "HTTP /hub/* (허용 IP + 토큰)" --> S2["홈캠 서버<br/>8080 HTTP: /hub/ 만"]
  S -- "HTTP + X-Cam-Token" --> C["공기계 앱"]
```

- 인증서: `deploy/make-certs.sh`(openssl). 경로와 SAN(RPi 고정 IP)은 설정 `[tls]`에서 읽는다
  - CA: 10년, `basicConstraints CA:TRUE pathlen:0`, 개인키 `/etc/homecam/ca/ca.key`(root 600, 폴더 700). 서비스는 이 폴더를 못 본다(`InaccessiblePaths`)
  - 서버: 800일(Android Chrome 상한 825일 안쪽), `serverAuth`, SAN에 IP. 같은 CA로 `renew` 하면 스마트폰 재설치 없음
- 서버
  - 한 프로세스에 서버 둘: HTTPS `tls.port`(8443)와 HTTP `server.port`(8080). 상태와 공기계 연결은 같이 쓴다
  - TLS 핸드셰이크는 접속마다 만든 스레드에서 한다(10초 제한). 느린 상대가 다른 접속을 막지 않는다
  - HTTP 포트로 온 웹·API 요청은 같은 호스트의 HTTPS 포트로 308. 비밀번호가 HTTP 로 처리되지 않는다
  - `/hub/*`는 HTTP 포트에서만 받는다(HTTPS 포트는 404). 허브 드라이버(Lua)는 자체 CA 검증이 어렵고 확인된 적도 없어 HTTP 로 둔다(PM 결정). 집 안 + 허용 IP 세 겹(SEC-04) + `X-Hub-Token`(SEC-05)으로 보호한다
  - 쿠키는 HTTPS 접속일 때 `Secure`
  - CA 공개 인증서는 로그인 뒤 `GET /api/ca.crt`로 받는다. 상태 화면에 서버 인증서 남은 날과 CA 지문(SHA-256)을 보여 준다
  - 인증서를 바꾸면 서비스를 다시 시작한다(실행 중에는 다시 읽지 않음)
- 공기계 ↔ RPi 는 HTTP 로 둔다(의견)
  - 집 안 Wi-Fi(WPA2/3) 안의 두 기기 사이이고, 토큰은 헤더로만 보내며, 공기계 주소는 DHCP 예약으로 고정한다
  - TLS 를 넣으면 공기계 앱에 인증서 관리가 생기고, RPi 3B 에서 실시간 영상 중계 CPU 가 늘어난다
  - 남는 위험: 같은 Wi-Fi 에 들어온 기기가 토큰·영상을 엿볼 수 있다. 게스트 Wi-Fi 를 분리하는 것으로 줄인다
- 이 PC 확인
  - 자동 시험 6개(`tests/test_tls.py`)
  - CA 를 믿는 클라이언트로 루프백과 LAN IP 모두 TLS 1.3 접속, CA 없는 클라이언트는 거절
  - 실제 실행(`python -m homecam serve`): 8443 웹 200, 8080 웹은 8443 으로 308, 8080 `/hub/status` 200, 8443 `/hub/status` 404
  - 머리 없는 Chrome(임시 프로필, 개발 인증서 공개키만 신뢰, 가짜 마이크): HTTPS 에서 `isSecureContext = true`, `getUserMedia` 허락됨. 같은 LAN IP 의 HTTP 페이지에서는 `navigator.mediaDevices` 가 없음

## 5. 측정(이 PC, 시뮬레이터)
- 홈캠 서버 메모리: 실시간 중계 중 약 27MB(Windows 작업 집합). RPi 실측은 공기계 준비 뒤(RISK-04)
- 실시간: 두 시청자 동시 중계 시험 통과. 재생 위치가 받은 끝에서 약 0.44초 뒤
- 녹화 재생: 저화질 구간의 원하는 위치부터 재생, 고화질 이벤트 재생 확인

## 6. 영향을 주는 요구
- Python 3.11 이상 필요(`tomllib`). Raspberry Pi OS Bookworm(3.11) 이상이면 충족
- 사용자는 Android만(PM). Android Chrome은 MSE를 지원한다
- 양방향 통화에는 HTTPS가 필요하다(4장). 가족 스마트폰마다 CA를 한 번 설치한다(README 6장)
- RPi에 `openssl`이 필요하다(Raspberry Pi OS 기본 포함)

## 7. 요구사항과 설계 대응
| 요구 | 설계 |
|---|---|
| VIEW-03(실시간 지연 1~2초), VIEW-05(여러 명 시청) | SRV-T2 |
| VIEW-04(이벤트 고화질 재생), REC-07(RPi 저장 없음) | SRV-T3 |
| VIEW-08(양방향 영상통화, 허용 1분) | SRV-T10, SRV-T11 |
| REL-03(통화 허용 기준값은 RPi) | SRV-T11 |
| NOTI-02·NOTI-03(감지 유지, 공기계 연결 끊김) | SRV-T4 |
| SEC-02(로그인) | SRV-T6, SRV-T12 |
| TBD-06(웹 HTTPS, 마이크) | SRV-T12 |
| RISK-04(RPi 메모리) | SRV-T1, SRV-T8 |
| SD카드 쓰기 줄이기 | SRV-T9 |
