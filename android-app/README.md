# 공기계 홈캠 앱 (android-app)

공기계(Galaxy S21 Ultra, Android 14)에서 돌아가는 홈캠 앱이다. 촬영, 두 화질 동시 인코딩, 감지, 녹화 저장, RPi용 IFC 서버, WebRTC 영상통화를 맡는다.

- 관련 설계: `docs/design.md` 2.1절 CAM, 3.1절 IFC, 3.4절 IFV
- 공기계↔RPi 인터페이스(유일한 기준, PM 확정): [IFC.md](IFC.md)
- 바탕: `prototypes/dual-encode-test/` (Camera2 세션 하나 + MediaCodec 두 개 + AAC 하나)
- 상태: 1차 구현. 빌드와 단위 시험까지 했다. **실기기 시험은 아직 안 했다**(아래 "실기기 시험 체크리스트").

## 구성

```mermaid
flowchart LR
  subgraph CAM["CameraPipeline (카메라 1대)"]
    HQE["고화질 인코더<br/>1080p 4Mbps"]
    LQE["저화질 인코더<br/>480p 0.5Mbps"]
    AN["분석 ImageReader<br/>YUV 640x480"]
    AUD["AudioCapture<br/>AAC 1회 인코딩"]
  end
  HQE --> PB["PreBuffer<br/>사전 버퍼"] --> REC["Recorder"]
  LQE --> REC
  AUD --> REC
  REC --> FS[("rec/lq, rec/hq<br/>공기계 내부 저장소")]
  LQE --> LIVE["LiveHub<br/>fMP4 조각"]
  HQE --> LIVE
  AUD --> LIVE
  AN --> MD["MotionDetector"]
  AUD --> SD["SoundDetector"]
  MD --> ET["EventTracker"]
  SD --> ET
  ET --> REC
  ET --> SSE["SSE detect"]
  AN --> CALL["CallManager<br/>WebRTC"]
  FS --> RET["Retention<br/>1분마다 정리"]
  API["HttpServer + CamApi<br/>(IFC 서버)"] --- LIVE
  API --- SSE
  API --- FS
  API --- CALL
  RPI["RPi"] -->|"X-Cam-Token"| API
```

| 파일 | 역할 | 설계 항목 |
|---|---|---|
| `CamService.kt` | 포그라운드 서비스. 모든 부품을 묶고 IFC 백엔드(`CamBackend`)를 구현 | CAM-01~08 |
| `media/CameraPipeline.kt` | Camera2 세션 하나에 고화질·저화질 인코더와 분석용 ImageReader 연결, 줌·초점 적용 | CAM-01, CAM-03, CAM-11, CAM-12 |
| `core/Focus.kt` | 초점 방식, 좌표 변환(화면↔프레임↔화각), AF 영역 계산 | CAM-12 |
| `media/Encoders.kt` | H.264 인코더, 마이크 + AAC 인코더(PCM은 소리 감지로도 넘김) | CAM-03 |
| `media/MuxerSegment.kt` | MediaMuxer로 MP4 파일 하나 쓰기 | CAM-05 |
| `media/LiveHub.kt` | 실시간 fMP4 스트림(화질별) | CAM-06, IFC-01 |
| `core/Recorder.kt` | 저화질 60초 분할, 고화질 이벤트 파일(사전 버퍼 포함) | CAM-03~05 |
| `core/Media.kt` | 패킷, 사전 버퍼(키프레임 단위), Annex-B → AVCC 변환 | CAM-04 |
| `core/Fmp4.kt` | 조각 MP4 작성기와 GOP 단위 조각 만들기 | IFC-01 |
| `core/Detectors.kt` | 움직임·소리 감지, 이벤트 묶기, 감지 알림 간격 제한, 과열 관리 | CAM-02, CAM-04, CAM-08 |
| `core/Recordings.kt` | 녹화 이름 규칙, 목록(색인), 보관 정책 | CAM-05, IFC-03 |
| `core/CamConfig.kt` | 설정 항목, 부분 변경, 값 검사 | IFC-07 |
| `http/HttpServer.kt` | 작은 HTTP/1.1 서버(Range, chunked 지원) | IFC |
| `http/CamApi.kt` | IFC 엔드포인트, 토큰 확인 | IFC-01~09, IFV-01 |
| `http/Broadcast.kt` | 여러 연결로 나눠 보내기(실시간, SSE). 느린 연결은 끊음 | IFC-01, IFC-02 |
| `call/CallManager.kt` | WebRTC 영상통화. 허용 상태일 때만 한 통화 | CAM-07, IFV |
| `Launcher.kt` | 부팅·업데이트 뒤 자동 시작, "눌러서 시작" 알림, 서비스 감시 알람(`Watchdog`) | CAM-08, REL-01 |
| `core/Recovery.kt` | 비정상 종료 뒤 다시 시작까지 기다릴 시간, 감시 주기 | REL-01 |
| `core/DeviceModel.kt` | 공기계 모델 짧은 이름(SM-G998 → S21U, SM-N950 → Note8, SM-G950 → S8). 앱 화면 버전 줄과 IFC-05 `device_model` | — |
| `Stores.kt` | 토큰·포트(SharedPreferences), 설정 파일(JSON) | IFC-09, TBD-09 |
| `MainActivity.kt` | 설치·점검 화면(토큰 입력, 권한, 시작·중지) | — |

- `core/`와 `http/`는 안드로이드 API를 쓰지 않는다. 그래서 JVM 단위 시험으로 확인할 수 있다.

## 동작 요약
- **녹화(REC-01~04)**
  - 저화질은 항상 녹화한다. 60초가 지난 뒤 첫 키프레임에서 다음 파일로 넘어간다.
  - 고화질은 항상 인코딩해 메모리 사전 버퍼에 7초(사전 5초 + 여유 2초)를 들고 있는다.
  - 감지가 생기면 감지 5초 전 키프레임부터 파일로 쓴다. 마지막 감지 뒤 10초가 지나면 닫는다. 최대 10분이면 끊고 새 파일로 이어 간다.
  - 쓰는 중에는 `.part` 이름이다. 닫을 때 시작·끝 시각이 든 이름으로 바꾼다. 비정상 종료로 남은 `.part`는 다음 시작 때 지운다.
- **파일 이름(TBD-07 승인)**
  - 저화질: `rec/lq/<UTC 날짜>/lq_<시작ms>_<끝ms>.mp4`
  - 고화질: `rec/hq/<UTC 날짜>/hq_<시작ms>_<끝ms>_<원인>_<이벤트 시작ms>.mp4`
    - 원인: `m` 움직임, `s` 소리, `ms` 둘 다
    - 시작ms는 사전 버퍼를 포함한 녹화 시작, 이벤트 시작ms는 첫 감지 시각이다.
    - 이벤트 ID는 `ev_<이벤트 시작ms>`다. 감지 메시지와 고화질 목록에 같은 값이 들어간다.
  - 이름만으로 목록을 만들 수 있어 DB가 없다.
- **감지(CAM-02)**
  - 움직임: 분석 프레임을 10fps로, 64x48 격자 밝기를 배경과 비교한다. 두 번 연속 넘어야 감지로 본다. 화면 80% 이상이 한꺼번에 바뀌면 조명 변화로 보고 무시한다.
  - 감지 영역: 8x6 격자(`motion_zones`, 48글자 `0`/`1`)
  - 소리(TBD-14 1차 승인: 음량 기준): 100ms 단위 RMS가 `sound_threshold_dbfs`(기본 -35)를 `sound_min_ms`(기본 500ms) 이상 넘으면 감지
- **녹음 켜기/끄기(`record_audio`, 사용자 결정)**
  - 끄면 AAC 인코더에 넣기 직전에 PCM을 0으로 바꾼다. 녹화(저화질·고화질)와 실시간 스트림에 같은 무음이 들어간다
  - 소리 감지에는 그 전의 실제 소리를 넘긴다. 영상통화는 WebRTC가 따로 마이크를 쓴다
  - 오디오 트랙을 빼지 않으므로 파일 구조와 코덱 문자열이 그대로다. 파이프라인을 다시 시작하지 않는다
- **통화 받기(`call_accept`, 카메라별, 사용자 결정)**
  - 끄면 RPi의 허용(`call_enabled`)과 관계없이 offer를 403 `call_not_enabled`로 거절한다(이중 확인)
  - 진행 중인 통화는 끊지 않고 다음 offer부터 거절한다. 바꾸면 상태를 바로 보낸다
- **보관(REC-06, REC-08, TBD-08 승인)**
  - 전체 64GB 중 저화질 38GB, 고화질 26GB(나머지)
  - 저화질은 7일이 지났거나 38GB를 넘으면 오래된 것부터 지운다. 일수와 용량 중 먼저 걸리는 쪽을 따른다.
  - 고화질은 26GB를 넘으면 오래된 것부터 지운다.
  - 기기 여유 공간이 2GB보다 작으면 화질과 상관없이 가장 오래된 것부터 지운다.
  - 1분마다, 그리고 설정을 바꿀 때 정리한다.
- **렌즈 선택(CAM-11)**
  - 첫 시작 때 렌즈를 찾는다. 공개 카메라, 논리 카메라의 물리 카메라, 공개 목록에 없는 카메라 ID 0~63 중 특성을 읽을 수 있는 것이 후보다.
  - 후보마다 카메라를 열어 저화질·고화질 영상이 4초 안에 나오는지 시험하고, 통과한 것만 목록(`GET /lenses`)에 넣는다.
  - 통과한 렌즈는 고화질 크기 후보(3840×2160, 2560×1440, 1920×1080, 1280×720 중 지원하는 것)마다 저화질과 함께 다시 열어 `hq_sizes`를 만든다. `lq_sizes`와 fps 목록은 카메라·인코더가 알리는 지원 범위로 만든다.
  - 결과는 `lenses.json`에 저장하고, 기기 빌드나 시험 방식(`LensProbe.PROBE_VERSION`)이 바뀔 때만 다시 시험한다. 앱 업데이트만으로는 다시 시험하지 않는다.
  - 종류(초광각/일반/망원)는 같은 방향 기본 렌즈 대비 35mm 환산 초점거리 비로 정한다.
  - 렌즈를 바꾸면 파이프라인을 다시 시작한다. 줌만 바꾸면 반복 요청만 바꿔 끊기지 않는다. 줌은 `CONTROL_ZOOM_RATIO`(Android 11+)를 쓰고, 없으면 가운데를 잘라 낸다.
  - 고른 렌즈가 목록에 없거나 이번 실행에서 그 렌즈로 카메라 오류가 두 번 나면 기본 렌즈로 찍고 상태에 `lens_missing`을 true로 알린다.
- **초점 지정(CAM-12)**
  - `focus_mode`: `auto`(기본 연속 AF), `point`(지점 영역), `far`(AF 끔, 초점 거리 무한대). 설정에 저장해 다시 시작해도 유지한다.
  - 지점 초점의 AF 방식 `focus_af`: `once`(기본, 영역으로 한 번 끝까지 훑어 맞춘 뒤 고정, 30분마다·설정 변경·줌 변경·카메라 재시작 때 다시 훑음), `video`, `picture`(연속 AF). 실기에서 연속 AF(동영상용)는 지점을 바꿔도 거의 움직이지 않는 것처럼 보여 once를 기본으로 했다.
  - 상태 `focus_diag`에 카메라가 실제로 쓴 AF 방식·AF 영역·크롭·줌과 마지막 훑기 시각을 넣어 원인을 가린다.
  - 지점은 저화질 프레임(회전 적용 전) 기준 0~1로 저장한다. 웹 회전이 바뀌어도 같은 대상을 가리킨다. 앱이 스트림 가로세로비 크롭과 줌을 반영해 AF 영역(화각의 10%×10%)으로 바꾼다.
  - 렌즈마다 지원 방식(`focus_modes`)을 카메라 특성(AF 영역 수, 연속 AF, 수동 초점 거리)에서 바로 읽는다. 렌즈 시험을 다시 하지 않는다.
  - 초점만 바꾸면 반복 요청만 바꾸고 다시 맞춘다(once는 다시 훑기, 연속 AF는 AF 취소). 녹화와 실시간이 끊기지 않는다.
- **자동 회전용 자세**
  - 가속도 센서를 5Hz로 읽고 0.5초씩 묶어 받는다. 저역 통과 필터, 45° 경계에 15° 여유, 1초 유지 조건으로 흔들림을 거른다.
  - 1초 유지는 센서가 잰 시각(`SensorEvent.timestamp`)으로 센다. 묶음이 도착한 시각으로 세면 확정이 다음 묶음까지 늦어진다.
  - 돌린 뒤 앱이 새 자세를 확정하기까지 약 1.6~2.1초(필터 약 0.6초 + 유지 1초 + 묶음 0~0.5초). 들고 옮기는 동안 1초 넘게 기울어지면 웹 화면이 잠깐 돌았다 돌아올 수 있다(사용자 결정으로 감수)
  - 누우면 마지막 자세를 유지한다. 마지막으로 센서로 확인한 자세는 앱 전용 저장소에 남겨, 다시 시작하거나 업데이트한 뒤 누워 있어도 그 자세를 쓴다(`orientation_source` "saved"). 진단용 `orientation_state`(ok, flat, waiting, no_sensor)도 상태에 넣는다. 로그 태그 `Homecam`에 센서 등록 결과와 상태 변화를 남긴다.
  - 상태에 `device_orientation`과 `upright_rotation`(영상을 시계 방향으로 돌릴 각도)을 넣는다.
  - 녹화 파일에는 회전 정보를 넣지 않는다(웹이 돌림).
- **과열 관리(HW-01)**: `thermal_status`가 3(심함) 이상으로 30초 이어지면 고화질 인코더를 끈다. 1(약함) 이하로 5분 이어지면 다시 켠다. 끈 동안에는 고화질 이벤트 파일이 생기지 않는다(저화질은 계속).
  - Android 9(API 28)에는 과열 상태 API가 없다. 배터리 온도 45°C 이상을 3, 40°C 이하를 1, 그 사이를 2로 보고 같은 규칙을 쓴다. `thermal_status`는 -1로 보낸다
- **Android 9 지원(Galaxy Note8, PM 결정)**: minSdk 28. API 29부터 있는 기능은 버전으로 나눠 쓴다. Android 10 이상 공기계의 동작은 그대로다
  - 포그라운드 서비스: 9에서는 서비스 종류 없이 시작한다(9에는 종류 제한이 없다)
  - 하드웨어 인코더 판별: 9에서는 코덱 이름으로 판정한다(`OMX.google.`, `c2.android.`로 시작하면 소프트웨어)
  - CBR 거절 뒤: 형식을 새로 만들어 다시 설정한다
  - B프레임: 9에는 끄는 키가 없다. 출력 시각이 거꾸로 가면 B프레임으로 보고 로그(`emits B-frames`)를 남긴다
- **영상통화(CAM-07, VIEW-08)**: 스마트폰 브라우저와 공기계 앱이 집 안에서 WebRTC로 직접 연결한다. RPi는 시그널링만 전달한다.
  - 카메라: 분석용 출력(YUV 640x480)을 15fps로 통화 영상에 넘긴다. 녹화 인코더는 건드리지 않는다.
  - 마이크: 한 곳만 연다. 통화가 시작되면 앱이 직접 연 마이크를 닫고, WebRTC가 연 마이크(VOICE_COMMUNICATION)의 PCM을 받아 같은 AAC 인코더와 소리 감지에 넣는다. 통화가 끝나면 다시 직접 연다.
    - 넘겨받는 틈은 무음으로 채우고, 시각이 0.2초 넘게 어긋나면 실제 시계에 다시 맞춘다(`PtsClock`).
  - 스피커: 통화 중에는 통화 모드로 바꾸고 내장 스피커로 최대 음량을 낸다. 끝나면 되돌린다.
  - 에코: 하드웨어 에코 제거(VOICE_COMMUNICATION)를 쓴다. 없으면 WebRTC 소프트웨어 에코 제거가 대신 동작한다. 잡음 억제는 꺼서 울음소리가 깎이지 않게 한다.
  - 허용이 꺼지면 새 통화만 막고 진행 중인 통화는 유지한다(IFV-04). 허용은 스위치를 켠 뒤 1분이며, 시간은 RPi가 잰다.
- **동작 유지(REL-01, REL-02)**
  - 포그라운드 서비스(camera|microphone), 부분 웨이크락, Wi-Fi 고성능 잠금을 쓴다.
  - 부팅이 끝나면 화면을 띄우고, 화면이 서비스를 시작한다. Android 11부터는 백그라운드에서 시작한 서비스가 카메라를 못 쓰기 때문이다(TBD-13 승인). "다른 앱 위에 표시" 권한이 있어야 한다. 화면 띄우기가 막힐 때를 대비해 "홈캠이 꺼져 있습니다. 눌러서 다시 시작하세요" 알림도 함께 띄우고, 서비스가 시작되면 지운다. 단계마다 진단 기록(`last_auto_start`)을 남긴다.
  - 카메라 오류가 나면 5초, 10초, … 최대 60초 간격으로 다시 시도한다.

## IFC 서버 (공기계 쪽)
- RPi 서버 담당과 합의했고 PM이 확정했다(TBD-02). 자세한 규칙은 [IFC.md](IFC.md)가 기준이다.
- 공기계는 HTTP 서버만 한다. RPi가 항상 요청한다.
- 모든 요청에 `X-Cam-Token` 헤더가 필요하다. 틀리면 401, 토큰을 아직 안 정했으면 503이다. 쿼리 문자열의 토큰은 받지 않는다.
- 시각은 모두 Unix epoch 밀리초다. 오류는 `{"ok":false,"error":"<코드>"}`다.

| ID | 요청 | 응답 |
|---|---|---|
| IFC-01 | `GET /live?q=lq\|hq` | fMP4 스트림(chunked). init 세그먼트 뒤, 키프레임으로 시작하는 조각부터 보낸다. 조각은 0.1초 이하(키프레임 1초 간격은 그대로). 코덱 문자열은 `X-Codecs` 헤더 |
| IFC-02, 05, 08 | `GET /events/stream` | SSE. `status`(연결 직후, 10초마다), `detect`(감지마다, 종류별 1초에 한 번까지), `heartbeat`(5초 동안 보낸 것이 없을 때) |
| IFC-03 | `GET /recordings?q=lq\|hq&from=&to=` | `{"ok":true,"q":"hq","items":[{"id","start_ms","end_ms","bytes","triggers","event_id"}]}` (`triggers`, `event_id`는 hq만) |
| IFC-04 | `GET /recordings/{id}.mp4` | MP4 파일. `Range` 지원(206, 416) |
| IFC-04 | `GET /recordings/{id}/thumb.jpg` | 첫 화면 썸네일(가로 320) |
| IFC-05 | `GET /status` | 상태 JSON(아래) |
| IFC-06 | `GET`/`PUT /call-enable` `{"enabled":true}` | `{"enabled":true}`. 앱 시작 때는 false |
| IFC-07 | `GET`/`PUT /config` | 전체 설정(`version` 포함). `PUT`은 바꿀 필드만 보내도 된다. `version`을 함께 보내면 지금 값과 다를 때 409. 성공하면 `version`이 1 오른다. 틀린 값이면 400과 `out_of_range:<필드>` 같은 코드 |
| IFV-01 | `POST /call/offer` `{"sdp":"..."}` | `{"sdp":"<answer>"}`. 허용 꺼짐 403, 통화 중 409 |
| IFV | `POST /call/hangup` | `{"ok":true}` |
| IFC-12 | `PUT /update/offer` | 앱 새 버전 제안. `{"state":"offered"\|"up_to_date"}` |
| IFC-12 | `PUT /update/apk` | 사람이 공기계에서 승인한 뒤에만 받는다. 크기·SHA-256 확인 뒤 설치 시작 |

- 감지 메시지: `{"type":"motion","seq":12,"ts_ms":1733300000000,"level":37,"event_id":"ev_1733300000000"}`
  - 같은 이벤트 동안은 같은 `event_id`가 종류별로 1초에 한 번까지 온다. 이벤트가 최대 길이(10분)로 나뉘면 새 `event_id`가 된다.
  - RPi는 새 `event_id`이거나 직전에 inactive였을 때만 `*_seq`를 올린다(알림 반복 방지, NOTI-02).
  - `seq`는 종류별로 공기계가 매긴다. 앱이 다시 시작하면 1부터라 RPi 판정에는 쓰지 않는다.
  - `level`은 움직임이면 바뀐 칸 비율(%), 소리면 dBFS다.
- 접근 제한(SECR-02): Wi-Fi 주소와 루프백에만 바인드한다. 허용 IP 목록(비어 있으면 토큰이 맞는 첫 IP = RPi를 기억, 공기계 화면에서 고침. 화면에 돌아올 때 입력칸을 저장된 목록으로 다시 채움, 고치는 중이면 그대로) 밖은 403 `ip_not_allowed`. 같은 IP에서 10분 안에 토큰 5번 실패면 10분 동안 429. 모든 요청을 `files/access.log`(1MB씩 두 판)에 남기고 SSE `access`로 RPi에 보낸다.
- 공기계 화면의 토큰 칸은 가림 표시이고 저장된 토큰을 다시 채우지 않는다(SECR-13). 비워 두고 저장하면 토큰은 그대로다.
- 상태 필드: `app_version`, `build_date`, `device_model`, `uptime_s`, `start_reason`(boot, update, restart, manual), `last_auto_start`(자동 시작 단계 기록), `last_crash`, `battery_temp_c`, `battery_pct`, `plugged`, `thermal_status`, `storage_free_bytes`, `quota_bytes`, `lq_used_bytes`, `hq_used_bytes`, `lq_oldest_ms`, `hq_recording`, `hq_enabled`, `call_enabled`, `call_active`, `lq_fps`, `hq_fps`, `camera_running`, `update_state`, `update_version`, `update_error`
- 설정 필드와 기본값: `core/CamConfig.kt` 참고(화질, 분할 길이, 사전 버퍼, 보관, 감지, `thermal_guard`)

- H.264 설정: 두 인코더 모두 B프레임 없음, 키프레임 1초
  - 저화질(녹화와 실시간): Constrained Baseline 우선, 안 되면 Baseline
  - 고화질(녹화 전용): High 우선, 안 되면 Main
  - 인코더가 실제로 쓴 프로파일은 `X-Codecs`(`avc1.42…` = Baseline 계열)로 확인할 수 있다.
- MP4 녹화 파일은 MediaMuxer가 `moov`를 파일 끝에 둔다. Range 요청으로 재생에는 문제가 없지만, 시작이 늦으면 앞으로 옮기는 방법을 검토한다.

## 빌드
- 도구: AGP 9.5.3(Kotlin 내장), Gradle 9.9.3(래퍼 포함), compileSdk 37, targetSdk 33, minSdk 28. JDK는 Android Studio의 JBR을 쓴다.
- `local.properties`에 SDK 경로가 있어야 한다(시험 앱과 같은 파일).
- 라이브러리: `io.getstream:stream-webrtc-android`(Google libwebrtc 배포판). `arm64-v8a`만 넣는다.
- 버전
  - `versionName`은 저장소 루트 `VERSION` 파일(X.Y.Z)에서 읽는다. 버전을 올릴 때는 이 파일만 고친다.
  - `versionCode` = 주×10000 + 부×100 + 수(예: 0.1.0 → 100). 부·수는 0~99.
  - 빌드 일자(한국 시각, YYYY-MM-DD)는 `BuildConfig.BUILD_DATE`에 들어간다.
  - 앱 화면 제목 아래와 `/status`의 `app_version`, `build_date`에 나온다.

```powershell
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat assembleDebug
```
- 결과물: `app/build/outputs/apk/debug/app-debug.apk` (약 15MB)

### 서명 키(OPS-09)
- 앱 업데이트는 같은 서명 키로 서명한 APK만 설치된다. 키가 바뀌면 공기계에서 앱을 지우고 다시 깔아야 하고, 녹화·설정·토큰이 지워진다.
- 지금 공기계 앱을 서명한 키(이 PC의 Android 디버그 키)를 그대로 쓴다. 새 키를 만들지 않는다.
- 키 파일과 비밀번호는 저장소에 두지 않는다. 빌드는 아래 값을 `android-app/local.properties`(커밋 안 됨)나 `~/.gradle/gradle.properties`에서 읽는다.
  - `homecam.signing.storeFile`(키 파일 경로), `homecam.signing.storePassword`, `homecam.signing.keyAlias`, `homecam.signing.keyPassword`
  - 값이 없거나 키 파일이 없으면 빌드가 멈춘다. 다른 키로 조용히 서명하지 않게 하려는 것이다(PM 결정).
  - 새 PC에서 빌드할 때는 보관해 둔 키 파일을 저장소 밖에 두고 위 값을 먼저 적는다.
- 이 PC에는 키 파일을 사용자 폴더 아래 홈캠 전용 폴더에 복사해 두고 `local.properties`에 적었다. 다른 PC에서 빌드하거나 PC를 바꿀 때를 대비해 키 파일을 USB 같은 곳에 따로 보관한다.
- 서명 키 지문 확인(공기계에 깔린 앱과 같은지)
  ```powershell
  & "C:\Program Files\Android\Android Studio\jbr\bin\keytool.exe" -list -v -keystore <키 파일> -alias androiddebugkey
  ```

### 업데이트 묶음 만들기(OTA, release 빌드)
```powershell
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat :app:otaPackage
```
- OTA 묶음은 release 빌드다(SECR-03). debuggable이 아니어서 adb `run-as`로 토큰·설정·녹화를 읽을 수 없다.
- debug와 같은 키로 서명하므로 debug로 깔린 공기계에 그대로 업데이트되고 데이터가 유지된다(에뮬레이터에서 debug 위에 release 설치, 설정·토큰 유지 확인).
- 개발·시험은 지금처럼 `assembleDebug`·`installDebug`를 쓴다. 운영 공기계에 debug를 다시 깔면 run-as가 다시 열리므로 운영에는 OTA(release)만 쓴다.
- 결과물: `app/build/ota/homecam-<버전>.apk`와 `homecam-<버전>.json`(`version`, `version_code`, `build_date`, `size`, `sha256`)
- 두 파일을 RPi에 올린다. 올리는 방법은 `rpi-server/README.md`를 따른다.
- 버전을 올리지 않고 만든 APK는 공기계가 "최신"으로 보고 받지 않는다. `VERSION`을 먼저 올린다.

## 단위 시험
```powershell
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat testDebugUnitTest
```
- 결과 보고서: `app/build/reports/tests/testDebugUnitTest/index.html`
- 현재 81개 모두 통과한다.

| 시험 파일 | 확인하는 것 |
|---|---|
| `CoreTest.kt` | 설정 기본값(64GB, 7일)과 검사, 녹음 켜기/끄기 설정, 음성 시각 다시 맞추기, 녹화 이름 규칙, 색인, 보관 정책(일수, 화질별 한도, 최소 여유), 사전 버퍼, 움직임·소리 감지, 이벤트 묶기, 과열 관리(배터리 온도 판정 포함), 소프트웨어 코덱 이름 판정, 모델 짧은 이름 |
| `RecorderTest.kt` | 저화질 60초 분할, 고화질 이벤트가 감지 5초 전 키프레임부터 시작, 이벤트 ID, 사전 버퍼가 없을 때, 영상 없는 이벤트 |
| `Fmp4Test.kt` | Annex-B 변환, init 세그먼트 구조, 조각의 오프셋·길이, 조각 길이 상한(0.5초 설정, 기본 0.1초)과 키프레임 표시 |
| `ApiTest.kt` | 실제 소켓으로 토큰 확인, 설정 부분 변경·version 충돌·오류, 통화 허용과 offer, 녹화 목록(event_id), Range 다운로드, 경로 조작 차단, SSE, 스트림이 열린 채 서버를 멈춰도 앱이 죽지 않음, 실시간 스트림이 키프레임 조각부터 시작, 앱 업데이트 제안 검사와 APK 받기(사람 승인 전 거절, 해시 불일치 거절, 1MB 넘는 본문 스트림), 새 시청자가 붙을 때 키프레임 요청 호출, 렌즈 목록과 `lens_id`·`zoom` 검사(없는 렌즈, 범위 밖 줌, 렌즈만 바꿀 때 줌 맞춤, 시험 중 503), 초점 방식 검사(지원하지 않는 방식 거절, 렌즈만 바꾸면 auto로) |
| `LensTest.kt` | 렌즈 목록 순서·종류·배율·기본 렌즈, 설정한 렌즈가 없거나 막혔을 때 기본 렌즈로, 저장 목록의 기기·버전 키, 크기 목록 정렬과 JSON |
| `OrientationTest.kt` | 가속도 값으로 자세 계산, 90° 단위 반올림과 경계 여유, 유지 시간(기본 1초) 전에는 안 바뀜, 유지 시간은 센서 시각으로 셈, 누우면 유지, 진단 상태(waiting·flat·ok), 저장한 자세를 센서 확인 전까지 쓰기, 후면·전면 회전 각도 |
| `AccessTest.kt` | 허용 IP(첫 인증 IP 기억, 다른 IP 403, 루프백 허용), 토큰 5번 실패 뒤 10분 차단과 해제, 접속 기록에 토큰·쿼리 없음, 녹화 ID 경로 조작 거절(SECR-15) |
| `RecoveryTest.kt` | 비정상 종료 뒤 다시 시작 간격(되풀이되면 늦춤), 연결 처리 중 예외가 앱 밖으로 새지 않음 |
| `FocusTest.kt` | 화면↔프레임 좌표 회전 변환, 스트림 가로세로비 크롭 반영, AF 영역이 화각 안에 있음, 렌즈별 지원 방식, 설정 검사와 저장, 렌즈 JSON(저장 파일에는 초점 지원 제외) |
| `UpdateTest.kt` | 앱 업데이트 버전 번호 계산(빌드와 같은지), 제안·요청·받기·실패 상태 변화, 받은 파일의 길이·SHA-256 확인 |

## 공기계에 설치하기
1. 공기계에서 USB 디버깅을 켜고 PC에 연결한다(시험 앱 README와 같음).
2. 설치한다.
   ```powershell
   $env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat installDebug
   ```
3. 앱을 열고 "설치 점검"을 모두 채운다.
   - 권한 허용(카메라, 마이크, 알림)
   - 배터리 최적화 예외 요청
   - 다른 앱 위에 표시 허용(자동 시작용)
   - 출처를 알 수 없는 앱 설치 허용(앱 업데이트용)
4. 토큰을 넣고 저장한다. RPi에 넣은 값과 같아야 한다. 16글자 이상의 임의 값으로 하고 다른 곳에 쓰지 않는다.
5. **시작**을 누른다. 한 번 시작하면 재부팅 뒤에도 자동으로 시작한다. **중지**를 누르면 자동 시작도 꺼진다.
   - 앱이 비정상 종료되면 "앱이 중지됨" 대화상자 없이 바로 끝내고 다시 시작한다. 시스템 재시작(보통 수 초)과 앱 감시 알람(종료 10초 뒤, 10분 안에 되풀이되면 5분 뒤, 평소 15분마다 확인)이 함께 살린다. 알람은 Android가 몇 분 늦출 수 있다
   - 앱을 강제 중지하면 감시 알람도 지워진다. 다시 **시작**을 눌러야 한다
6. 공기계 설정에서 직접 할 것
   - 배터리 → 배터리 보호(충전 제한) 켜기(HW-01)
   - 배터리 → 백그라운드 사용 제한 → "사용하지 않는 앱을 절전 상태로 전환" 끄기, 이 앱을 "절전 예외 앱"에 넣기(REL-02)
   - 화면 잠금(PIN)은 켠다(사용자 결정). 재부팅하면 잠금을 한 번 풀어야 자동 시작된다(잠금 전에는 앱이 뜨지 않음)
   - 이 앱의 알림 허용("눌러서 시작" 알림)
   - 공유기에서 공기계 주소를 DHCP 예약으로 고정(IFC-10, [IFC.md](IFC.md))

**PC에서 빠르게 확인하기** (공기계와 같은 네트워크. 주소와 토큰은 직접 넣는다)
```powershell
curl.exe -H "X-Cam-Token: <토큰>" http://<공기계 주소>:8080/status
```
```powershell
curl.exe -N -H "X-Cam-Token: <토큰>" http://<공기계 주소>:8080/events/stream
```
```powershell
curl.exe -H "X-Cam-Token: <토큰>" "http://<공기계 주소>:8080/recordings?q=lq"
```
```powershell
curl.exe -H "X-Cam-Token: <토큰>" http://<공기계 주소>:8080/live?q=lq -o live.mp4
```

## 앱 업데이트(CAM-10, IFC-12)
- 새 버전 APK를 RPi에 올리면, RPi가 공기계에 새 버전을 알린다. 공기계에 알림과 "업데이트할까요?" 확인 창이 뜬다.
- 사람이 공기계에서 **업데이트**를 눌러야만 RPi가 APK를 보낸다. 자동 설치는 없다. **나중에**를 누르면 앱 화면의 **업데이트 확인**이나 알림으로 다시 열 수 있다. 6시간마다 다시 묻는다.
- 공기계는 받은 파일의 크기·SHA-256과 패키지 이름·버전·서명 키를 확인한 뒤 Android 설치 확인 창을 띄운다. 여기서 한 번 더 **업데이트**를 누른다.
  - Google Play Protect가 "앱 검사 권장" 창을 띄울 수 있다. 처음 보는 앱이라서다. 어떻게 할지는 사람이 정한다.
  - 서명 키 확인: Android 10 미만은 받은 APK 파일의 `signingInfo`를 채우지 않아 예전 방식(`GET_SIGNATURES`)으로 읽는다(AVD API 28에서 같은 키도 `update_bad_signature`로 거절되던 문제). 다른 키로 서명한 APK는 그대로 거절한다
- 설치가 끝나면 앱이 스스로 다시 시작하고 녹화를 이어 간다(에뮬레이터에서 약 3초). 설치 중 녹화와 실시간 보기가 잠깐 멈춘다.
- 진행 상태는 앱 화면 "설치 점검"의 업데이트 줄과 `/status`의 `update_state`에서 볼 수 있다. 실패 코드는 [IFC.md](IFC.md) IFC-12 참고
- 앱을 지울 때는 Android가 "앱 데이터 유지"를 묻는다(`hasFragileUserData`). 녹화까지 남는지는 RT-51에서 확인한다.

## 실기기 시험 체크리스트
공기계가 준비되면 위에서부터 차례로 한다. PM이 사용자와 함께 진행하고, 결과는 항목 ID별로 PM에게 남긴다.
- 합격 기준을 못 넘기면 그 자리에서 멈추고 결과(로그, 파일, `/status` 기록)를 앱 담당에게 넘긴다. 뒤 단계는 앞 단계가 합격한 뒤에 한다.
- 기준 수치는 PM이 승인한 1차 기준이다. 첫 실기기 시험 결과를 보고 PM이 조정할 수 있다.

```mermaid
flowchart LR
  P["준비<br/>RT-00"] --> S1["1단계: 시험 앱<br/>RT-01·02"]
  S1 --> S2["2단계: 홈캠 앱 기본<br/>RT-10~14"]
  S2 --> D["감지<br/>RT-20·21"]
  D --> L["실시간<br/>RT-30·31"]
  L --> C["영상통화<br/>RT-40~43"]
  C --> B["재부팅·업데이트<br/>RT-50·51"]
  B --> N["장시간<br/>RT-60"]
```

### 준비
- [ ] **RT-00 준비**
  - 공기계: 배터리 보호(85% 제한) 켜고 충전기 연결, 화면 잠금 없음, 자동 시간 켬
  - PC: `adb`로 공기계가 보임, 공기계와 같은 Wi-Fi
  - 시험 중 `/status`를 10초마다 기록해 둔다. 주소와 토큰은 직접 넣는다.
    ```powershell
    while ($true) { $s = curl.exe -s -H "X-Cam-Token: <토큰>" http://<공기계 주소>:8080/status; "$(Get-Date -Format s) $s" | Add-Content status-log.txt; Start-Sleep 10 }
    ```

### 1단계: 시험 앱으로 두 화질 동시 인코딩(RISK-01)
절차와 결과 파일은 `prototypes/dual-encode-test/README.md`를 따른다.
- [ ] **RT-01 60분 시험**
  - 합격: 두 인코더 평균 29fps 이상, 25fps 미만 구간이 연속 30초 이상 없음, 두 인코더 `hw=true`, `thermal_status` 2 이하, 배터리 42℃ 이하, 두 파일 재생되고 소리가 맞음
- [ ] **RT-02 8시간 시험(밤새)**
  - 합격: RT-01 기준을 8시간 내내 유지. 저화질 크기가 시간당 약 0.22GB 수준
  - 불합격이면 시험 앱 README의 조정 순서(720p → 15~20fps → …)대로 PM이 정한다. 2단계로 넘어가지 않는다.

### 2단계: 홈캠 앱(RISK-01 2단계, RISK-08)
설치와 설정은 위 "공기계에 설치하기"를 따른다. 기본 설정으로 시작한다.

**기본 녹화**
- [ ] **RT-10 카메라 출력 3개**
  - 방법: **시작**을 누르고 화면의 상태 문구와 `/status`를 본다.
  - 합격: `camera_running`이 true, 오류 없음. `session_config_failed`가 나오면 불합격(알려진 위험 1번)
- [ ] **RT-11 두 화질 fps**
  - 방법: 10분 동안 `/status` 기록
  - 합격: `lq_fps`, `hq_fps` 모두 29 이상
- [ ] **RT-12 저화질 녹화 파일**
  - 방법: 10분 뒤 파일을 가져와 재생한다.
    ```powershell
    adb pull /sdcard/Android/data/com.homecam.cam/files/rec/ ./rec/
    ```
  - 합격: 60초 파일이 빈틈없이 이어짐(앞 파일 끝 시각 = 다음 파일 시작 시각), 모두 재생됨, 카메라 앞에서 손뼉을 쳤을 때 소리와 영상이 맞음, 파일 하나가 약 4MB(0.5Mbps + 음성). 에뮬레이터에서는 약 7.6MB(약 1Mbps)였다
- [ ] **RT-13 사전 버퍼와 고화질 이벤트 파일**
  - 방법: 30초 동안 아무도 없게 한 뒤 카메라 앞에서 손을 흔들고 나간다. 1분 뒤 파일을 가져온다.
  - 합격: 고화질 파일 1개가 생기고, 손이 보이기 약 5초 전부터 시작해 마지막 움직임 약 10초 뒤에 끝남. 파일 이름 원인이 `m`
- [ ] **RT-14 해상도와 영상 방향**
  - 방법: 공기계를 실제로 둘 방향으로 놓고, 녹화 파일·실시간·통화 화면을 본다.
  - 합격: 고화질 1920x1080, 저화질 720x480(기본. 예전 기본 848x480은 Galaxy S21 Ultra가 지원하지 않음). 녹화·실시간·통화 영상이 바로 서 있음. 누워 있으면 회전 보정을 넣는다(알려진 위험의 회전 보정)

**감지**
- [ ] **RT-20 움직임 감지**
  - 방법: 사람이 카메라 앞을 3번 지나감. 이어서 빈 방(조명 켬·끔 1번씩 포함)으로 1시간
  - 합격: 3번 모두 감지(`/events/stream`의 `detect`). 빈 방 1시간 잘못된 감지 2번 이하, 조명 켬·끔에 감지되지 않음
- [ ] **RT-21 소리 감지**
  - 방법: 공기계에서 2m 떨어져 손뼉 3번, 스마트폰으로 아기 울음 소리를 보통 음량으로 10초 재생
  - 합격: 둘 다 감지. 조용한 방 1시간 잘못된 감지 2번 이하. 아니면 `sound_threshold_dbfs`를 조정해 다시 하고 값을 기록

**실시간**
- [ ] **RT-30 실시간 지연**
  - 방법: RPi 웹 화면에서 저화질 실시간 시청. 카메라 앞에 초 단위 시계를 두고 화면과 비교
  - 합격: 지연 1~2초(VIEW-03), 10분 동안 끊김 없음
- [ ] **RT-31 고화질 실시간 부하**
  - 방법: 스마트폰 2대가 RPi를 거쳐 고화질(`q=hq`)로 10분 시청. 그동안 `/status` 기록과 RPi `top` 확인
  - 합격: `lq_fps`·`hq_fps` 29 이상 유지, 시청 화면 끊김 없음, RPi CPU 평균 70% 이하(RISK-04)

**영상통화**
- [ ] **RT-40 양방향 통화**
  - 방법: 허브 스위치로 통화 허용 → 1분 안에 스마트폰에서 통화
  - 합격: 영상·음성이 양쪽으로 오감, 스마트폰 목소리가 공기계 스피커로 들림, 통화 중에도 저화질 파일이 계속 생김. 허용이 꺼진 뒤 새 통화는 403, 진행 중 통화는 유지(IFV-04)
- [ ] **RT-41 마이크 넘겨받기**
  - 방법: 통화 시작 전 1분 ~ 끝난 뒤 1분이 들어간 저화질 파일을 재생. 통화 중 손뼉 3번
  - 합격: 통화 시작·끝에서 무음 1초 이내, 손뼉 소리와 영상이 맞음, 통화 중 손뼉이 소리 감지됨
- [ ] **RT-42 반향(에코)**
  - 방법: 공기계와 같은 방, 공기계 스피커 최대 음량. 스마트폰 쪽 사람이 다른 방에서 문장 5개를 말함
  - 합격: 스마트폰 쪽에서 자기 목소리 되울림이 들리지 않거나 아주 작음. 들리면 음량 단계를 낮춰 다시 하고 괜찮은 단계를 기록
- [ ] **RT-43 통화 부하 10분**
  - 방법: 통화 10분 동안 `/status` 기록, 끝나기 직전 메모리 확인
    ```powershell
    adb shell dumpsys meminfo com.homecam.cam
    ```
  - 합격: 녹화 fps 29 이상 유지, `thermal_status` 2 이하, 통화 영상이 멈추지 않음. 메모리 값은 기록만 한다.

**동작 유지**
- [ ] **RT-50 재부팅 자동 시작**
  - 방법: 앱이 돌고 있는 상태에서 공기계를 재부팅한다. 손대지 않는다.
  - 합격: 재부팅을 시작한 때부터 3분 안에 `/status`가 응답하고 `camera_running` true, RPi 상태 화면에서 공기계 연결됨. 3번 반복해 모두 성공
- [ ] **RT-51 앱 업데이트**
  - 방법: `VERSION`을 올려 `otaPackage`로 만든 APK를 RPi에 올린다. 공기계 확인 창에서 한 번은 **나중에**, 다음에는 **업데이트**를 누른다. 내용을 바꾼 APK(해시 다름)도 한 번 올려 본다.
  - 합격: 웹 상태 탭에 새 버전 있음 표시. **나중에**면 설치 안 됨. **업데이트**면 설치 뒤 3분 안에 `/status`의 `app_version`이 새 버전, `camera_running` true. 녹화 목록·설정·토큰이 그대로. 해시가 다른 파일은 설치 안 됨(`update_mismatch`)
- [ ] **RT-60 화면 끔 장시간**
  - 방법: 화면을 끄고 설치할 자리에 두고 8시간(밤새). `/status` 기록
  - 합격: 서비스가 계속 돎(저화질 파일이 빠짐없이 이어짐), `thermal_status` 2 이하, 배터리 42℃ 이하. 과열 보호로 고화질이 꺼진 적이 있으면 시각을 기록

## 에뮬레이터 종단 시험
실기기 전에 이 PC에서 실제 앱 ↔ RPi 서버 ↔ 브라우저를 이어 본다(2026-12-04에 한 번 했다).
- 구성
  - AVD(x86_64, API 37). 앱은 arm64만 넣지만 이미지의 arm64 번역으로 돈다. 뒤 카메라는 가상 장면이다.
  - PC에서 앱으로: `adb forward tcp:<PC 포트> tcp:8080`. RPi 설정 `camera.base_url`을 그 주소로 둔다(개발 설정 파일에만).
  - RPi 서버: `rpi-server/README.md` 3장과 4.4절(HTTPS). 영상통화는 머리 없는 Chrome(가짜 카메라·마이크, 개발 인증서 공개키만 신뢰)
  - 움직임은 `adb emu rotate`로 가상 장면을 돌려 일으킨다.
- 에뮬레이터로 볼 수 없는 것: 성능·발열, RPi 3B 부하, 카메라 화질, 실제 소리, 에코. 실기기 체크리스트에서 본다.
- 그때 결과: 상태·SSE·끊김 판정, 실시간 두 화질, 녹화·사전 버퍼·재생, 움직임 감지와 허브 상태, 영상통화(양방향, 허용 끝난 뒤 유지, 통화 중 녹화), 용량 정리 모두 통과

## 알려진 위험과 남은 일
- **카메라 출력 3개 동시 사용**: 시험 앱은 2개였다. 분석용 YUV를 더하면 기기에 따라 세션 구성이 실패할 수 있다. 실패하면 분석 해상도를 낮추거나 저화질 인코더 입력을 분석에 함께 쓰는 방법으로 바꾼다.
  - AVD API 28(x86_64)에서는 출력 3개로 세션을 만들면 에뮬레이터 자체가 꺼지거나 멈췄다. 기본 카메라 앱과 출력 2개(분석용을 뺀 시험 빌드)는 정상이었다. 에뮬레이터 카메라의 한계로 보고, Note8 실기에서 출력 3개가 되는지 먼저 본다
- **통화 중 녹화 소리**: 통화 중에는 에코 제거가 걸린 통화용 마이크 소리가 녹화된다. 평소(CAMCORDER)와 음색·음량이 다를 수 있어 소리 감지 문턱을 실기기에서 확인한다.
- **통화 에코**: 공기계 스피커를 최대 음량으로 쓰므로 에코 제거가 충분한지 실기기에서 확인한다. 부족하면 음량을 낮추는 설정을 더한다.
- **통화 영상 인코더**: WebRTC가 세 번째 영상 인코더를 쓴다(하드웨어가 없으면 소프트웨어 VP8). 녹화 두 개와 동시에 돌 때의 부하와 발열을 확인한다.
- **크기**: WebRTC 네이티브 라이브러리가 APK에서 약 11.5MB(arm64만)다. 통화 중 메모리는 실측이 필요하다.
- **통화 영상 화질**: 분석 프레임 640x480 15fps를 쓴다. 회전 보정은 아직 없다(공기계를 놓는 방향이 정해지면 맞춘다).
- 과열로 고화질을 끈 동안의 이벤트는 고화질 목록에 남지 않는다. 타임라인 꺾쇠가 필요하면 이벤트 기록을 따로 둔다.
- **영상·음성 시각**: 음성 시각은 인코더 영상 시각과 같은 시계로 맞춘다. 카메라 정보가 알려 주는 시계를 믿지 않고, 첫 영상 패킷과 비교해 정한다. 기기가 인코더로 가는 영상 시각을 MONOTONIC으로 바꾸는 경우가 있기 때문이다(S21 Ultra). 음성은 마이크 타임스탬프로 마이크 지연을 반영하고, 표본 수와 실제 시각이 80ms 넘게 벌어지면 다시 맞춘다.
- 녹화는 앱 전용 폴더(`Android/data/com.homecam.cam`)에 있어 앱을 지우면 함께 지워진다. 앱을 지울 때 "데이터 유지"를 고르면 남을 수 있다(RT-51에서 확인).
- **앱 업데이트 설치 확인 창**: 설치 확인 창은 앱 화면이 앞에 있을 때 뜬다. 화면이 꺼져 있거나 다른 앱이 앞에 있으면 막힐 수 있다(`update_confirm_blocked`). 그때는 앱을 열고 다시 승인한다.
