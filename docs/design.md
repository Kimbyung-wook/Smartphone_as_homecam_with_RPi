# 공기계 홈캠 설계 (d36)

- 작성일: 2026-12-04
- 기준 문서: `docs/requirements.md` v26
- 상태: 초안
  - 요구사항에 정해진 내용과 개발 세션이 알려 온 내용만 적었다.
  - 정해지지 않은 부분은 **미정**으로 두고 9장에 모았다.
  - 표기: **담당 결정** = 개발 담당 세션이 정해 구현한 것(PM 확인 전), **제안** = 담당 세션이 내놓은 안(PM 확인 대기). **개정 중** = 확정됐거나 제안된 내용이 바뀌는 중이라 기준이 없음. 확정되면 표기를 뺀다.
- 작성 규칙: 프로젝트 루트 `CLAUDE.md`의 "언어"와 "문서 작성"을 따른다.
  - 한국어로 쓴다. 코드 식별자, 명령어, 제품명만 원문으로 둔다.
- 변경 내역: `docs/changelog.md`
- 역할 분담(2026-12-04부터)
  | 역할 | 세션 | 폴더 | 설계 범위 |
  |---|---|---|---|
  | PM | [PM] 공기계 홈캠 개발 | — | 결정, 일정 |
  | RPi 서버 | [개발] 홈캠 RPi 서버 구현 | `rpi-server/` | SRV, IFC·IFH·IFW의 RPi 쪽 |
  | 안드로이드 앱 | 홈캠 공기계 안드로이드 앱 구현 | `android-app/` | CAM, IFC·IFV의 공기계 쪽 |
  | Edge 드라이버 | 홈캠 SmartThings Edge 드라이버 구현 | `edge-driver/` | DRV, IFH의 허브 쪽 |
  | 문서 | 홈캠 문서 담당 | `docs/` | 문서 전체 |
  - 동시 인코딩 시험 앱은 `prototypes/dual-encode-test/`에 있다.
- 개발 단계(날짜 미정)
  | 단계 | 내용 | 상태 |
  |---|---|---|
  | 1 | RPi 서버(시뮬레이터 기반 PC 개발), 안드로이드 앱(빌드와 단위 시험), Edge 드라이버(코드와 프로필) | 진행 중 |
  | 2 | IFC 확정. RPi 담당과 안드로이드 담당이 맞춘 뒤 PM이 확인 | 대기 |
  | 3 | 공기계 실기기 시험(RISK-01) | 공기계 준비 뒤 |
  | 4 | RPi 실기 배포와 허브 드라이버 설치. 설치 전에 PC의 CLI 로그인 확인(RISK-02) | 사용자 확인 뒤 |

## 0. 용어와 식별자

### 0.1 용어
| 용어 | 뜻 |
|---|---|
| 공기계 | 카메라로 쓰는, 사용하지 않는 휴대폰 |
| 스마트폰 | 사용자가 들고 다니는 휴대전화. 웹 화면으로 영상을 보는 쪽 |
| RPi | 집 안 서버(Raspberry Pi 3B) |
| 허브 | SmartThings 허브(Aeotec Smart Home Hub v3) |
| 드라이버 | 허브에서 돌아가는 홈캠 전용 Edge 드라이버 |
| 저화질 녹화 | 항상 켜져 있는 연속 녹화 |
| 고화질 녹화 | 이벤트가 있을 때만 남기는 녹화 |
| 이벤트 | 움직임 또는 소리가 감지된 구간 |

### 0.2 설계 식별자
| 접두어 | 대상 | 장 |
|---|---|---|
| ARC | 전체 구성과 구성품 | 1 |
| CAM | 공기계 앱 | 2.1 |
| SRV | RPi 서버 | 2.2 |
| DRV | 허브 Edge 드라이버 | 2.3 |
| WEB | 스마트폰 웹 화면 | 2.4 |
| IFC / IFH / IFW / IFV | 인터페이스: 공기계↔RPi / RPi↔허브 / 스마트폰↔RPi / 영상통화 | 3 |
| FLOW | 데이터 흐름 | 4 |
| STO | 저장 구조와 보관 | 5 |
| PRT | 보안(보호) 설계 | 6 |
| OPS | 운영과 신뢰성 | 7 |
| TBD | 미정 항목 | 9 |

- 요구사항 ID(CAP, REC, VIEW 등)와 겹치지 않게 접두어를 따로 쓴다.
- 요구사항과 설계의 대응은 11장(맨 아래)에 모았다.

## 1. 전체 아키텍처

### 1.1 구성도

```mermaid
flowchart LR
  subgraph HOME["집 안 네트워크 (ipTIME 공유기)"]
    direction LR
    CAM["공기계<br/>Galaxy S20 Ultra<br/>홈캠 앱(직접 개발)"]
    RPI["RPi<br/>Raspberry Pi 3B<br/>홈캠 서버"]
    HUB["허브<br/>Aeotec Smart Home Hub v3<br/>홈캠 Edge 드라이버"]
    PHONE["스마트폰<br/>웹 브라우저"]
  end
  CLOUD["SmartThings 클라우드·앱<br/>루틴, 알림, 스위치"]
  PC["설치용 PC<br/>SmartThings CLI<br/>(드라이버 설치 때만)"]
  OUT["집 밖 스마트폰<br/>(보류)"]

  CAM <-->|"IFC: 실시간 영상, 감지 결과,<br/>녹화 구간, 상태, 설정"| RPI
  HUB -->|"IFH: 상태 조회,<br/>통화 허용 명령"| RPI
  PHONE -->|"IFW: 웹 화면"| RPI
  PHONE <-.->|"IFV: WebRTC 영상통화<br/>(집 안 직접 연결)"| CAM
  HUB <--> CLOUD
  PC -.->|"설치"| HUB
  OUT -.->|"집 밖 접속: 보류<br/>(VPN 전용 예정)"| RPI
```

- 모든 영상과 녹화는 집 안 네트워크 안에만 있다. SmartThings에는 상태값만 간다(SEC-03).
- 공기계는 허브나 SmartThings 클라우드와 직접 통신하지 않는다. RPi가 혼자 중계한다(ST-06).
- 포트포워딩, 외부 웹훅은 없다(SEC-06). 집 밖 접속은 보류(VIEW-02).

### 1.2 구성품(하드웨어)
| ID | 구성품 | 제품 이름 | 간단한 설명(역할) |
|---|---|---|---|
| ARC-01 | 공기계 | Samsung Galaxy S20 Ultra, Android 13 | 직접 개발한 앱으로 촬영, 두 화질 동시 인코딩, 감지, 녹화 저장(기본 64GB), WebRTC 영상통화 |
| ARC-02 | 집 안 서버(RPi) | Raspberry Pi 3B(1GB RAM, 64GB SD카드), Raspberry Pi OS Lite | 웹 화면과 타임라인, 영상 중계, 이벤트 판정, 허브 중계. 녹화는 저장하지 않음. 전원 5V 2.4A 이상 |
| ARC-03 | SmartThings 허브 | Aeotec Smart Home Hub v3 | 홈캠 전용 Edge 드라이버로 감지 센서(움직임, 소리)와 영상통화 허용 스위치, 연결 이상 센서를 제공 |
| ARC-04 | SmartThings 앱·클라우드 | Samsung SmartThings | 알림, 루틴, "영상통화 허용" 스위치 조작 |
| ARC-05 | 스마트폰 | Android 휴대전화(Chrome 브라우저) | 브라우저로 RPi 웹 화면 접속(실시간 영상, 타임라인, 설정), WebRTC 영상통화. 별도 앱 없음 |
| ARC-06 | 공유기(집 안 네트워크) | ipTIME(모델명 미정) | 집 안 네트워크. 허브와 RPi의 IP 고정(DHCP 예약) |
| ARC-07 | 수면등 | 미정 | 어두운 곳 촬영용 |
| ARC-08 | 설치용 PC | Windows PC, SmartThings CLI | Edge 드라이버를 설치할 때만 사용. 운영 중에는 쓰지 않음 |

- 제품 이름은 이 장에만 둔다. 요구사항(예: CAP-01)에는 제품 이름을 쓰지 않는다.
- 각 구성품과 요구사항의 대응은 11장에 있다.

### 1.3 소프트웨어
| ID | 소프트웨어 | 실행 위치 | 형태 | 간단 설명 |
|---|---|---|---|---|
| ARC-11 | 홈캠 앱 | 공기계 | 직접 개발한 Android 앱(Kotlin), WebRTC 라이브러리 stream-webrtc-android 1.3.10. APK 약 15MB(WebRTC 약 11.5MB) | 2.1절. 구현: `android-app/`, 시험 앱: `prototypes/dual-encode-test/` |
| ARC-12 | 홈캠 서버 | RPi | Python 3.11+ 표준 라이브러리만, systemd 서비스 `homecam` | 2.2절. 구현: `rpi-server/` |
| ARC-15 | 실시간 영상 중계 | RPi | 홈캠 서버 안의 fMP4 중계(`homecam/live.py`) | 공기계 fMP4를 하나 받아 여러 스마트폰 브라우저(MSE)에 나눠 보냄 |
| ARC-13 | 홈캠 Edge 드라이버 | 허브 | SmartThings Edge 드라이버(Lua), 이름 `Homecam RPi` | 2.3절. 수집기 드라이버를 뼈대로 따로 만듦. 구현: `edge-driver/` |
| ARC-14 | 웹 화면 | 스마트폰 브라우저 | RPi가 제공하는 웹 페이지 | 2.4절 |

## 2. 구성 요소별 역할

### 2.1 공기계 앱 (CAM)
| ID | 역할 | 내용 | 관련 요구사항 |
|---|---|---|---|
| CAM-01 | 촬영 | 고정 카메라로 영상과 음성을 항상 수집 | CAP-01, CAP-02 |
| CAM-02 | 감지 | 움직임·소리 감지, 민감도·감지 영역 적용 | CAP-03, CAP-04, CAP-05 |
| CAM-03 | 동시 인코딩 | 저화질과 고화질을 동시에 인코딩. 둘 다 음성 포함 | REC-01, REC-02, REC-03 |
| CAM-04 | 이벤트 녹화 | 감지 몇 초 전부터 고화질 저장(사전 버퍼) | REC-04 |
| CAM-05 | 저장 | 두 화질을 내부 저장소에 따로 저장, 보관 한도 관리(5장) | REC-06, REC-08 |
| CAM-06 | 제공 | 실시간 영상·음성, 녹화 목록, 녹화 구간을 RPi에 제공 | REC-07, VIEW-01 |
| CAM-07 | 영상통화 | 앱 내장 WebRTC, 양방향 대화(스마트폰 목소리가 공기계 스피커로). 통화 음성(Opus)은 WebRTC 라이브러리가 처리. 통화 중에도 녹화·감지 유지. 허용 상태일 때만 새 통화 수신. 진행 중 통화는 허용이 꺼져도 유지 | VIEW-08, VIEW-07 |
| CAM-08 | 동작 유지 | 재부팅 후 자동 시작, 절전에 꺼지지 않음, 충전 제한·과열 관리 | REL-01, REL-02, HW-01 |

**CAM-03 인코딩 설정** (PM 승인. 최종 수치는 RISK-01 실기 시험 뒤 확정, 설정으로 변경 가능)
| 항목 | 고화질 | 저화질 |
|---|---|---|
| 해상도 | 1080p | 480p(848x480 우선. 지원하지 않으면 854x480, 720x480, 640x360 순) |
| 코덱·비트레이트 | H.264 4Mbps | H.264 0.5Mbps |
| 프레임 | 30fps | 30fps |
| 키프레임 간격 | 1초(CAM-04 사전 버퍼 대비) | 1초 |

- H.264 B프레임 없음. 저화질(녹화+실시간)은 Constrained Baseline 우선, 고화질(녹화 전용)은 High 우선
- 음성: AAC-LC 48kHz 모노 96kbps. 한 번만 인코딩해 두 파일에 함께 넣는다.
- 구조: Camera2 세션 하나에 인코더 Surface 두 개를 연결한다.
- 동작 유지: 포그라운드 서비스(camera, microphone 유형)와 부분 웨이크락. 화면이 꺼져도 동작한다.
- 대상 OS: targetSdk 33, minSdk 29, compileSdk 37.
- 빌드 도구: Android Studio 내장 JDK 25, AGP 9.5.3(Kotlin 내장), Gradle 9.9.3(래퍼 포함). 빌드 성공(디버그 APK).
- 합격 기준: 8.1절 RT-01, RT-02(PM 1차 승인)
- 결과물: `stats.csv`(10초 간격), `hq.mp4`, `lq.mp4`
- 시험 결과: 아직 없음. 공기계가 준비될 때까지 사용자가 미뤘다.

**1차 구현** (`android-app/`, 자세한 내용은 `android-app/README.md`)
- 상태: 디버그 APK 빌드 성공, 단위 시험 34개 통과. 실기기 시험과 RPi 연동은 아직 없음
- 주요 파일: `CamService.kt`(본체), `media/`(카메라·인코더·MP4·실시간), `core/`(녹화·감지·보관·fMP4), `http/`(IFC 서버), `call/CallManager.kt`(WebRTC)
- PM 확정
  - CAM-03: 고화질도 항상 인코딩해 메모리 사전 버퍼에 두고, 이벤트 때만 파일로 남긴다. 컨테이너는 MP4. 최종 수치는 RISK-01 실기 시험 뒤 확정
  - CAM-04: 사전 버퍼 5초. 마지막 감지 뒤 10초 더 녹화. 숫자는 설정으로 변경 가능
  - CAM-05: 저화질은 60초 파일(키프레임에서 자름). 고화질은 이벤트 1개 = 파일 1개(최대 10분). 폴더·이름은 STO-05
  - CAM-02 소리 감지(1차): 음량 기준(RMS -35dBFS가 0.5초 이상). 울음 분류는 하지 않음. 기준값은 설정으로 변경 가능(CAP-05)
  - CAM-08 자동 시작: 부팅 알림을 받으면 화면을 띄우고, 화면이 서비스를 시작한다. "다른 앱 위에 표시" 권한이 필요하다(Android 11부터 백그라운드에서 시작한 서비스는 카메라를 쓸 수 없음). 재부팅 시험은 RISK-01과 함께
  - 고화질 녹화 시작·종료는 공기계가 정한다(SRV-04)
- 담당 결정
  - CAM-02 움직임 감지: 분석용 YUV 640x480을 10fps로 분석. 8x6 감지 영역 격자. 조명 변화는 무시
  - CAM-08 과열: thermal_status 3 이상이 30초 이어지면 고화질 인코더를 끄고, 1 이하가 5분 이어지면 다시 켬
  - CAM-07 통화 카메라: 분석용 출력(YUV 640x480)을 움직임 감지와 통화 영상(15fps)이 함께 쓴다. 통화 때 카메라 세션을 다시 만들지 않는다
  - CAM-07 통화 마이크: 마이크는 한 곳만 연다
    - 평소: 앱이 연 마이크(CAMCORDER)
    - 통화 중: WebRTC가 연 마이크(VOICE_COMMUNICATION)의 PCM을 받아 녹화 AAC와 소리 감지에 넣는다
    - 넘겨받는 틈은 무음으로 채우고 시각을 다시 맞춘다
  - CAM-07 통화 소리: 통화 모드, 내장 스피커 최대 음량. 에코는 하드웨어 에코 제거를 쓰고, 없으면 WebRTC 소프트웨어 에코 제거. 잡음 억제는 끈다

### 2.2 RPi 서버 (SRV)
| ID | 역할 | 내용 | 관련 요구사항 |
|---|---|---|---|
| SRV-01 | 웹 화면 | 스마트폰용 웹 화면 제공. IP 주소로 접속 | CFG-01~04, VIEW-04 |
| SRV-02 | 로그인 | 웹 화면과 영상 주소에 로그인 | SEC-02 |
| SRV-03 | 중계 | 실시간 영상·음성과 녹화 구간을 공기계에서 가져와 스마트폰으로 중계. 녹화는 저장하지 않음 | REC-07, VIEW-01, VIEW-05 |
| SRV-04 | 감지 상태 | 공기계 감지 결과로 motion/sound 상태, 카운터, 최소 유지 시간을 메모리에 유지 | ST-10, REL-05 |
| SRV-05 | 허브 응답 | `/hub/` 경로로 드라이버의 조회·쓰기에 응답(IFH) | ST-01, ST-05 |
| SRV-06 | 통화 허용 상태 | 영상통화 허용 여부의 기준값을 가지고 공기계에 전달 | REL-03, VIEW-08 |
| SRV-07 | 연결 감시 | 공기계 연결 상태를 `camera_ok`로 제공 | NOTI-03 |
| SRV-08 | 동작 유지 | systemd 자동 시작, 전원 5V 2.4A 이상, 전압 부족 점검 | REL-01, HW-05 |

- SD카드(64GB)에는 녹화를 두지 않는다. 운영체제, 서버 프로그램, 설정, 로그만 둔다(HW-02).

**구현** (`rpi-server/`, 자세한 내용은 `rpi-server/README.md`, `rpi-server/TECH.md`)
- PM 확정
  - 언어: Python 3.11+ 표준 라이브러리만(추가 패키지 없음)
  - SRV-04: RPi는 감지 상태만 유지한다. 고화질 녹화 시작은 공기계가 정한다(RPi가 꺼져 있어도 녹화됨)
  - 설정의 기준 위치는 공기계다. RPi는 웹 화면에서 읽고 쓰는 중계만 한다
  - SRV-06: RPi 재시작 시 `call_enabled` 초기값은 항상 꺼짐
  - SRV-06 허용 시간: 켜기 명령을 받으면 허용 시간(설정 `call.allow_s`, 기본 60초, 10~3600)을 새로 시작한다. 끝나면 `call_enabled`를 false로 바꾼다. 남은 시간은 `call_allow_remaining_s`로 제공한다. 기준 시계는 RPi다
  - SRV-07: 하트비트나 감지 보고가 15초 안에 없으면 `camera_ok` = false. RPi가 켜진 직후 15초는 null
  - SRV-03 실시간 중계: 공기계 fMP4(H.264+AAC)를 HTTP로 하나 받아 여러 스마트폰에 나눠 보내고, 브라우저는 MSE로 재생한다. 조각 0.5초 이하, 지연 목표 1~2초(VIEW-03)
  - 영상통화: RPi는 시그널링 중계, 로그인 확인, `call_enabled` 확인만 한다. 미디어는 스마트폰과 공기계가 직접 주고받는다
- IFC 클라이언트(3.1절 합의안 기준): RPi가 공기계 `/events/stream`(SSE)에 붙는다. 공기계 주소는 설정 `camera.base_url`(DHCP 예약 고정)
- 담당 결정
  - SRV-03 녹화 재생 중계: 공기계 MP4를 Range 요청 그대로 전달. RPi에 저장하지 않음
  - SRV-02 로그인: 비밀번호 하나, scrypt 해시, 서명 쿠키(HttpOnly, SameSite=Strict, HTTPS 접속이면 Secure), IP별 5회 실패 시 5분 잠금. 웹은 HTTPS(PRT-11)
  - 로그: journald 메모리 저장(16MB). 허브 조회·접근 로그는 남기지 않음
- 시험
  - 자동 시험 21개 통과(감지 유지·카운터, 짧은 감지 보존, 허브 IP·토큰, 공기계 인증, 로그인, 타임라인·설정 중계, 새 IFC)
  - PC에서 공기계 시뮬레이터(`sim/camsim.py`)로 웹 화면(로그인, 타임라인, 이벤트 목록, 설정, 상태) 동작 확인
  - 이 PC에서 시뮬레이터로 실시간 지연 약 1초, 저화질·고화질 녹화 재생 확인, 서버 메모리 약 27MB. RPi 실기 측정은 아직 없음(RISK-04)
  - 기술 선택과 이유: `rpi-server/TECH.md`(SRV-T1~T12. SRV-T10 = 영상통화는 시그널링만 전달, SRV-T11 = 영상통화 허용 시간은 RPi가 잼, SRV-T12 = 웹 HTTPS)

**미정**
- 동시 처리 부하(RISK-04) → 시제품에서 측정

### 2.3 허브 Edge 드라이버 (DRV)
| ID | 항목 | 내용 | 관련 요구사항 |
|---|---|---|---|
| DRV-01 | 분리·채널 | 수집기 드라이버와 따로 만들고 같은 채널에 올림. 커스텀 capability, CPU·수집 항목은 가져오지 않음 | ST-07 |
| DRV-02 | 식별 | `packageKey` `homecam-rpi-hub`, 프로필 `homecam.v1`, 드라이버 이름 `Homecam RPi`. `device_network_id`는 홈캠 전용 고정값(코드 상수). 탐색 없이 기기 1개 생성 | ST-07 |
| DRV-03 | 기기 프로필 | `motionSensor`, `soundSensor`, `switch`(영상통화 허용), `contactSensor`(연결 이상), `refresh`. 모두 표준 capability | ST-01, ST-05, NOTI-03 |
| DRV-04 | 설정 | `rpiAddress`(허브용 HTTP 주소 IP:8080. 웹 HTTPS 포트 8443 아님. 기본 빈 값), `pollSeconds`(정수 3~600, 기본 5), `hubToken`(password 형식으로 가림 표시) | ST-08, SEC-05 |
| DRV-05 | 조회 | `pollSeconds`마다 `GET /hub/status`. 값이 바뀌거나 카운터가 오를 때만 이벤트 발생 | ST-08, ST-10, NOTI-02 |
| DRV-06 | 스위치 동기화 | 조회할 때마다 `call_enabled`에 스위치 상태를 맞춤. 시각은 비교하지 않음(허용 시간이 끝나 꺼지는 것도 이 동기화로 반영). 허브 재시작 중 만료되었으면 첫 조회에서 off로 맞춤 | REL-03, ST-05 |
| DRV-07 | 스위치 명령 | on/off 명령 시 `POST /hub/call-enable`(5초 timeout). 1회 재시도 후에도 실패하면 이전 상태로 되돌림. 켜기 성공 뒤 만료 타이머: 응답의 남은 시간 + 1초에 한 번 더 조회(표시용, 기준은 RPi 값). 남은 시간이 없으면 60초로 가정, 예정과 2초 넘게 다르면 다시 잡음. 끄기·꺼짐 확인·기기 삭제 때 취소 | ST-05, REL-04 |
| DRV-08 | 연결 이상 | 3회 연속 조회 실패 시 `contactSensor`를 열림으로. `camera_ok: false`도 열림 | NOTI-03 |
| DRV-09 | 설치 | PC에서 SmartThings CLI로만 설치 | ST-09, RISK-02 |

**구현 세부** (`edge-driver/`, 자세한 동작은 `edge-driver/README.md`)
- DRV-04
  - `rpiAddress`가 빈 값이면 조회하지 않고, 연결 이상으로도 바꾸지 않는다.
- DRV-05 조회
  - 실패 기준: 연결 실패·timeout(5초), HTTP 200 아님, JSON 아님, `ok`가 true 아님
  - seq가 오르면 상태가 같아도 감지 이벤트를 `state_change`로 다시 보낸다.
  - seq가 올랐는데 이미 inactive면 active를 보내고 바로 inactive를 보낸다(조회 주기가 최소 유지 시간보다 길 때).
  - seq가 줄면 RPi 재시작으로 보고 기준만 새로 잡는다(이벤트 없음).
  - 보낸 값과 seq는 persist로 저장한다.
  - 새로고침(`refresh`)은 비교 없이 모두 다시 보낸다. 실패해도 연속 실패 횟수에 넣지 않는다.
- DRV-06 스위치 동기화
  - 스위치 명령을 처리하는 중이거나 조회 도중 명령이 끝났으면, 그 조회로는 스위치를 맞추지 않는다.
- DRV-07 스위치 명령
  - 재시도는 1초 뒤에 한다.
  - 주소·토큰이 없거나 앞 명령을 처리하는 중이면 요청 없이 바로 이전 상태로 되돌린다.
  - HTTP 200이어도 응답에 boolean `enabled`가 없으면 실패로 본다.
  - 401/403이면 로그에 "토큰 확인"을 남긴다.
- DRV-08
  - `camera_ok: false`도 열림으로 한다(PM 확정). 코드 상수 `CAMERA_FAIL_OPENS_CONTACT`로 끌 수 있다.
  - `camera_ok`가 null이면 contactSensor를 바꾸지 않는다.
- RPi 재시작 처리
  - seq가 줄면 기준만 새로 잡는다(DRV-05).
  - 스위치는 `call_enabled`(재시작 뒤 꺼짐, SRV-06)에 맞춘다(DRV-06).
- 시험: 스텁 시험 59개(재시작 시나리오, 만료 타이머, 버전 표기 포함), RPi 서버 연동 시험 18개 모두 통과(IFH-05, 포트를 나눈 HTTPS RPi에서도 통과)
- DRV-09 설치
  - 허브가 이미 수집기 채널에 등록돼 있으면 enroll 없이 assign과 install만 한다.
  - 설치 PC의 CLI(3.0.0)는 토큰 갱신이 401로 실패해 재로그인이 필요하다(RISK-02).

**미정**
- RPi가 허브로 바로 보내는 방식으로 바꿀지 → RISK-03. 먼저 조회 방식으로 확인한다.
- Lua POST 동작 → RISK-05. 첫 시제품에서 logcat으로 확인한다.
- `device:offline()` 사용 여부 → RISK-06. 지금은 contactSensor로 대체한다.

### 2.4 스마트폰 웹 화면 (WEB)
| ID | 화면 | 내용 | 관련 요구사항 |
|---|---|---|---|
| WEB-01 | 실시간 | 영상과 음성, 지연 1~2초 이내 목표, 여러 사람 동시 시청 | VIEW-01, VIEW-03, VIEW-05 |
| WEB-02 | 타임라인 | 저화질 타임라인 빠른 스크롤. 이벤트는 꺾쇠로 표시, 누르면 고화질 재생. 두 화질을 합치지 않음 | VIEW-04 |
| WEB-03 | 영상통화 | 앱 내장 WebRTC로 공기계와 통화. 화면 위쪽에 "통화 허용 N초" 표시. 허용 켜고 끄기는 SmartThings에서만 | VIEW-08 |
| WEB-04 | 설정 | 화질, 감지(민감도·영역), 보관 용량. IFC-07 필드(평평한 구조)를 쓰고 바뀐 필드만 보냄 | CFG-02, CAP-05, REC-08 |
| WEB-05 | 상태 | 연결, 공기계 온도, 공기계 남은 공간, 화질별 사용량, 통화 허용 남은 시간, 공기계 앱과 RPi 서버의 버전·빌드 일자(OPS-08) | CFG-03, CFG-05 |
| WEB-06 | 음성만 듣기 | 음성만 계속 재생 | VIEW-06(옵션) |
| WEB-07 | 말 걸기 | 양방향 음성. 통화 중에는 WEB-03(영상통화)으로 충족 | VIEW-07(옵션) |

- 공통: 스마트폰 화면 크기에 맞춘다(CFG-04). 로그인이 필요하다(SEC-02).
- WEB-01 화질: 실시간 시청은 기본 저화질이고, "고화질로 보기"로 고화질로 바꿀 수 있다(PM 확정, RPi·앱 구현, PC에서 확인). 고화질 실시간의 Wi-Fi·RPi 부하는 실기 시험 항목(RISK-04)
- WEB-03 영상통화 화면(RPi 담당 구현, PC의 Chrome에서 양방향 통화 확인)
  - 보기 탭의 "영상통화" 버튼. 허용이 켜져 있을 때만 눌리고 남은 초를 보여 준다
  - 전체 화면: 공기계 영상, 내 앞 카메라 미리보기, 통화 시간, 마이크 끄기, 카메라 끄기, 끊기. 스마트폰 카메라가 없으면 음성만 보낸다
  - 통화 중에는 실시간 영상(MSE)을 멈추고, 끊으면 다시 붙는다. 페이지를 닫으면 끊기를 보낸다
  - 연결: `RTCPeerConnection`, STUN·TURN 없음(집 안). ICE 후보를 다 모으거나 3초가 지나면 offer를 보낸다(IFW-05). 연결 끊김이 8초 이어지거나 실패하면 통화를 끝낸다
  - 오류 안내: 403 허용 꺼짐, 409 통화 중, 502 공기계 무응답, 마이크 권한 거부, HTTP로 접속했으면 HTTPS 필요(PRT-11)
  - 근거: `rpi-server/TECH.md` 3장, `rpi-server/README.md` 4.3·4.5절
- 미정: 그 밖의 화면 구성 세부, 통화 밖 말 걸기 필요 여부(TBD-15)

## 3. 인터페이스

### 3.1 공기계 ↔ RPi (IFC)
- 상태: **PM 확정.** RPi 담당과 안드로이드 담당이 합의했고, 공기계 앱과 RPi 서버에 구현됐다.
  - 실시간 방식(IFC-01)은 PM이 fMP4+MSE로 확정했다.
  - 기준 문서: `android-app/IFC.md` 하나. 안드로이드 담당이 관리한다. 아래는 요약이다.
  - 바꿀 때는 RPi 담당과 합의한 뒤 안드로이드 담당이 고친다.
    - 공기계 쪽 경로는 `/v1`이 없는 형태다(예: `PUT /call-enable`).
    - 오류 코드 표, 설정 필드 전체 표(기본값·범위), 다시 연결하는 흐름(시퀀스 다이어그램)은 원문에 있다.

```mermaid
flowchart LR
  subgraph CAM["공기계 앱 (HTTP 서버만)"]
    S["IFC 서버"]
  end
  subgraph RPI["RPi 홈캠 서버 (항상 클라이언트)"]
    C["IFC 클라이언트"]
  end
  C -- "GET /events/stream (SSE)<br/>감지, 상태, 하트비트" --> S
  C -- "GET /live (fMP4, 연결 1개)" --> S
  C -- "녹화 목록·파일, 설정,<br/>통화 허용, 통화 시그널링" --> S
```

- 공통 규칙
  - 공기계는 HTTP 서버만 하고, RPi는 항상 클라이언트다.
  - 공기계 주소는 공유기 DHCP 예약으로 고정한다.
  - 인증(IFC-09): 모든 요청에 `X-Cam-Token` 헤더. 쿼리 문자열 토큰은 받지 않는다. 틀리면 401, 공기계에 토큰이 설정되지 않았으면 503
  - 시각은 Unix 밀리초(`*_ms`). 오류 응답은 `{"ok": false, "error": "<코드>"}`
  - 포트 실제 값은 문서에 적지 않는다.

| ID | 요청 | 내용 |
|---|---|---|
| IFC-01 | `GET /live?q=lq\|hq` | PM 확정: fMP4(H.264+AAC) chunked 전송. init 조각 뒤 키프레임으로 시작하는 조각부터 보냄. 조각 0.5초 이하, 키프레임 1초. `X-Codecs` 헤더. 기본은 저화질, 웹 화면의 "고화질로 보기"로 `q=hq`. RPi는 공기계에 연결 하나만 열고 여러 스마트폰에 나눠 보냄 |
| IFC-02 | `GET /events/stream`의 `detect` | 감지 메시지(아래). 같은 이벤트 동안 같은 `event_id`, 종류별 1초에 한 번까지 |
| IFC-03 | `GET /recordings?q=lq\|hq&from=&to=` | `items[]`: `id`, `start_ms`, `end_ms`, `bytes`. 고화질 항목에는 `triggers`, `event_id`도 있음. 쓰는 중인 파일은 넣지 않음(저화질은 최대 60초, 고화질은 이벤트가 끝난 뒤 나타남). 한 번에 최대 5000개 |
| IFC-04 | `GET`/`HEAD /recordings/{id}.mp4`, `GET /recordings/{id}/thumb.jpg` | Range 지원(206, 416). RPi는 그대로 중계하고 저장하지 않음(REC-07) |
| IFC-05 | `GET /status`, SSE `status` | 상태 JSON. SSE로는 연결 직후와 10초마다 보냄. `app_version`(X.Y.Z), `build_date`(YYYY-MM-DD, 한국 시각) 포함(OPS-08) |
| IFC-06 | `GET`/`PUT /call-enable` | `{"enabled": bool}`. 앱 시작 때 false. RPi가 SSE 연결 직후와 값이 바뀔 때마다 PUT. 허용 시간이 끝나면 RPi가 `{"enabled": false}`를 PUT하고, 공기계는 받은 값만 따른다 |
| IFC-07 | `GET`/`PUT /config` | 바꿀 필드만 PUT. `version` 포함. PUT에 `version`이 있고 다르면 409, 성공하면 `version` + 1. 모르는 필드나 범위 밖 값은 400. 공기계에 저장된 설정 파일에 지금 없는 필드가 있으면 읽을 때 그 필드만 버린다. 화질 항목과 `thermal_guard`를 바꾸면 촬영 파이프라인을 다시 시작해, 녹화 파일 하나가 끊기고 실시간(`/live`) 연결도 끊김 |
| IFC-08 | SSE `heartbeat` | 5초 동안 보낸 것이 없을 때 보냄. RPi는 15초 동안 아무 소식이 없으면 `camera_ok` = false(PM 확정). RPi가 켜진 직후 15초는 null |
| IFC-09 | `X-Cam-Token` | 위 공통 규칙 |
| IFC-10 | 주소 | 공기계 주소는 DHCP 예약으로 고정 |

**IFC-02 감지 메시지**
```json
{"type": "motion", "seq": 12, "ts_ms": 1733300000000, "level": 37, "event_id": "ev_1733300000000"}
```
- `event_id` = `ev_<첫 감지 ms>`. 고화질 목록 항목의 `event_id`와 같은 값이다(고화질 파일 `id`와는 다름).
- 이벤트가 최대 길이(10분)로 나뉘면 새 `event_id`를 쓴다.
- RPi는 새 `event_id`이거나 직전이 inactive일 때만 `*_seq`를 1 올린다. 같은 `event_id`는 30초 유지만 다시 시작한다(NOTI-02).
- 공기계의 `seq`는 앱이 재시작하면 1부터 다시 세므로 RPi 판정에 쓰지 않는다.

### 3.2 RPi ↔ 허브 (IFH)
- 요구사항 5장을 그대로 따른다.
- 허브는 HTTP 포트(기본 8080)로 부른다. 이 포트는 `/hub/*`만 받는다(PRT-12).
- 쓰기와 빠른 전달은 아직 검증 전이다(RISK-03, RISK-05).

**IFH-01 읽기: `GET /hub/status`**
- 메모리의 현재 상태만 평평한 JSON 하나로 응답한다. 디스크나 DB를 읽지 않는다(REL-05).
- 응답 예:
  ```json
  {"ok": true, "motion": "active", "motion_seq": 12, "sound": "not detected", "sound_seq": 3, "call_enabled": true, "call_allow_remaining_s": 42, "camera_ok": true}
  ```

| 필드 | 값 | 의미 |
|---|---|---|
| `ok` | true/false | 응답 정상 여부 |
| `motion` | `"active"` / `"inactive"` | 마지막 감지 뒤 최소 유지 시간(기본 30초) 동안 active |
| `motion_seq` | 정수 | 움직임 감지마다 1씩 증가 |
| `sound` | `"detected"` / `"not detected"` | 마지막 감지 뒤 최소 유지 시간 동안 detected |
| `sound_seq` | 정수 | 소리 감지마다 1씩 증가 |
| `call_enabled` | true/false | RPi가 가진 영상통화 허용 상태(기준값) |
| `call_allow_remaining_s` | 정수 | 남은 허용 시간(초, 올림). 꺼져 있으면 0 |
| `camera_ok` | true/false | 공기계 연결 상태 |

- 값이 없으면 null. 이름, 오류 원문, 비밀값은 넣지 않는다.
- 드라이버는 카운터가 오르면 상태가 그대로여도 이벤트를 한 번 보낸다(ST-10).

**IFH-02 쓰기: `POST /hub/call-enable`**
- 헤더 `X-Hub-Token` 필수. 쿼리 문자열로는 받지 않는다(SEC-05).
- 요청 본문: `{"enabled": true}` 또는 `{"enabled": false}`
- 응답: `{"ok": true, "enabled": true, "call_allow_remaining_s": 60}` 형태로 RPi에 반영된 값과 남은 허용 시간
- Lua 쪽은 `ltn12.source.string`, `Content-Type`, `Content-Length` 헤더 사용(미검증, RISK-05)

**IFH-03 접근 제한**
- `/hub/` 경로는 허브 IP만 받는다.
- 앱 단 허용 목록, systemd, ufw로 세 겹 제한한다(SEC-04).

**IFH-04 오류 응답** (RPi 구현)
- IP 불허 403, 토큰 오류 401, 본문 오류 400, `Content-Length` 없음 411. 모두 본문은 `{"ok": false}`
- 쿼리 문자열의 토큰은 무시한다.
- RPi가 재시작하면 `*_seq`는 0으로 돌아간다. 드라이버는 카운터가 줄면 이벤트 없이 기준만 새로 잡는다(DRV-05).
- `camera_ok`는 RPi 시작 뒤 15초 동안 null이다. 드라이버는 null이면 contactSensor를 바꾸지 않는다. RPi가 꺼져 열림이었다가 켜지면 null인 15초 동안 열림을 유지하고, true가 되면 닫는다.
- RPi 구현: `*_seq`는 공기계 `event_id`(고화질 이벤트 하나) 단위로 1씩 오른다. 같은 `event_id`의 재보고는 유지 시간만 늘린다. `event_id` 규칙은 IFC-02를 따른다.

**IFH-05 연동 시험** (2026-12-04, PC)
- 드라이버 Lua를 이 PC의 실제 RPi 서버와 공기계 시뮬레이터(camsim)에 붙인 연동 시험 18개 모두 통과(세 번 연달아 실행). `edge-driver/tests/rpi_test.py`
- 확인한 것: 감지, `event_id` 처리, 유지 종료, 짧은 감지, 스위치 on/off, 401 재시도와 되돌림, RPi 쪽 변경 동기화, `camera_ok` false → 열림과 회복
- 공기계 이벤트가 진행 중일 때 들어온 움직임은 같은 `event_id`로 이어져 RPi `*_seq`가 오르지 않는다. 시험은 RPi `*_seq`를 보고 기대값을 정한다
- 남은 것: 허브 Lua 소켓이 `Content-Length`를 그대로 보내는지(RISK-05). 허브 설치는 CLI 재로그인 뒤(RISK-02)

**미정**
- RPi 포트 번호(문서에는 적지 않는다)
- 최소 유지 시간을 설정에서 바꿀 수 있게 할지

### 3.3 스마트폰 ↔ RPi (IFW)
- 정해진 것
  - 스마트폰 브라우저로 RPi 웹 화면에 IP 주소로 접속한다(CFG-01).
  - 로그인을 건다(SEC-02).
  - 화면은 2.4절(WEB).

| ID | 항목 | 상태 |
|---|---|---|
| IFW-01 | 실시간 영상: `GET /api/live`. fMP4를 브라우저 MSE로 재생 | PM 확정 |
| IFW-02 | 타임라인: `/api/timeline`, 녹화 재생 `/api/media/<id>`(Range 그대로 전달) | 담당 결정 |
| IFW-03 | 설정·상태: `/api/config`, `/api/state`, `/api/system`(`tls`: 인증서 남은 날, CA 지문. `version`, `build_date`). `GET /api/ca.crt`(로그인 뒤 CA 공개 인증서 받기). 영상통화 허용은 웹 화면에서 보기만 함(조작은 SmartThings 스위치, VIEW-08) | 담당 결정. 통화 허용 보기만은 PM 확정 |
| IFW-05 | 영상통화 시그널링: `POST /api/call/offer {"sdp"}`. RPi가 로그인·출처·`call_enabled`를 확인한 뒤 공기계 `/call/offer`로 전달하고 answer를 돌려줌(IFV-01). 403 허용 꺼짐, 409 통화 중, 502 공기계 오류. `POST /api/call/hangup`. trickle ICE 없음 | 담당 결정 |
| IFW-04 | 로그인: `/api/login`, `/api/logout`. 비밀번호 하나, 서명 쿠키. HTTPS(PRT-11) | 담당 결정(HTTPS는 사용자 결정) |

### 3.4 스마트폰 ↔ 공기계 영상통화 (IFV)
- 정해진 것(PM 확정)
  - 앱 내장 WebRTC(VIEW-08). 양방향 대화
  - 스마트폰 브라우저와 공기계 앱이 집 안에서 직접 연결한다(P2P). RPi는 시그널링 중계, 로그인, `call_enabled` 확인만 한다
  - 통화 음성(Opus)은 공기계의 WebRTC 라이브러리가 통화 중에만 처리한다
  - 전제 조건: 스마트폰 브라우저는 http에서 마이크를 막는다. 양방향 통화를 하려면 RPi 웹 화면이 HTTPS여야 한다(PRT-11)
  - SmartThings 스위치를 켜면 허용 시간(기본 60초) 동안만 새 통화를 받는다. 진행 중인 통화는 스위치가 꺼져도 끊지 않는다.

| ID | 항목 | 상태 |
|---|---|---|
| IFV-01 | 시그널링 경로. RPi가 `POST /call/offer`, `POST /call/hangup`(본문 `{}`)을 공기계로 그대로 전달. RPi 확인 순서: 로그인 401, 출처 403, 허용 403, SDP 60KB 초과 400, 공기계 5xx는 502. 공기계 400 코드: `sdp_required`, `bad_json`, `bad_sdp`(SDP를 읽지 못함) | PM 확정 |
| IFV-02 | 미디어 경로: 스마트폰↔공기계 직접(집 안 네트워크). 허용 꺼짐이면 403, 통화 중이면 409 | PM 확정 |
| IFV-03 | 통화 화면은 RPi 웹 화면 안에 있다(보기 탭의 "영상통화" 버튼, WEB-03) | 담당 결정(구현) |
| IFV-04 | 스위치가 꺼져도 진행 중인 통화는 끊지 않는다(VIEW-08) | 확정 |

## 4. 데이터 흐름

### 4.1 FLOW-01 실시간 영상
1. 공기계 앱이 영상과 음성을 수집한다(CAM-01).
2. RPi가 공기계 `/live`에서 fMP4를 하나 받는다(IFC-01).
3. RPi가 로그인한 스마트폰 브라우저들로 나눠 보내고, 브라우저는 MSE로 재생한다(SRV-03, VIEW-05).
4. 목표 지연 1~2초(VIEW-03).

### 4.2 FLOW-02 녹화
1. 공기계 앱이 저화질을 항상 인코딩해 내부 저장소에 쓴다(REC-01).
2. 감지가 일어나면 사전 버퍼를 포함해 고화질 이벤트 녹화를 저장한다(REC-02, REC-04).
3. 두 화질 모두 음성을 포함한다(REC-03).
4. 화질별 보관 한도를 넘으면 오래된 것부터 지운다(STO-04).
5. RPi에는 녹화가 저장되지 않는다(REC-07).

- 고화질은 항상 인코딩해 메모리 사전 버퍼(5초)에 두고, 이벤트 때만 파일로 남긴다. 마지막 감지 뒤 10초 더 녹화한다(CAM-03, CAM-04).

### 4.3 FLOW-03 타임라인 재생
1. 스마트폰이 타임라인 화면을 연다(WEB-02).
2. RPi가 공기계에서 저화질 구간 목록과 이벤트 목록을 가져온다(IFC-03).
3. 스크롤하면 RPi가 해당 저화질 구간을 공기계에서 가져와 중계한다(IFC-04).
4. 꺾쇠를 누르면 RPi가 그 이벤트의 고화질 녹화를 가져와 중계한다.
5. 두 화질은 한 타임라인으로 합치지 않는다(VIEW-04).

- 미정: 목록 캐시를 RPi 메모리에 둘지, 빠른 스크롤용 미리보기(썸네일) 여부

### 4.4 FLOW-04 감지 이벤트

```mermaid
sequenceDiagram
  participant C as 공기계 앱
  participant R as RPi 서버
  participant H as 허브 드라이버
  participant S as SmartThings
  C-->>R: 감지 결과 (SSE detect, IFC-02)
  Note over R: motion/sound = active<br/>*_seq + 1<br/>최소 유지 30초 다시 시작
  loop pollSeconds마다 (기본 5초, 하한 3초)
    H->>R: GET /hub/status (IFH-01)
    R-->>H: 메모리 상태 JSON
  end
  H->>S: 값이 바뀌었거나 카운터가 올랐을 때만<br/>motionSensor / soundSensor 이벤트
  S->>S: 루틴 → 스마트폰 알림
```

- 감지에서 SmartThings 반영까지 5초 이내 목표(ST-08)
- 같은 이벤트로 알림이 반복되지 않게 바뀔 때만 보낸다(NOTI-02)

### 4.5 FLOW-05 영상통화 허용과 통화

```mermaid
sequenceDiagram
  participant U as 사용자 (SmartThings 앱)
  participant H as 허브 드라이버
  participant R as RPi 서버
  participant C as 공기계 앱
  participant P as 스마트폰 브라우저
  U->>H: "영상통화 허용" 스위치 on
  H->>R: POST /hub/call-enable + X-Hub-Token (IFH-02)
  R-->>H: {"enabled": true, "call_allow_remaining_s": 60}
  Note over H: 실패 시 1회 재시도,<br/>그래도 실패하면 이전 상태로
  R->>C: PUT /call-enable (IFC-06)
  P->>R: POST /api/call/offer (IFW-05)
  R->>C: POST /call/offer 전달 (IFV-01)
  C-->>P: 허용 상태일 때만 수락(응답은 RPi 경유)
  P<<->>C: WebRTC 미디어 직접 연결(양방향 대화)
  Note over C: 통화 중에도 녹화·감지 계속
```

- 스위치는 SmartThings 장소 구성원만 조작할 수 있다(VIEW-08).
- 허용 시간(기본 60초)이 지나면 RPi가 허용을 끄고, 드라이버가 만료 타이머(남은 시간 + 1초) 조회나 다음 정기 조회 때 스위치를 끈다(ST-05, DRV-07). 다시 켜면 허용 시간을 새로 시작한다.
- 진행 중인 통화는 스위치가 꺼져도 유지한다(VIEW-08).
- 드라이버는 조회마다 `call_enabled`에 스위치를 맞춘다(REL-03).

### 4.6 FLOW-06 연결 이상
- 드라이버가 3회 연속 조회에 실패하면 `contactSensor`를 열림으로 바꾼다(DRV-08, NOTI-03).
- 루틴 조건으로 알림을 보낼 수 있다.
- 공기계 연결 이상(`camera_ok` = false)도 contactSensor 열림으로 알린다(DRV-08). `camera_ok`가 null이면 바꾸지 않는다

## 5. 저장 구조와 보관 정책

### 5.1 공기계
| ID | 항목 | 내용 | 관련 요구사항 |
|---|---|---|---|
| STO-01 | 위치 | 공기계 내부 저장소 | REC-01, REC-02 |
| STO-02 | 전체 녹화 용량 | 사용자가 정함. 기본 64GB | REC-08 |
| STO-03 | 화질별 한도 | 저화질 기본 7일분(약 38GB, 480p 기준), 고화질은 나머지 | REC-08 |
| STO-04 | 정리 | 화질별 한도를 넘으면 각각 오래된 것부터 자동 삭제 | REC-06 |
| STO-05 | 폴더·파일 이름 | `rec/lq/<UTC 날짜>/lq_<시작ms>_<끝ms>.mp4`, `rec/hq/<UTC 날짜>/hq_<시작ms>_<끝ms>_<원인>_<이벤트 시작ms>.mp4`(원인: m 움직임, s 소리, ms 둘 다). 파일 이름으로 색인하고 DB는 두지 않음 | REC-06 |
| STO-06 | 한도 계산 | 저화질은 7일과 38GB 중 먼저 걸리는 쪽, 고화질은 26GB(64−38). 기기 여유 공간이 2GB 미만이면 가장 오래된 것부터 지움. 숫자는 설정으로 변경 가능 | REC-08 |

**미정**
- 중요 이벤트 보호(삭제 제외) 기능 여부

### 5.2 RPi
| ID | 항목 | 내용 | 관련 요구사항 |
|---|---|---|---|
| STO-11 | 녹화 없음 | 녹화를 저장하지 않음 | REC-07, HW-02 |
| STO-12 | 메모리 상태 | 감지 상태와 영상통화 허용 상태는 메모리에 둠 | REL-05 |

- STO-13 로그: journald 메모리 저장(16MB). SD카드에 쓰지 않음. 허브 조회·접근 로그는 남기지 않음(담당 결정)
- STO-14 통화 허용 초기값: RPi 재시작 시 항상 꺼짐(SRV-06)

### 5.3 SmartThings
- STO-21: 상태값만 보낸다. 영상, 이미지, 녹화는 보내지 않는다(SEC-03).

### 5.4 위험
- 녹화가 모두 공기계 한 곳에 있다. 공기계를 잃으면 녹화도 잃는다(RISK-07, 받아들임).

## 6. 보안 (PRT)
| ID | 항목 | 내용 | 관련 요구사항 |
|---|---|---|---|
| PRT-01 | 외부 노출 없음 | 포트포워딩, 외부 웹훅 없음. 집 밖 접속은 보류(VPN 전용 예정) | SEC-06, SEC-01, VIEW-02 |
| PRT-02 | 웹 로그인 | 웹 화면과 영상 주소에 로그인 | SEC-02 |
| PRT-03 | 허브 경로 제한 | `/hub/`는 허브 IP만. 앱 허용 목록, systemd, ufw 세 겹. `install.sh`는 ufw 규칙만 넣으므로 사용자가 SSH(22)를 집 대역에 먼저 열고 `ufw enable`을 해야 세 겹이 다 동작함 | SEC-04 |
| PRT-04 | 고정 주소 | 허브, RPi, 공기계 주소를 공유기 DHCP 예약으로 고정. 공기계는 Android Wi-Fi 설정에서 무작위 MAC을 끈 뒤 예약 | SEC-04 |
| PRT-05 | 쓰기 토큰 | `POST /hub/call-enable`은 `X-Hub-Token` 헤더로만. 평문 HTTP이므로 홈캠 전용 값, 재사용 금지 | SEC-05 |
| PRT-06 | 데이터 범위 | 녹화는 집 안에만. SmartThings에는 상태값만 | SEC-03 |
| PRT-07 | 응답 내용 | `/hub/status`에 이름, 오류 원문, 비밀값을 넣지 않음 | 요구사항 5장 |
| PRT-08 | 운영 토큰 없음 | 운영 중 SmartThings CLI·클라우드 토큰을 쓰지 않음 | ST-09 |
| PRT-09 | 통화 허용 | 스위치는 장소 구성원만 조작. 켠 뒤 허용 시간(기본 60초) 동안만 새 통화를 받고, 꺼져 있으면 새 통화를 막음 | VIEW-08 |
| PRT-10 | 비밀값 관리 | 토큰, 비밀번호, IP, 기기 ID는 문서와 저장소에 적지 않음. 보관 위치와 방법은 미정 | — |
| PRT-11 | 웹 HTTPS | RPi 웹은 자체 CA로 만든 인증서로 HTTPS. 가족 스마트폰마다 CA 인증서를 한 번 설치. CA 개인키는 RPi에만(root 전용 권한). CA 10년, 서버 인증서 800일. 만들기·갱신은 `deploy/make-certs.sh`(init/renew/show), 설정 `[tls]`. 스마트폰 CA 설치와 갱신 순서는 `rpi-server/README.md` 6·7장 | SEC-07, VIEW-08 |
| PRT-12 | HTTP 유지 구간 | 허브 경로(`/hub/*`)는 HTTP. 드라이버가 자체 CA 인증서를 검증하며 HTTPS로 부르기 어려움. 포트를 나눔: 웹 HTTPS는 `[tls] port`(기본 8443)로 웹 화면과 `/api/*`를 받고 `/hub/*`는 404. 허브 HTTP는 `[server] port`(기본 8080)로 `/hub/*`만 받고 그 밖은 308로 8443의 같은 경로에 보냄. ufw는 집 대역에서 8080과 8443만 엶. 보안은 PRT-03(허브 IP 허용), PRT-05(`X-Hub-Token`). 공기계 ↔ RPi 통신도 HTTP(집 안 구간, `X-Cam-Token`, IP 제한). 집 밖 접속을 검토할 때 다시 봄 | SEC-07, SEC-04, SEC-05, IFC-09 |

## 7. 운영과 신뢰성 (OPS)
| ID | 항목 | 내용 | 관련 요구사항 |
|---|---|---|---|
| OPS-01 | 자동 재시작 | 정전·재부팅 후 공기계 앱과 RPi 서비스 자동 시작 | REL-01 |
| OPS-02 | 절전 예외 | 공기계 절전 기능에 앱이 꺼지지 않게 함 | REL-02 |
| OPS-03 | 배터리·발열 | 공기계 충전 제한 켜기, 과열 관리 | HW-01 |
| OPS-04 | 야간 촬영 | 수면등 사용(ARC-07) | HW-03 |
| OPS-05 | RPi 전원 | 5V 2.4A 이상, `vcgencmd get_throttled`로 점검 | HW-05 |
| OPS-06 | 사생활 모드 | SmartThings 모드에 따라 감시 켜고 끄기. 방식 미정 | ST-03(옵션) |
| OPS-07 | RPi 배포 | 절차 원문은 `rpi-server/README.md` 5장. 아래 순서 | REL-01, SEC-04 |
| OPS-08 | 버전 표기 | 단일 기준은 저장소 루트 `VERSION` 파일, 태그는 `v<버전>`. 각 구성요소가 버전과 빌드 일자를 표시: 공기계 앱(앱 화면, `/status` 응답), RPi 서버(시작 로그, 웹 화면, 상태 API), Edge 드라이버(시작 로그). 표시 방식 세부는 각 담당이 구현 뒤 보고 | CFG-05 |

**OPS-08 구현 상황**
- 공기계 앱(구현): versionName은 `VERSION`에서 읽음. versionCode = 주×10000 + 부×100 + 수(0.1.0 → 100, 부·수는 0~99). 빌드 일자는 `BuildConfig.BUILD_DATE`. 앱 화면 제목 아래에 "버전 0.1.0 (빌드 2026-12-04)", `/status`에 `app_version`, `build_date`(IFC-05)
- RPi 서버(구현): `install.sh`가 설치할 때 `VERSION`과 `BUILD_DATE`를 설치본에 기록. 저장소에서 바로 실행하면 빌드 일자는 "dev". 시작 로그 1줄, `GET /api/system`(로그인 뒤)의 `version`·`build_date`, 웹 "상태" 탭 맨 아래에 표시
  - 웹 "상태" 탭의 공기계 카드에는 공기계 앱 버전·빌드 일자(IFC-05 `app_version`, `build_date`)를 따로 표시
- Edge 드라이버(구현): `init.lua` 상수 `DRIVER_VERSION`, `BUILD_DATE`. 드라이버 시작 로그 1줄, 기기 시작 로그, 기기 정보 모델 "homecam-rpi <버전> (<빌드 일자>)"(SmartThings 앱에 보이는지는 미확인). 패키징 전에 `edge-driver/tools/set-version.ps1`로 `VERSION`과 오늘 날짜를 넣음(`-Check`로 확인만 가능)


**OPS-07 배포 순서**
```mermaid
flowchart LR
  A[OS 설치] --> B[공유기 DHCP 예약<br/>RPi·공기계·허브]
  B --> C[SSH 접속]
  C --> D[코드 복사<br/>install.sh]
  D --> E[ufw 켜기<br/>SSH 먼저 허용]
  E --> F[설정 채우기]
  F --> G[make-certs.sh init]
  G --> H[서비스 확인]
  H --> I[공기계 앱·허브 드라이버·<br/>스마트폰 CA 연결]
```

## 8. 위험
- 요구사항 7장의 위험(RISK-01~07)은 그대로 유효하다.
- RISK-01(동시 인코딩 성능·발열): 시험 앱 빌드는 끝났다. 공기계 시험은 공기계 준비 뒤로 미뤘다.
- RISK-08(통화와 녹화의 카메라·마이크 동시 사용): 앱 담당이 꼽은 확인 항목(실기기 전)
  - 카메라 출력 3개(고화질, 저화질, 분석용)를 동시에 구성할 수 있는지
  - 통화 중 녹화 소리가 에코 제거된 소리로 바뀜. 소리 감지 문턱이 맞는지
  - 스피커 최대 음량에서 에코
  - 통화 영상 인코더가 세 번째 인코더라 부하·발열
- 실기 시험은 8.1절 계획대로 한다.

### 8.1 실기 시험 계획
- 상태: PM 1차 승인. 첫 결과를 본 뒤 PM이 기준을 조정할 수 있다.
- 원본: `android-app/README.md`의 "실기기 시험 체크리스트"
- 진행: PM이 사용자와 함께 아래 순서대로 한다. 앞 단계가 불합격이면 멈추고 결과를 앱 담당에게 넘긴다.

```mermaid
flowchart LR
  A[RT-00 준비] --> B[1단계 시험 앱<br/>RT-01 60분]
  B --> C[RT-02 8시간]
  C -->|합격| D[2단계 홈캠 앱<br/>RT-10~RT-60]
  B -->|불합격| X[멈추고 앱 담당에게 결과 전달]
  C -->|불합격| X
  D -->|불합격| X
```

**준비**
| ID | 항목 | 합격 기준 |
|---|---|---|
| RT-00 | 준비 | 배터리 보호 85%, 충전 연결, 화면 잠금 없음, `/status`를 10초마다 기록 |

**1단계: 시험 앱(RISK-01)**
| ID | 항목 | 합격 기준 |
|---|---|---|
| RT-01 | 60분 동시 인코딩 | 두 인코더 평균 29fps 이상, 25fps 미만이 연속 30초 이상 없음, 하드웨어 인코더, thermal 2 이하, 배터리 42℃ 이하, 재생되고 소리·영상이 맞음 |
| RT-02 | 8시간 동시 인코딩 | RT-01 기준 유지, 저화질 시간당 약 0.22GB. 불합격이면 2단계로 가지 않음 |

**2단계: 홈캠 앱(RISK-01, RISK-04, RISK-08)**
| ID | 항목 | 합격 기준 |
|---|---|---|
| RT-10 | 카메라 출력 3개 | `camera_running` true, `session_config_failed` 없음 |
| RT-11 | 두 화질 fps | 10분 동안 29fps 이상 |
| RT-12 | 저화질 파일 | 60초 파일이 빈틈없이 이어짐, 재생됨, 소리·영상 맞음 |
| RT-13 | 사전 버퍼 | 고화질 파일이 움직임 약 5초 전부터 마지막 움직임 약 10초 뒤까지 |
| RT-20 | 움직임 감지 | 3번 지나감 모두 감지, 빈 방 1시간 잘못된 감지 2번 이하, 조명을 켜고 꺼도 감지 안 됨 |
| RT-21 | 소리 감지 | 손뼉·울음 소리 감지, 조용한 방 1시간 잘못된 감지 2번 이하 |
| RT-30 | 실시간 지연 | 1~2초(VIEW-03), 10분 끊김 없음 |
| RT-31 | 고화질 실시간 부하 | 스마트폰 2대 `q=hq` 10분, 녹화 29fps 이상, 끊김 없음, RPi CPU 평균 70% 이하(RISK-04) |
| RT-40 | 양방향 통화 | 영상·음성 양방향, 공기계 스피커로 들림, 통화 중 녹화 계속, 허용이 꺼진 뒤 새 통화는 403이고 진행 중 통화는 유지(IFV-04) |
| RT-41 | 마이크 넘겨받기 | 통화 시작·끝의 무음 1초 이내, 소리·영상 맞음, 통화 중 소리 감지 동작 |
| RT-42 | 반향 | 스피커 최대 음량에서 스마트폰 쪽 되울림이 없거나 아주 작음 |
| RT-43 | 통화 부하 10분 | 녹화 29fps 이상, thermal 2 이하, 메모리는 기록만 |
| RT-50 | 재부팅 자동 시작 | 재부팅 시작부터 3분 안에 복귀, 3번 모두 성공(REL-01) |
| RT-60 | 화면 끔 8시간 | 서비스 유지, thermal 2 이하, 배터리 42℃ 이하(REL-02) |

## 9. 미정 항목 모음
| ID | 내용 | 관련 | 정할 때 |
|---|---|---|---|
| TBD-15 | 통화하지 않을 때도 말 걸기(VIEW-07)가 필요한지. 통화 중에는 VIEW-08로 충족 | WEB-07 | 미정 |

## 10. 변경 이력
| 판 | 날짜 | 기준 요구사항 | 내용 |
|---|---|---|---|
| d1 | 2026-12-04 | v9 | 첫 판 |
| d2 | 2026-12-04 | v9 | 동시 인코딩 시험 기준 설정과 합격 기준 초안 추가(주 개발 세션 답신). TBD-01, TBD-13 수정 |
| d3 | 2026-12-04 | v10 | 1장 전체 아키텍처 추가(구성도와 구성품 제품·설명). 설계 식별자 도입(0.2절). 대응표를 맨 아래 11장으로 이동. 텍스트 다이어그램을 Mermaid로 교체, 감지·영상통화 흐름에 시퀀스 다이어그램 추가. 개조식으로 정리. 빌드 도구 변경과 RISK-01 시험 연기 반영. TBD-14, TBD-15 추가. 구성품 표 열을 구성품/제품 이름/간단한 설명으로 정리, 집 밖 접속을 점선 "보류"로 표시, 언어 규칙 참조 추가, 공유기 ipTIME 반영 |
| d4 | 2026-12-04 | v13 | 머리말에 역할 분담 추가. Edge 드라이버 구현 세부 반영(DRV-02/04~09, ARC-13). TBD-10 잠정값 기록. 개발 단계(1~4), TBD-10 PM 의견 추가. 세션 이름 갱신 |
| d5 | 2026-12-04 | v14 | RPi 서버 구현 반영: 담당 결정·제안 표기 도입, ARC-12/15, 2.2절 구현, 3.1절 IFC 초안(제안), IFH-04 오류 응답, 3.3절 IFW API, STO-13 로그, TBD-03/04/06/07/09/10/12/13 갱신 |
| d6 | 2026-12-04 | v15 | PM 결정 반영: TBD-03/09/10/12를 본문으로 옮김(SRV-04/06/07, IFC-08, DRV-08, STO-14), 서버 Python 확정, 통화 허용 보기만 확정. IFC(TBD-02)는 "개정 중"으로 표시. 안드로이드 앱 1차 구현 반영(2.1절 제안, STO-05/06, IFV 제안, TBD 갱신) |
| d7 | 2026-12-04 | v16 | 드라이버·RPi 연동 시험 반영: IFH-04에 411·null 처리·seq 단위 추가, IFH-05 연동 시험 추가 |
| d8 | 2026-12-04 | v17 | 드라이버 변경 반영: `camera_ok` null 처리(바꾸지 않음), DRV-08 PM 확정, RPi 재시작 처리와 시험 수 |
| d9 | 2026-12-04 | v17 | 3.1절을 RPi·앱 담당 IFC 합의안으로 교체(PM 확정 전, 실시간 방식은 개정 중). IFC-02 `event_id`, 고화질 파일 이름, H.264 B프레임 없음, IFV 시그널링 반영 |
| d10 | 2026-12-04 | v17 | RPi 새 IFC 구현 반영: SSE 클라이언트, IFW-05 통화 시그널링, 새 웹 API, 시험 21개와 PC 측정값 |
| d11 | 2026-12-04 | v18 | PM 결정 반영: 실시간 시청 fMP4+MSE 확정(ARC-15, SRV-03, IFC-01, IFW-01), 영상통화 P2P 확정(IFV), 스마트폰 Android(Chrome), 양방향 대화, RISK-08. 안드로이드 제안 승인분(CAM-02/03/04/05/08)을 본문으로 옮김. TBD-01/04/05/07/08/11/13/14 해소, TBD-15 수정 |
| d12 | 2026-12-04 | v19 | 실시간 고화질 전환 확정(WEB-01, IFC-01). TBD-02 진행 상황 |
| d13 | 2026-12-04 | v19 | 앱 통화 설계 반영: CAM-07 카메라·마이크·소리, ARC-11 라이브러리·APK 크기, RISK-08 확인 항목, 실기 시험 방식 제안 |
| d14 | 2026-12-04 | v19 | IFC 기준 문서 변경. IFC-03(쓰는 중 파일 제외), IFC-07(파이프라인 재시작) 보강. 고화질 실시간 부하 시험 항목 |
| d15 | 2026-12-04 | v20 | 영상통화 허용 시간 반영: SRV-06, DRV-06, IFH-01 `call_allow_remaining_s`, IFV-04 확정(진행 중 통화 유지), FLOW-05, PRT-09 |
| d16 | 2026-12-04 | v20 | IFC 기준 문서 변경. IFW-05 시그널링 세부, `/api/info` 제거, SRV-T10. TBD-06을 양방향 통화의 전제 조건으로 |
| d17 | 2026-12-04 | v21 | RPi 웹 HTTPS(자체 CA) 결정 반영: PRT-11, SRV-02, IFW-04. TBD-06을 공기계 ↔ RPi 내부 HTTPS 여부로 좁힘 |
| d18 | 2026-12-04 | v22 | 드라이버 만료 타이머 반영: DRV-06/07, IFH-02 응답 `call_allow_remaining_s`, SRV-06 `call.allow_s`, FLOW-05, 시험 수 |
| d19 | 2026-12-04 | v23 | IFC 기준 문서를 `android-app/IFC.md`로. SRV-T11, IFH 응답 `ok`·올림, WEB-03/04/05 허용 시간 표시와 설정 전송 |
| d20 | 2026-12-04 | v23 | 드라이버 연동 시험 18개 모두 통과(IFH-05) |
| d21 | 2026-12-04 | v24 | TBD-02 확정(IFC 기준 `android-app/IFC.md`, 3.1절 PM 확정). IFV-01 오류 순서·코드. SRV-06·STO-14 초기값 항상 꺼짐 |
| d22 | 2026-12-04 | v25 | PRT-12(허브 경로·공기계 ↔ RPi는 HTTP 유지), IFH 포트 구분. TBD-06 확정 |
| d23 | 2026-12-04 | v25 | DRV-04 `rpiAddress` 설명 |
| d24 | 2026-12-04 | v25 | 8장 실기 시험에 앱 체크리스트 참조 추가 |
| d25 | 2026-12-04 | v25 | 8.1절 실기 시험 계획(RT-00~RT-60, PM 1차 승인). CAM-03 시험 합격 기준을 RT-01/02로 |
| d26 | 2026-12-04 | v25 | RPi 웹 HTTPS 구현 반영: PRT-11 인증서 세부, IFW-03 `/api/ca.crt`·`tls`, SRV-02 Secure 쿠키, SRV-T12 |
| d27 | 2026-12-04 | v25 | 포트 구성 정리 |
| d28 | 2026-12-04 | v25 | DRV-04 설명, HTTPS를 켠 RPi에서 연동 시험 통과 |
| d29 | 2026-12-04 | v25 | 포트 분리 확정(PM): PRT-12, 3.2절, DRV-04 |
| d30 | 2026-12-04 | v25 | WEB-03 영상통화 화면 구현 반영, IFV-03 |
| d31 | 2026-12-04 | v25 | OPS-07 RPi 배포 순서, PRT-03 ufw 켜기, PRT-04 공기계 DHCP 예약 |
| d32 | 2026-12-04 | v26 | OPS-08 버전 표기(CFG-05) |
| d33 | 2026-12-04 | v26 | 공기계 앱 버전 표기 구현 반영: OPS-08, IFC-05 |
| d34 | 2026-12-04 | v26 | RPi 서버 버전 표기 구현 반영: OPS-08, IFW-03 |
| d35 | 2026-12-04 | v26 | WEB-05 상태 탭에 공기계 앱·RPi 서버 버전 표시 |
| d36 | 2026-12-04 | v26 | Edge 드라이버 버전 표기 구현 반영(OPS-08), 스텁 시험 59개 |

## 11. 요구사항 ↔ 설계 대응표
| 요구사항 ID | 설계 항목 | 비고 |
|---|---|---|
| CAP-01 | ARC-01, CAM-01 | |
| CAP-02 | CAM-01, FLOW-01 | |
| CAP-03 | CAM-02, FLOW-04 | |
| CAP-04 | CAM-02, FLOW-04 | 음량 기준(1차) |
| CAP-05 | CAM-02, WEB-04, 2.2절 | 설정 기준 위치는 공기계 |
| CAP-06 | ARC-11, CAM-01~08 | |
| REC-01 | CAM-03, FLOW-02, STO-01 | |
| REC-02 | CAM-03, FLOW-02, STO-01, SRV-04 | 고화질 시작은 공기계가 정함 |
| REC-03 | CAM-03, FLOW-02 | |
| REC-04 | CAM-04, FLOW-02 | 사전 버퍼 5초 |
| REC-05 | ARC-01 | 카메라 1대 |
| REC-06 | CAM-05, STO-04 | |
| REC-07 | SRV-03, IFC, FLOW-03, STO-11 | |
| REC-08 | ARC-01, CAM-05, STO-02, STO-03, STO-06 | |
| VIEW-01 | CAM-06, SRV-03, WEB-01, FLOW-01 | |
| VIEW-02 | PRT-01 | 보류 |
| VIEW-03 | WEB-01, IFW-01, ARC-15, FLOW-01 | fMP4+MSE, PC 시험 지연 약 1초 |
| VIEW-04 | SRV-01, WEB-02, FLOW-03 | |
| VIEW-05 | SRV-03, WEB-01, FLOW-01 | |
| VIEW-06 | WEB-06 | 옵션 |
| VIEW-07 | WEB-07, CAM-07 | 옵션. 통화 중에는 VIEW-08로 충족, 통화 밖은 TBD-15 |
| VIEW-08 | CAM-07, SRV-06, WEB-03, IFV, IFW-05, FLOW-05, PRT-09 | 허용 시간 기본 60초, 진행 중 통화 유지. HTTPS 필요(PRT-11) |
| CFG-01 | ARC-05, SRV-01, IFW | |
| CFG-02 | SRV-01, WEB-04, IFC-07 | |
| CFG-03 | WEB-05, IFC-05 | |
| CFG-04 | ARC-05, WEB 공통 | |
| CFG-05 | OPS-08, IFC-05, IFW-03, WEB-05 | 세 구성요소 모두 구현 |
| ST-01 | DRV-03, SRV-05, IFH-01 | |
| ST-02 | ARC-04, FLOW-04 | |
| ST-03 | OPS-06 | 옵션, 방식 미정 |
| ST-04 | — | 불요(범위 밖) |
| ST-05 | DRV-03, DRV-06, DRV-07, SRV-06, IFH-02, FLOW-05 | |
| ST-06 | 1.1절, SRV-03 | |
| ST-07 | DRV-01, DRV-02, ARC-13 | |
| ST-08 | DRV-04, DRV-05, FLOW-04 | 바로 보내기 방식 미검증(RISK-03) |
| ST-09 | ARC-08, DRV-09, PRT-08 | |
| ST-10 | SRV-04, IFH-01, FLOW-04 | |
| NOTI-01 | ARC-04, FLOW-04 | |
| NOTI-02 | DRV-05, FLOW-04 | |
| NOTI-03 | DRV-03, DRV-08, SRV-07, FLOW-06 | |
| SEC-01 | PRT-01 | 보류 |
| SEC-02 | SRV-02, IFW-04, PRT-02 | |
| SEC-03 | 1.1절, STO-21, PRT-06 | |
| SEC-04 | ARC-06, IFH-03, PRT-03, PRT-04 | |
| SEC-05 | DRV-04, IFH-02, IFH-04, PRT-05 | |
| SEC-06 | 1.1절, PRT-01 | |
| SEC-07 | SRV-02, IFW-04, PRT-11, PRT-12 | |
| REL-01 | CAM-08, SRV-08, OPS-01 | |
| REL-02 | CAM-08, OPS-02 | |
| REL-03 | SRV-06, DRV-06, FLOW-05 | |
| REL-04 | DRV-07, FLOW-05 | |
| REL-05 | SRV-04, IFH-01, STO-12 | |
| HW-01 | CAM-08, OPS-03 | |
| HW-02 | ARC-02, STO-11, STO-13 | |
| HW-03 | ARC-07, OPS-04 | |
| HW-04 | ARC-03 | |
| HW-05 | ARC-02, SRV-08, OPS-05 | |
