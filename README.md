# 공기계 홈캠

쓰지 않는 휴대폰(공기계)을 카메라로 쓰는 집 안 홈캠·베이비 모니터다.

- 공기계: 카메라로 쓰는, 사용하지 않는 휴대폰
- 스마트폰: 영상을 보는 사용자의 휴대전화

## 1. 이 프로젝트는
- 실시간 보기: 스마트폰 브라우저로 영상과 소리를 본다(지연 목표 1~2초). 여러 사람이 함께 볼 수 있다
- 녹화와 타임라인: 저화질은 항상 녹화하고, 이벤트 때는 고화질로 남긴다. 타임라인에서 빠르게 훑어본다
- 움직임·소리 감지: 공기계 앱이 감지하고 RPi가 이벤트로 정리한다
- SmartThings 연동: 감지 결과와 연결 이상이 SmartThings 기기로 보여서 알림과 루틴에 쓸 수 있다
- 양방향 영상통화: SmartThings "영상통화 허용" 스위치를 켜면 1분 동안 스마트폰 브라우저에서 공기계로 통화할 수 있다
- 집 안에서만 동작한다. 영상은 집 밖으로 나가지 않고, SmartThings에는 상태값만 간다

## 2. 전체 구성

```mermaid
flowchart LR
  subgraph HOME[집 안 네트워크]
    CAM["공기계 앱<br/>Galaxy S20 Ultra, Android 13"]
    RPI["RPi 서버<br/>Raspberry Pi 3B+, Raspberry Pi OS Lite<br/>센서 수집기와 같이 씀"]
    PHONE["스마트폰 브라우저<br/>Android, Chrome"]
    HUB["SmartThings 허브<br/>Aeotec Smart Home Hub v3<br/>홈캠 Edge 드라이버"]
  end
  CLOUD["SmartThings 앱·클라우드"]

  RPI -- "HTTP: 실시간 영상, 녹화, 이벤트(IFC)" --> CAM
  PHONE -- "HTTPS: 웹 화면, 타임라인" --> RPI
  PHONE <-. "WebRTC 영상통화(직접 연결)" .-> CAM
  HUB -- "HTTP: 상태 조회, 통화 허용(IFH)" --> RPI
  HUB <--> CLOUD
```

- 공기계 앱은 촬영, 두 화질 동시 인코딩, 감지, 녹화 저장을 맡는다
- RPi 서버는 웹 화면, 영상 중계, 이벤트 판정, 허브 중계를 맡는다. 녹화는 저장하지 않는다
- 영상통화는 스마트폰과 공기계가 직접 연결한다. RPi는 연결 신호만 전달한다
- 자세한 구성품과 역할: [docs/design.md](docs/design.md) 1장

## 3. 폴더 안내

| 폴더 | 내용 | 안내 |
|---|---|---|
| `android-app/` | 공기계 홈캠 앱(Kotlin) | [README](android-app/README.md) |
| `rpi-server/` | RPi 서버(Python 표준 라이브러리), 공기계 시뮬레이터, 배포 스크립트 | [README](rpi-server/README.md) |
| `edge-driver/` | Aeotec 허브 v3용 SmartThings Edge 드라이버(Lua) | [README](edge-driver/README.md) |
| `prototypes/dual-encode-test/` | 공기계 두 화질 동시 인코딩 시험 앱(RISK-01) | [README](prototypes/dual-encode-test/README.md) |
| `docs/` | 요구사항, 설계, 변경 내역 | 8장 |

## 4. 장비 없이 PC에서 해 보기
- RPi 서버와 공기계 시뮬레이터를 Windows PC에서 띄우고 브라우저로 웹 화면을 연다
- 준비물: Python 3.11 이상. 녹화 재생과 실시간 영상까지 보려면 ffmpeg
- 절차: [rpi-server/README.md](rpi-server/README.md) "3. 이 PC(Windows)에서 실행"
- 시험 방법(자동 시험, 웹 화면, HTTPS, 영상통화): 같은 문서 "4. 시험 방법"

## 5. 설치 순서

```mermaid
flowchart TD
  A["1. RPi 준비와 서버 설치<br/>rpi-server 5장"] --> B["2. 공기계 앱 설치와 연결<br/>android-app"]
  B --> C["3. 허브 Edge 드라이버 설치<br/>edge-driver"]
  A --> D["4. 스마트폰에 CA 인증서 설치<br/>rpi-server 6장"]
  C --> E["5. 동작 확인"]
  D --> E
```

1. RPi 준비와 서버 설치: [rpi-server/README.md](rpi-server/README.md) "5. RPi 배포 절차"
   - OS 설치, 공유기 DHCP 예약(RPi·공기계·허브), SSH, 설치, ufw 켜기, 설정, 인증서 만들기, 서비스 확인
2. 공기계 앱 설치와 연결: [android-app/README.md](android-app/README.md) "공기계에 설치하기"
3. 허브 Edge 드라이버 설치: [edge-driver/README.md](edge-driver/README.md) "설치 절차 (사용자가 PC에서 직접)"
4. 스마트폰에 CA 인증서 설치(가족 스마트폰마다 한 번): [rpi-server/README.md](rpi-server/README.md) "6. 가족 Android 스마트폰에 CA 설치"
   - 인증서 기간과 갱신: 같은 문서 "7. HTTPS 인증서 기간과 갱신"
5. 동작 확인
   - 공기계 실기기 시험: [android-app/README.md](android-app/README.md) "실기기 시험 체크리스트"
   - 허브 확인: [edge-driver/README.md](edge-driver/README.md) "확인 방법 (logcat)"

## 6. 버전
- 단일 기준: 저장소 루트 [`VERSION`](VERSION) 파일
- 태그: `v<버전>`(예: `v0.2.0`)
- 구성요소별 표기 위치(CFG-05, OPS-08)

| 구성요소 | 버전·빌드 일자가 보이는 곳 |
|---|---|
| 공기계 앱 | 앱 화면 제목 아래, 상태 응답 `/status`의 `app_version`·`build_date` |
| RPi 서버 | 시작 로그, 웹 "상태" 탭 맨 아래, `GET /api/system`의 `version`·`build_date` |
| Edge 드라이버 | 드라이버 시작 로그, 기기 시작 로그, 기기 정보의 모델명 |

- 웹 "상태" 탭의 공기계 카드에는 공기계 앱 버전이 따로 보인다
- 버전별 변경: [docs/changelog.md](docs/changelog.md)

## 7. 지금 상태
- 확인된 것(PC)
  - 공기계 앱: 빌드와 단위 시험
  - RPi 서버: 자동 시험, HTTPS, 브라우저 영상통화(시뮬레이터 상대)
  - Edge 드라이버: 스텁 시험, RPi 서버와의 연동 시험
- 확인된 것(에뮬레이터 종단 시험: 에뮬레이터의 공기계 앱 + PC의 RPi 서버 + 브라우저)
  - 실시간 두 화질, 상시 녹화와 이벤트 녹화, 타임라인 재생
  - 움직임 감지가 허브 상태에 반영, 연결 끊김 판정
  - 양방향 영상통화(허용 시간이 끝나도 통화 유지, 통화 중 녹화 계속)
  - 소리 감지는 문턱을 낮췄을 때만 확인
  - Edge 드라이버 연동 시험을 실제 공기계 앱 상대로 실행(일부 항목은 에뮬레이터 한계로 건너뜀)
  - 결과: [docs/design.md](docs/design.md) 8.2절
- 실기기에서 확인할 것
  - 공기계 동시 인코딩과 홈캠 앱 시험(RT-00~RT-60, [docs/design.md](docs/design.md) 8.1절)
  - 성능·발열, RPi 부하(실제 공기계 연결 상태. 시뮬레이터 시험은 코어 1개 1200MHz에서 통과), 화질, 영상 방향(에뮬레이터에서 90도 누움), 실제 소리와 에코
  - 허브에 드라이버 설치와 동작(RISK-02, RISK-05)
  - 스마트폰 CA 설치
- 실기기 시험 뒤 정할 것: 사생활 모드 스위치를 별도 컴포넌트로 둘지 자식 기기로 만들지(TBD-17)
- 자세한 진행: [docs/changelog.md](docs/changelog.md)

## 8. 문서
- 요구사항: [docs/requirements.md](docs/requirements.md)
- 설계: [docs/design.md](docs/design.md)
- 변경 내역: [docs/changelog.md](docs/changelog.md)
- 공기계 ↔ RPi 인터페이스(유일한 기준): [android-app/IFC.md](android-app/IFC.md)
- RPi 서버 기술 선택: [rpi-server/TECH.md](rpi-server/TECH.md)
