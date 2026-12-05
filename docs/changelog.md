# 개발 변경 내역

날짜별로 결정, 인터페이스 변경, 시험 결과, 새 파일을 기록한다. 최신 날짜가 위에 온다.
요구사항(`requirements.md`)과 설계(`design.md`)를 바꾸면 해당 버전을 함께 적는다.

출처 표기: [주]/[PM] = "[PM] 공기계 홈캠 개발" 세션(이전 이름 "Galaxy S20U 홈캠 설정"), [RPi] = "[개발] 홈캠 RPi 서버 구현" 세션, [앱] = "홈캠 공기계 안드로이드 앱 구현" 세션, [드라이버] = "홈캠 SmartThings Edge 드라이버 구현" 세션, [수집기] = "[PM] SmartThings 센서 데이터 분석기 개발" 세션, [문서] = 문서 담당 세션, [사용자] = 사용자 직접

## 2026-12-05

### 웹 실시간 재생 위치 정책 (design d57, RPi 담당)
- [RPi] 재생 위치를 받은 끝보다 1.0초 뒤에 둠(처음 연결·재연결도 같음). 1.8초 넘게 밀리면 1.1배로 따라잡고, 4초 넘을 때만 건너뜀. 받은 구간 사이 빈틈은 다음 구간으로 넘어감. 전에는 1.5초 넘으면 "끝 − 0.3초"로 건너뛰어 자주 멈칫거렸음
- [RPi] 실시간 지연이 약 0.3초 늘 수 있음(VIEW-03 안). PC 시험에서 멈춤 1번 → 0번, 최소 버퍼 0.19초 → 0.45초. 실제 공기계 확인은 진행 중

### 공기계 앱 업데이트 (requirements v35, design d56)
- [사용자][PM] 공기계 앱은 새 버전이 있으면 "업데이트할까요?"를 묻고 사람이 공기계에서 승인해 설치함. 자동 설치 없음. RPi가 버전 정보(버전, 빌드 일자, 크기, SHA-256)와 APK를 제공하고, 웹 상태 탭에 새 버전 있음을 표시. 서명 키는 고정(저장소 밖). 설치 중 녹화 잠깐 멈춤 허용. CFG-06(권장), CAM-10, SRV-10, IFC-12, FLOW-08, OPS-09, RT-51. 인터페이스 이름은 앱·RPi 담당이 정함

### 실시간 조각 0.1초 (design d55, 앱 담당)
- [앱] IFC-01 실시간 조각 길이를 0.5초 이하에서 0.1초 이하(30fps에서 3프레임)로 줄임. 합의 상한 0.5초는 그대로. 실제 공기계에서 영상이 약 0.5초마다 몰려 오고 가끔 0.75초까지 밀렸음(PM 측정)
- [앱] 에뮬레이터에서 RPi 중계를 거친 데이터 간격 최대 0.16초, 0.3초 초과 0번. 음성 입력 블록을 100ms에서 AAC 한 프레임(약 21ms)으로 줄임(내부 구현)
- [앱] `android-app/README.md` 머리의 공기계 표기를 Galaxy S21 Ultra, Android 14로 고침
- [앱] 공기계 앱 안의 시청자별 대기 조각 수를 16에서 80으로 늘림(내부 구현). 조각이 짧아져도 버퍼 길이는 약 8초로 같음. 설계에는 적지 않음

### 웹 영상 화면 회전 (requirements v34, design d54)
- [사용자][PM] 웹 설정에 화면 회전(0°·90°·180°·270°)을 넣음. 표시만 돌리고 녹화 파일은 그대로, 설정은 RPi에 두어 가족 모두 같게 봄. 실시간·타임라인 재생·크게 보기 모두, 90°·270°는 세로 비율. 영상통화 화면 적용은 RPi 담당이 정함. VIEW-10(권장), WEB-09, RT-34

### 웹 영상 크게 보기 (requirements v33, design d53)
- [사용자][PM] 웹 영상 화면에 시네마 뷰(페이지 안에서 폭을 꽉 채우고 주변을 어둡게)와 전체 보기(브라우저 전체 화면, 두 번 눌러 들어가고 나옴, 스마트폰은 가로로 채움)를 넣음. 실시간과 타임라인 재생 모두. VIEW-09(권장), WEB-08, RT-33. 구현은 RPi 담당

### 공기계 기종 바로잡음과 실제 공기계 연결 (design d51)
- [사용자][PM] 실제 공기계는 Galaxy S21 Ultra, Android 14. 설계 문서와 루트 README의 기종·Android 버전을 고침
- [PM] 공기계 앱 0.3.0을 실제 공기계에 설치하고 RPi와 이벤트 스트림 연결을 확인함. PC 브라우저 실시간 영상 지연은 사용자 체감 약 1초

### 코어 1개 1400MHz 추후 시험 (requirements v32, design d50)
- [사용자][PM] 코어 1개 1400MHz도 추후 시험함(RT-32). 센서 프로젝트가 전원·온도 시험 뒤 홈캠 RT-31 재시험과 24시간 관찰을 하고, 70℃ 소프트 제한 재발 여부를 같이 봄. 운영값은 1200MHz 그대로
- [수집기][PM] RT-32 온도 참고: 1200MHz에서도 60~63℃라 기본 소프트 제한이면 1400MHz가 거의 유지되지 않을 수 있음. `temp_soft_limit=70`이나 방열·통풍 보강, 결과는 클럭 유지 비율과 온도를 함께 봄. design d52

### RT-31 1차(시뮬레이터) 통과 (requirements v31, design d49)
- [PM][사용자] 센서 수집기 RPi, 코어 1개 1200MHz에서 고화질 시청 2명 10분 시험을 통과함. CPU 평균 12%, 지연 약 1초, 서버 원인 끊김 0번, throttled 0x0. 센서 쪽 기준도 통과
- [PM] 운영값은 코어 1개 1200MHz. 코어·클럭은 더 올리지 않음. Nice·CPUWeight는 두지 않음
- [PM] RISK-04 위험 낮아짐. 남은 것은 RT-31 2차(실제 공기계, 녹화 29fps)와 실제 공기계 연결 상태의 부하

## 2026-12-04

### 실시간 시청 연결 진단과 화면 숨김 동작 (design d48)
- 웹 화면이 숨겨지면 실시간 연결을 끊고 다시 보이면 붙는 동작을 설계에 적음(이미 구현돼 있었음)
- RPi 서버에 진단 설정 `[log] live_debug`(기본 false)를 더함. 시청 연결의 시작·끝을 로그에 남김
- RT-31 방법에 "시청 화면은 시험 내내 보이게 둔다"를 넣음
- 타임라인 목록 요청이 실패하면 다시 묻는 간격을 15초부터 최대 5분까지 늘림(전에는 고정 간격)
- 타임라인 502와 실시간 503의 원인을 늘 로그에 남김. 중계가 멈추기 직전에 붙은 시청자가 503을 받던 문제를 고침

### 홈캠을 센서 수집기 RPi에 배포함 (design d47)
- 홈캠 0.3.0을 센서 수집기 RPi에 설치했고 동작을 확인함(사용자 동의). 센서 서비스 영향 없음
- 센서 쪽이 ufw를 켬(들어오는 연결 기본 거부, 집 대역 22·8080·8443·8081 허용). ufw 규칙 변경은 센서 쪽이 맡음
- 허브 포트 설정 기본값은 8080 그대로 둠(PM 결정). 공동 사용일 때만 설치 옵션으로 8081
- RT-31 1차 진행 중(시청 쪽은 PC 브라우저 2개)

### 센서 수집기 RPi 공동 배포 준비 (RPi 담당)
- [RPi] 로그를 홈캠 전용 journald 네임스페이스로 바꿈(값은 메모리 16MB 그대로, 전역 설정은 건드리지 않음). 공동 배포 절차(README 5.11): 허브 HTTP 8081, ufw는 규칙만 더함, `apt full-upgrade` 안 함. RT-31 방법과 합격 기준(README 4.6, 1차 시뮬레이터·2차 실제 공기계). Nice·CPUWeight는 부하 시험 뒤 PM 결정. 시험 35개 통과(systemd 동작은 RPi에서 처음 확인). design d46
- [PM][사용자] RT-31 세부 승인. 부족하면 코어·클럭 단계 조정(S1 1코어 1200MHz ~ S5 4코어 1200MHz, 센서 프로젝트가 실행) → 실시간 고화질 제한 → 전용 RPi 순서. 홈캠 쪽은 부팅 설정을 바꾸지 않음. requirements v30 RISK-04, design d46

### 홈캠 RPi를 센서 수집기 RPi와 같이 씀 (사용자 결정, PM 전달)
- [사용자] 홈캠 RPi 서버를 기존 SmartThings 센서 수집기 RPi(3B+)에 같이 올림. 전원 여유가 없어 코어 1개 900MHz로 제한 운영 중. Raspberry Pi OS Lite(Debian 13 기반), Python 3.13, SD카드 32GB
- [사용자] 같은 RPi의 8080은 센서 대시보드가 쓰므로 허브용 HTTP 포트는 8081, 웹 HTTPS는 8443 그대로. 설정 기본값을 바꿀지는 RPi 담당 보고 뒤
- [PM] RISK-04 강화: 설치 뒤 RT-31 부하 시험을 먼저 하고, 부족하면 실시간 고화질 제한 또는 전용 RPi 마련 중에서 정함
- [문서] requirements v30(용어, HW-02, RISK-04, 결정 기록), design d45(ARC-02, 구성도, DRV-04, 3.2절, PRT-12, RT-31), 루트 README

### 줄 끝 문자 고정 (사용자 결정)
- [사용자] 루트 `.gitattributes`로 `*.sh`, `*.service`, `*.conf`를 Windows에서도 LF로 꺼냄(커밋 8807ef0). Windows에서 RPi로 복사한 `install.sh`가 CRLF로 깨지는 것을 막음

### RPi 서버 버전 표기 세부 (RPi 담당)
- [RPi] 버전은 루트 `VERSION`에서 읽고(`homecam/version.py`) 따로 두던 `__version__`은 없앰. `install.sh`는 `VERSION`이 없으면 멈추므로 배포 복사 명령에 `VERSION`을 넣음. 시험 35개 통과(`tests/test_version.py` 추가). 에뮬레이터 종단 시험에서 RPi 쪽 문제 없음. design d44

### RPi 비밀값 파일 권한 (RPi 담당, PM 전달)
- [RPi] 설정 파일과 서버 TLS 개인키가 root:homecam 640이던 것을 서비스 계정 600으로 고침(설치 스크립트·인증서 스크립트가 맞춤). CA 개인키 root 600, 인증서 644, 폴더 750은 그대로. 토큰·웹 비밀번호 교체 절차는 `rpi-server/README.md` 5.10. design d43(PRT-10, PRT-11)

### 미결정 3건 확정 (사용자 결정, PM 전달)
- [사용자] 통화 밖 말 걸기는 범위에서 뺌(VIEW-07 불요, TBD-15 해소). 공기계 스피커는 영상통화 허용 스위치를 켰을 때만 소리를 냄. 관련 설계·화면 항목 정리
- [사용자] 연결 이상은 `contactSensor`로만 알리고 `device:offline()`은 쓰지 않음(RISK-06 닫음). offline 표시가 다른 센서와 스위치까지 가리기 때문
- [사용자] PRT-10 비밀값: 지금 구현(RPi 설정 파일 600, 허브 `hubToken`, 공기계 설치 화면, 원본은 비밀번호 관리자, 새면 `gen-token`으로 세 곳 교체)을 규칙으로
- [문서] requirements v29, design d42, 루트 README 7장 반영

### 사생활 모드: 모드 접근 확인 (드라이버 담당 조사, PM 전달)
- [드라이버] RISK-09 확인됨(공식 문서 기준): Edge 드라이버는 모드를 직접 읽을 수 없고 루틴 → 기기 스위치가 표준 방식. 스위치는 별도 컴포넌트나 자식 기기로 두며 선택은 실기기 시험 뒤(TBD-17). requirements v28, design d41(DRV-10, RT-70~RT-73)

### 사생활 모드 방식 확정 (사용자 결정, PM 전달)
- [사용자] ST-03 사생활 모드: SmartThings 루틴이 모드에 따라 홈캠 기기의 "사생활 모드" 스위치를 켜고 끈다. 드라이버는 모드를 직접 읽지 않는다. 웹은 상태 보기만
- [사용자] 켜면 전부 멈춤: 공기계가 카메라·마이크를 놓고 실시간 보기·녹화·감지·영상통화를 멈춘다. 상태 보고는 계속해 연결 이상 판정 유지, SmartThings의 연결 이상은 닫힘 유지
- [사용자] 정전·재시작 뒤 마지막 상태 유지(기준 RPi). 사생활 모드 중 통화 허용 켜기는 거절, 켤 때 진행 중 통화는 끊음(IFV-04 예외)
- [PM] 우선순위는 옵션 그대로, 구현은 실기기 시험 뒤. 엔드포인트와 필드 이름은 구현 담당이 정함(`IFC.md` 기준)
- [문서] 미확인: 드라이버가 모드를 직접 읽을 수 없다는 전제(RISK-09, 드라이버 담당 확인 예정)
- [문서] requirements v27(ST-03, VIEW-08, 5장, 결정 기록, RISK-09), design d40(OPS-06, CAM-09, SRV-09, DRV-10, IFC-11, IFH-06, FLOW-07)

### 작업 규칙: 커밋·push와 doc-sync (사용자 결정)
- [사용자] push는 사용자가 직접 한다. 커밋·태그는 PM 세션만 하고, 다른 세션은 커밋하지 않고 바뀐 파일과 시험 결과를 PM에 알린다(`CLAUDE.md` "버전 관리")
- [사용자] doc-sync 스킬을 최소 설정으로 도입(커밋 79c098d, 루트 `doc-sync.toml`). 폴더별 담당만 둠: `docs/` 문서, `android-app/` 앱, `rpi-server/` RPi, `edge-driver/` 드라이버, 그 밖 PM. 문서 형식 대조(미반영 표시, 요구사항 상태, 확인 로그)는 쓰지 않고 문서 형식은 바꾸지 않음

### v0.3.0 (PM)
- [사용자] 버전을 0.3.0으로 올림. 커밋 04e27b8, 태그 `v0.3.0`, 빌드 일자 2026-12-04
- v0.2.0 이후: 에뮬레이터 종단 시험과 결과 문서 반영, 영상통화 시작·끝에 SSE `status` 즉시 전송, Edge 연동 시험 실제 앱 모드, 저장소 루트 README
- [문서] 문서 변경분(design d39 등)은 다음 커밋에 포함 예정

### 드라이버 연동 시험 실제 앱 모드 (드라이버 담당)
- [드라이버] `rpi_test.py`에 실제 공기계 앱 모드(`--camera-url`, `--adb`) 추가. README PC 시험 장에 사용법, 건너뛰는 시험, 결과
- [드라이버] 시뮬레이터 모드 18개 통과, 스텁 59개 통과. 실제 앱 모드(에뮬레이터, 공기계 앱 0.2.0) 15개 통과, 5개 건너뜀, 실패 없음
- [드라이버] 건너뜀: 같은 `event_id` 재보고, 조회 사이 짧은 감지, 공기계 끊김·회복, 소리 감지(에뮬레이터 마이크가 너무 조용함). 기기 정보 모델 표시는 허브 설치 전이라 미확인
- [문서] design d39(IFH-05, 8.2절)에 반영

### 에뮬레이터 종단 시험 (앱 담당)
- [앱] 에뮬레이터 공기계 앱 + PC RPi 서버 + 머리 없는 Chrome으로 종단 시험. 실시간, 녹화·사전 버퍼·재생, 움직임 감지와 허브 상태, 영상통화(허용 끝난 뒤 유지, 통화 중 녹화), 용량 정리 통과. 소리 감지는 문턱을 낮췄을 때만 확인
- [앱] 확인 못 함: 실제 앱으로 드라이버 연동 시험, 성능·발열·부하·화질·실제 소리·에코. 영상이 90도 누워 있음(회전 보정 없음)
- [앱] SSE `status`를 영상통화 시작·끝에 바로 보냄(`IFC.md` 갱신). 실기기 체크리스트에 RT-14(해상도와 영상 방향) 추가, RT-12에 파일 크기 기준
- [PM] RT-12 파일 크기 기준과 RT-14 추가를 승인. 영상 방향과 에뮬레이터 저화질 비트레이트를 위험으로 기록
- [문서] design d37·d38(8장 위험, 8.1·8.2절, IFC-05)과 루트 README 7장에 반영

### 저장소 루트 README (PM 요청)
- [문서] 저장소 루트 `README.md` 작성: 프로젝트 소개, 전체 구성(Mermaid), 폴더 안내, PC에서 해 보기, 설치 순서(Mermaid), 버전, 지금 상태, 문서 링크. 명령어와 절차는 하위 README 링크로만 둠

### v0.2.0 (PM)
- [사용자] 버전을 0.2.0으로 올림. 커밋 a8b3f32, 태그 `v0.2.0`, 빌드 일자 2026-12-04. 구성요소별 버전·빌드 일자 표기(CFG-05)가 들어간 첫 버전
- [문서] 문서 변경분(requirements v26, design d36)은 다음 커밋에 포함 예정

### Edge 드라이버 버전 표기 (드라이버 담당)
- [드라이버] `init.lua` 상수 `DRIVER_VERSION`, `BUILD_DATE`. 드라이버·기기 시작 로그, 기기 정보 모델에 버전과 빌드 일자 표시(앱 표시 여부는 미확인)
- [드라이버] 패키징 전 `tools/set-version.ps1` 실행을 설치 순서에 넣음. logcat 확인 0번: 시작 로그의 버전 확인
- [드라이버] 스텁 시험 52개 → 59개 통과, 연동 18개 통과
- [문서] design d36(OPS-08)에 반영. 버전 표기(CFG-05)는 세 구성요소 모두 구현

### RPi 서버 버전 표기 (PM 전달)
- [RPi] `install.sh`가 설치본에 `VERSION`과 `BUILD_DATE`를 기록(저장소에서 바로 실행하면 "dev"). 시작 로그, `/api/system`의 `version`·`build_date`, 웹 "상태" 탭 맨 아래에 표시
- [드라이버] 버전 표기 구현 중
- [문서] design d34(OPS-08, IFW-03)에 반영
- [RPi] 웹 "상태" 탭의 공기계 카드에 공기계 앱 버전·빌드 일자 표시(RPi 서버 버전과 따로). design d35(WEB-05)에 반영

### 공기계 앱 버전 표기 (앱 담당)
- [앱] `/status`에 `app_version`, `build_date`(한국 시각) 추가, `IFC.md` 갱신. versionName은 `VERSION`에서 읽고 versionCode = 주×10000 + 부×100 + 수. 앱 화면 제목 아래에 버전과 빌드 일자 표시
- [문서] design d33(OPS-08, IFC-05)에 반영

### v0.1.0 베이스라인 (PM)
- [PM] 저장소 베이스라인 커밋 c29e3b5, 태그 `v0.1.0`, 빌드 일자 2026-12-04. requirements v25, design d31까지 포함
- [PM] 버전 규칙: 단일 기준은 저장소 루트 `VERSION` 파일, 태그는 `v<버전>`. 커밋은 PM이 함
- [사용자] 구성요소별 버전·빌드 일자 표기 요청(공기계 앱, RPi 서버, Edge 드라이버). 문서 변경분은 버전 표기 구현이 끝나면 PM이 함께 커밋
- [문서] requirements v26(CFG-05), design d32(OPS-08)에 반영

### RPi 배포 절차 (RPi 담당)
- [RPi] `rpi-server/README.md` 5장 배포 절차 작성: OS 설치 → DHCP 예약 → SSH → 코드 복사·`install.sh` → ufw 켜기 → 설정 → `make-certs.sh init` → 서비스 확인 → 공기계·허브·스마트폰 CA 연결
- [RPi] `install.sh`는 ufw 규칙만 넣고 켜지 않음. 사용자가 SSH를 집 대역에 먼저 열고 `ufw enable`. 공기계는 무작위 MAC을 끄고 DHCP 예약
- [문서] design d31(OPS-07, PRT-03, PRT-04)에 반영

### 영상통화 화면 구현 (RPi 담당)
- [RPi] 보기 탭 "영상통화" 버튼(허용이 켜져 있을 때만, 남은 초 표시), 전체 화면 통화(공기계 영상, 내 카메라 미리보기, 통화 시간, 마이크·카메라 끄기, 끊기). 통화 중 실시간 영상은 멈춤
- [RPi] `RTCPeerConnection`(STUN·TURN 없음), ICE를 다 모으거나 3초 뒤 offer. 끊김 8초나 실패면 종료. 오류 안내(403, 409, 502, 마이크 거부, HTTPS 필요)
- [RPi] PC의 Chrome에서 양방향 통화 확인
- [문서] design d30(WEB-03, IFV-03)에 반영

### 포트 분리 확정 (PM 결정)
- [PM] 웹 HTTPS `[tls] port`(기본 8443, 웹 화면과 `/api/*`, `/hub/*`는 404), 허브 HTTP `[server] port`(기본 8080, `/hub/*`만, 그 밖은 8443으로 308). ufw는 8080과 8443만. 중간에 검토한 한 포트 방식은 정리함
- [드라이버] 포트를 나눈 HTTPS RPi 서버에 붙인 연동 시험 18개 통과. README 예시를 `<RPi IP>:8080`으로, logcat 원인표에 "주소에 웹 HTTPS 포트를 넣음" 행
- [문서] design d29(PRT-12, 3.2절, DRV-04)에 반영

### HTTPS를 켠 RPi와 드라이버 (드라이버 담당)
- [드라이버] 코드 변경 없음. HTTPS를 켠 RPi 서버에 붙인 연동 시험 18개 두 번 모두 통과
- [드라이버] `rpiAddress` 설명을 "허브가 HTTP로 부르는 홈캠 RPi 주소(IP:포트)"로. README logcat 원인표에 `HTTP 308` 행 추가
- [문서] design d28에 반영

### IFC 기준 재확인 (PM 결정)
- [PM] IFC 기준은 `android-app/IFC.md` 그대로. `rpi-server/IFC.md`는 내용을 넘긴 뒤 지울 예정(RPi 담당)
- [문서] design d27

### RPi 웹 HTTPS 구현 (RPi 담당)
- [RPi] 자체 CA 인증서 구현: `deploy/make-certs.sh`(init/renew/show), CA 10년, 서버 인증서 800일, 설정 `[tls]`. CA 개인키는 RPi에만
- [RPi] `GET /api/ca.crt`(로그인 뒤 CA 공개 인증서), `/api/system`에 `tls`(남은 날, CA 지문). 스마트폰 CA 설치·갱신 순서는 `rpi-server/README.md` 6·7장
- [RPi] 설정 `[web] secure_cookie` 제거(HTTPS 접속이면 자동 Secure). `TECH.md`에 SRV-T12
- [문서] design d26에 반영

### 실기 시험 계획 승인 (PM 결정, 앱 담당)
- [PM] 실기기 시험 체크리스트와 합격 기준(RT-00~RT-60)을 1차 기준으로 승인. PM이 사용자와 순서대로 진행, 앞 단계 불합격이면 멈추고 앱 담당에 전달. 첫 결과 뒤 기준 조정 가능
- [문서] design d25 8.1절 "실기 시험 계획" 추가

### 실기기 시험 체크리스트 (앱 담당)
- [앱] `IFC.md`에 TBD-06 확정 반영(공기계 ↔ RPi는 HTTP 유지)
- [앱] `android-app/README.md`에 "실기기 시험 체크리스트"(RT-00~RT-60, 1단계 RISK-01 → 2단계 홈캠 앱) 추가. 기준 수치 일부는 PM 확인 대기
- [문서] design d24 8장에 참조 추가

### 허브용 HTTP 주소 안내 (드라이버 담당)
- [드라이버] 코드 변경 없음. 설정 `rpiAddress` 설명을 허브용 HTTP 주소로 바꿈. 기본값은 빈 값
- [드라이버] README에 "사용자가 할 순서(한눈에)" 추가: CLI 로그인 → 채널 확인 → 패키징·배정·설치 → 기기 추가·설정 → logcat 확인. 실행 시점은 PM이 사용자와 정함
- [문서] design d23(DRV-04)에 반영

### HTTP 유지 구간 (PM 결정)
- [PM] 허브 경로 `/hub/*`는 HTTP 유지. 스마트폰 웹과 API는 HTTPS. 이유: 드라이버가 자체 CA 인증서를 검증하며 HTTPS로 부르기 어려움
- [PM] TBD-06 확정: 공기계 ↔ RPi 내부 통신은 HTTP 유지(`X-Cam-Token`, IP 제한). 집 밖 접속 검토 때 다시 봄
- [문서] requirements v25(SEC-07), design d22(PRT-12, 3.2절)에 반영. 남은 미정은 TBD-15

### IFC 확정, 통화 허용 초기값 (PM 결정)
- [PM] TBD-02 확정: IFC 기준 문서는 `android-app/IFC.md` 하나(안드로이드 담당 관리, 바꿀 때는 RPi 담당과 합의). RPi 쪽 IFC 문서는 모두 지움
- [앱] IFV-01 보강: SDP를 읽지 못하면 400 `bad_sdp`(전에는 500), 400 코드 `sdp_required`·`bad_json`·`bad_sdp`, RPi 확인 순서(401, 출처 403, 허용 403, SDP 60KB 400, 공기계 5xx는 502), hangup 본문 `{}`
- [PM] 통화 허용 초기값의 "마지막 값 유지" 선택지를 정리함(재시작 때 항상 꺼짐)
- [문서] requirements v24, design d21에 반영

### 드라이버 연동 시험 전체 통과 (드라이버 담당)
- [드라이버] 연동 시험 18개 모두 통과(세 번 연달아 실행). 시뮬레이터 오류는 RPi 쪽에서 고침, 드라이버 코드 변경 없음
- [드라이버] 시험 수정: 진행 중 이벤트의 움직임은 같은 `event_id`라 RPi seq가 오르지 않으므로 RPi seq로 기대값을 정함. 시뮬레이터를 다시 켤 때 이전 연결이 끊긴 것을 먼저 확인
- [문서] design d20에 반영

### IFC 기준 문서 위치, 허용 시간 구현 (RPi 담당)
- [RPi] IFC 기준 문서는 `android-app/IFC.md` 하나(PM 요청으로 안드로이드 담당이 옮김). RPi 쪽 IFC 문서는 지움. 남은 것은 PM 확정(TBD-02)
- [RPi] `/hub/status`의 `call_allow_remaining_s`는 올림. `/hub/call-enable` 응답은 `{"ok", "enabled", "call_allow_remaining_s"}`. 허용 시간이 끝나면 RPi가 스스로 끄고 공기계에 알림. `TECH.md`에 SRV-T11 추가
- [RPi] 웹 화면 위쪽에 "통화 허용 N초", 상태 탭에 남은 시간 표시. 허용 조작은 SmartThings에서만. 설정 화면은 IFC-07 필드를 쓰고 바뀐 필드만 보냄
- [문서] requirements v23, design d19에 반영

### 영상통화 허용 자동 꺼짐 구현 (드라이버 담당)
- [드라이버] `GET /hub/status`와 `POST /hub/call-enable` 응답의 `call_allow_remaining_s` 처리(RPi 구현과 일치). RPi 설정 `call.allow_s`(기본 60, 10~3600)
- [드라이버] 켜기 성공 뒤 만료 타이머(남은 시간 + 1초에 한 번 더 조회, 표시용). 끄기·꺼짐 확인·기기 삭제 때 취소. 허브 재시작 중 만료는 첫 조회에서 off로 맞춤
- [드라이버] 스텁 시험 42개 → 52개. 연동 시험 18개 중 13개 통과, 감지 5개는 공기계 시뮬레이터 오류로 대기(RPi 담당에 알림). README 확인 순서에 "1분 기다림 → 꺼짐" 추가
- [문서] requirements v22, design d18에 반영

### RPi 웹 HTTPS (사용자 결정)
- [사용자] RPi 웹은 자체 CA 인증서로 HTTPS. 가족 Android 스마트폰마다 CA 인증서를 한 번 설치, CA 개인키는 RPi에만. 만료 기간·갱신·설치 절차는 RPi 담당이 구현 뒤 보고
- [PM] 공기계 ↔ RPi 내부 통신의 HTTPS 여부는 RPi 담당 의견을 받은 뒤 결정(TBD-06)
- [문서] requirements v21(SEC-07), design d17(PRT-11)에 반영

### IFC 기준 문서와 HTTPS (PM 결정, RPi 담당)
- [PM] "다시 켜기 명령이 오면 허용 시간 60초를 새로 시작"이 의도한 결정임을 확인
- [PM] IFC 기준 문서를 하나로 합치기로 함. 공기계 경로는 `/v1` 없는 형태
- [PM][RPi] 브라우저는 http에서 마이크를 막으므로 양방향 통화에는 RPi 웹 HTTPS가 필요. 방법(자체 인증서 또는 집 밖 접속 VPN 때 함께)은 사용자에게 묻는 중(TBD-06)
- [RPi] 영상통화 시그널링: `POST /api/call/offer {"sdp"}`를 로그인·출처·`call_enabled` 확인 뒤 공기계로 전달, answer 반환. 403/409/502, `POST /api/call/hangup`, trickle 없음. `TECH.md`에 SRV-T10(시그널링만 전달) 추가
- [RPi] 웹 API에서 `/api/info` 제거. `/api/live?q=lq|hq`(기본 저화질)는 유지
- [문서] design d16에 반영

### 영상통화 허용 시간 (사용자 결정)
- [사용자] 영상통화 허용 스위치를 켜면 허용 시간(기본 60초) 동안만 새 통화를 받고 자동으로 꺼진다. 진행 중 통화는 꺼져도 유지(IFV-04 확정). RPi가 허용 기간을 계산하고 `/hub/status`에 `call_allow_remaining_s` 추가. requirements v20, design d15

### IFC 원문을 프로젝트 안으로
- [앱] 합의 IFC를 `android-app/IFC.md`에 정리(PM 요청). 이후 RPi 쪽 IFC 문서는 지움
- [앱] 더한 내용: 오류 코드 표, 설정 필드 전체 표(기본값·범위), 목록에서 쓰는 중인 파일 제외, 파이프라인 재시작 시 `/live` 끊김, 재연결 흐름 시퀀스 다이어그램
- [앱] 실기 시험 항목 추가: 고화질 실시간 부하(스마트폰 2대, `/live?q=hq` 10분, RISK-04)
- [문서] design d14(3.1절 기준 문서, IFC-03/07, 8장 시험 항목, TBD-02)에 반영

### 안드로이드 앱: 통화 설계 (구현·단위 시험 완료, 실기기 전)
- [앱] IFC-01 fMP4+MSE, detect `event_id` 반영
- [앱] 통화 카메라: 분석용 출력(YUV 640x480)을 움직임 감지와 통화 영상(15fps)이 함께 씀. 카메라 세션 재구성 없음
- [앱] 통화 마이크: 한 곳만 엶. 평소 CAMCORDER, 통화 중에는 WebRTC 마이크(VOICE_COMMUNICATION)의 PCM을 녹화 AAC·소리 감지에 넣음. 틈은 무음으로 채우고 시각 재정렬
- [앱] 통화 소리: 통화 모드, 내장 스피커 최대 음량. 하드웨어 에코 제거, 없으면 WebRTC 소프트웨어 에코 제거. 잡음 억제 끔
- [앱] 라이브러리 stream-webrtc-android 1.3.10. APK 약 15MB(WebRTC 약 11.5MB)
- [앱] 위험 후보: 카메라 출력 3개, 통화 중 녹화 소리 변화(소리 감지 문턱), 스피커 최대 음량 에코, 세 번째 인코더 부하·발열
- [앱] RISK-01 실기 시험 2단계 방식을 PM에 제안(1단계 시험 앱, 2단계 녹화+통화)
- [문서] design d13에 반영(RISK-08 세부는 design 8장)

### PM 후속 결정
- [PM] 실시간 고화질 전환 확정: 기본 저화질, 웹 화면 "고화질로 보기"로 전환. RPi·앱 구현, RPi 담당이 PC에서 확인. 고화질 실시간 부하는 실기 시험 항목(RISK-04)
- [PM] RPi의 철회된 실시간 선택지는 구현에서도 지우도록 RPi 담당에 요청함
- [PM] IFC(TBD-02): 합의안을 프로젝트 안으로 옮기고 `rpi-server/IFC-draft.md`와 하나로 맞춘 뒤 확정 예정
- [PM] TBD-06(HTTPS), TBD-15(통화 밖 말 걸기)는 미정 유지
- [문서] requirements v19(RISK-04), design d12(WEB-01, IFC-01, TBD-16 해소)에 반영

### PM 결정: 실시간 시청, 영상통화, 안드로이드 제안
- [사용자] 스마트폰은 Android(Chrome)만 쓴다. 영상통화는 양방향 대화다(스마트폰 목소리가 공기계 스피커로)
- [PM] 실시간 시청 확정: 공기계 fMP4(H.264+AAC) HTTP → RPi 분배 → 브라우저 MSE, 이벤트는 SSE. 조각 0.5초 이하, 지연 목표 1~2초
- [PM] 영상통화 확정: 스마트폰 브라우저와 공기계 앱의 WebRTC 직접 연결(집 안 P2P). RPi는 시그널링 중계, 로그인, `call_enabled` 확인만. 통화 음성(Opus)은 공기계 WebRTC 라이브러리가 통화 중에만 처리
- [PM] 실시간 고화질 전환은 미정(TBD-16). 통화와 녹화의 카메라·마이크 동시 사용을 새 위험으로(RISK-08)
- [PM] 안드로이드 제안 승인: 고화질 상시 인코딩·MP4(최종 수치는 RISK-01 뒤), 통화 경로, 파일 분할·이름, 보관 한도, 사전 버퍼, 자동 시작(재부팅 시험은 RISK-01과 함께), 소리 감지 1차. 숫자·기준값은 설정으로 변경 가능
- [PM] IFC 전체 확정안은 담당 세션이 맞춘 뒤 보냄
- [문서] 철회된 실시간 중계 결정과 관련 서술 정리
- [문서] requirements v18(VIEW-07/08, RISK-08), design d11에 반영

### RPi 서버: 새 IFC 구현
- [RPi] 합의 IFC를 RPi에 구현. 공기계로 POST하던 `/cam/v1/heartbeat`, `/cam/v1/detect` 경로는 없애고, RPi가 공기계 `/events/stream`(SSE)에 붙음. 정리본은 `rpi-server/IFC-draft.md`
- [RPi] `camera_ok`: SSE 메시지(heartbeat 포함)가 15초 안에 있으면 true, RPi 켜진 뒤 15초는 null(PM 확정과 같음)
- [RPi] 실시간: 공기계 `/live` fMP4를 RPi가 나눠 보내고 브라우저 MSE로 재생
- [RPi] 새 웹 API: `GET /api/live`, `POST /api/call/offer`(허용 꺼짐이면 403), `POST /api/call/hangup`
- [RPi] 새 파일: `homecam/live.py`(실시간 fMP4 중계). 설정에 `camera.base_url` 추가. `TECH.md` 갱신
- [RPi] 시험: 자동 시험 21개 통과. 이 PC에서 실시간 지연 약 1초, 저화질·고화질 녹화 재생 확인, 서버 메모리 약 27MB
- [문서] design d10에 반영

### IFC 담당 합의 (RPi ↔ 앱, PM 확정 전)
- [앱][RPi] RPi 담당이 자기 초안 대신 공기계 제안 구조를 택함: 공기계 = HTTP 서버만, RPi = 클라이언트(SSE), fMP4 실시간. 정리본은 공유 노트 `ifc-agreed.md`, 구현 표는 `android-app/README.md`
- [앱] IFC-02 detect에 `event_id`(`ev_<첫 감지 ms>`) 추가. RPi는 새 `event_id`일 때만 `*_seq` + 1
- [앱] IFC-03 고화질 목록 항목에 `event_id` 추가
- [앱] 고화질 파일 이름: `hq_<시작ms>_<끝ms>_<원인>_<이벤트 시작ms>.mp4`
- [앱] IFC-01 실시간 조각 0.5초 이하(키프레임 1초). 새 시청자는 키프레임 조각부터
- [앱] IFC-07 설정 `version`: 다르면 409, 성공하면 + 1
- [앱] H.264 B프레임 없음. 저화질 Constrained Baseline 우선, 고화질 High 우선
- [앱] 시험: 단위 시험 34개 통과, 빌드 성공. 실기기 시험 없음
- [문서] design d9: 3.1절을 합의안으로 교체

### Edge 드라이버 변경 (PM 확정 반영)
- [PM] `camera_ok` false → contactSensor 열림 확정(TBD-10 해소)
- [드라이버] `camera_ok` null이면 contactSensor를 바꾸지 않음. RPi가 꺼져 열림이었다가 켜지면 null 15초 동안 열림 유지, true가 되면 닫힘
- [드라이버] RPi 재시작 처리 확인: seq 감소는 기준만 새로 잡고, 스위치는 재시작 뒤 꺼진 `call_enabled`에 맞춤
- [드라이버] 스텁 시험 37 → 42개(재시작 시나리오 추가). 연동 시험 15개는 그대로
- [문서] requirements v17, design d8에 반영

### Edge 드라이버 연동 시험
- [드라이버] RPi 담당이 `/hub` 형식이 드라이버 가정과 같다고 확인. 추가 사항: `camera_ok`는 RPi 시작 뒤 15초 null, seq는 공기계 `event_id` 단위로 +1, 오류 응답 401/403/400/411(본문 `{"ok": false}`)
- [드라이버] 드라이버 Lua와 실제 RPi 서버(이 PC)의 연동 시험 15개 통과(두 번 실행). 감지, `event_id`, 유지 종료, 짧은 감지, 스위치 on/off, 401 재시도·되돌림, RPi 쪽 변경 동기화, `camera_ok` false → 열림과 회복
- [드라이버] RISK-05 일부 해소: 요청 모양은 서버와 맞음. 허브 Lua 소켓의 `Content-Length` 전송은 허브 logcat으로 확인 필요
- [드라이버] 새 파일: `edge-driver/tests/stub_env.py`(공용 스텁), `edge-driver/tests/rpi_test.py`(연동 시험). `stub_test.py` 정리, README "PC 시험" 갱신
- [드라이버] 허브 설치는 아직 안 함(CLI 재로그인 필요, RISK-02)
- [문서] requirements v16(5장 411, null 처리, RISK-05), design d7(IFH-04, IFH-05)에 반영

### PM 결정 (RPi 1차 보고 검토)
- [PM] 승인: RPi는 감지 상태만 유지하고 고화질 시작은 공기계가 정함 / 설정 기준은 공기계 / `camera_ok`는 하트비트·감지 보고 15초 기준, false면 contactSensor 열림, RPi 켜진 직후 15초는 null / RPi 재시작 시 `call_enabled` 꺼짐("마지막 값" 옵션) / 웹 화면의 통화 허용은 보기만
- [PM] 기술 선택: 서버는 Python 표준 라이브러리
- [PM] 제안: 실시간 송출은 기본 저화질, 웹 화면에서 고화질로 전환
- [문서] requirements v15(5장 `camera_ok` 기준, contactSensor, `call_enabled` 초기값), design d6(TBD-03/09/10/12 해소)에 반영

### IFC 방향 변경 (RPi·앱 담당, 합의 전)
- [RPi] IFC 기준을 RPi 초안에서 안드로이드 담당 제안안으로 바꾸는 중: 공기계는 HTTP 서버만, RPi는 항상 클라이언트(SSE), 공기계 IP는 DHCP 예약 고정. 실시간은 fMP4(H.264+AAC)를 RPi가 나눠 보내고 브라우저 MSE로 재생
- [RPi] 안드로이드 담당에 요청(합의 전): detect에 `event_id` 추가, 실시간 조각 0.5초 이하

### 안드로이드 앱 1차 구현
- [앱] 제안(PM 확정 전): 고화질 상시 인코딩 + 메모리 사전 버퍼, MP4 / 저화질 60초 파일, 고화질 이벤트당 파일 1개(최대 10분), `rec/lq|hq/<UTC 날짜>/` 폴더, 파일 이름 색인 / 사전 버퍼 5초, 마지막 감지 뒤 10초 / 소리 감지는 RMS -35dBFS 0.5초 이상 / 저화질 한도는 7일과 38GB 중 먼저, 고화질 26GB, 여유 2GB 미만이면 오래된 것부터 / 자동 시작은 부팅 알림 → 화면 → 서비스 / 과열 시 고화질 인코더 끔 / 움직임 감지 640x480 10fps, 8x6 격자
- [앱] 인터페이스 제안: `GET /live?q=lq|hq`(fMP4), `GET /events/stream`(SSE), `GET /recordings`, `GET /recordings/{id}.mp4`(Range), `PUT /call-enable`, `GET`·`PUT /config`. 영상통화는 RPi가 `POST /call/offer` 전달, 미디어는 직접
- [앱] 시험: 단위 시험 34개 통과, 디버그 APK 빌드 성공. 실기기 시험 없음
- [앱] 새 파일: `android-app/`(Gradle 프로젝트. `CamService.kt`, `media/`, `core/`, `http/`, `call/CallManager.kt`, `README.md`)
- [앱] 위험 후보: 카메라 출력 3개 동시 구성, 통화 중 마이크 두 개 동시 사용과 에코
- [문서] design d6(2.1절 1차 구현, STO-05/06, IFV 제안, 위험 후보, TBD 갱신)에 반영

### RPi 서버 정기 확인 답신
- [RPi] 담당 결정(PM 확인 전)
  - 언어: Python 3.11+ 표준 라이브러리만
  - 녹화 재생: 공기계 MP4를 Range 요청 그대로 전달, RPi 저장 없음
  - 로그인: 비밀번호 하나, scrypt 해시, 서명 쿠키(HttpOnly, SameSite=Strict), IP별 5회 실패 시 5분 잠금. HTTPS 아직 안 씀
  - 로그: journald 메모리 저장(16MB), 허브 조회·접근 로그 없음
- [RPi] 제안(PM 확인 대기): TBD-03 RPi는 상태만 유지·고화질 시작은 공기계 / TBD-09 설정 기준은 공기계 / TBD-10 15초 하트비트 기준, 켜진 직후 15초 null / TBD-12 재시작 시 통화 허용 꺼짐 / TBD-07 저화질 1분 단위 파일
- [RPi] 인터페이스
  - IFH: 요구사항 5장 그대로. 추가로 403/401/400(`{"ok": false}`), 쿼리 토큰 무시, 재시작 시 `*_seq` 0부터(드라이버는 이미 처리함)
  - IFC 초안 `rpi-server/IFC-draft.md`(제안): 하트비트, 감지 보고, 녹화 목록·파일(Range 필수), 설정(version), 통화 허용, `X-Cam-Token` 인증
  - IFW: `/api/login`, `/api/logout`, `/api/state`, `/api/system`, `/api/timeline`, `/api/media/<id>`, `/api/config`. 웹 화면의 통화 허용은 보기만
- [RPi] 시험: 자동 시험 17개 통과. PC 시뮬레이터로 웹 화면 동작 확인. 실시간 영상·녹화 재생은 미시험(도구 준비 대기)
- [RPi] 새 파일(`rpi-server/`): `README.md`, `TECH.md`, `IFC-draft.md`, `homecam/`(서버, 웹 화면), `sim/camsim.py`, `tests/`, `deploy/`(systemd 유닛, journald 설정, `install.sh`), `config.example.toml`
- [문서] requirements v14(5장 오류 응답, 재시작 시 카운터), design d5(담당 결정·제안 표기, ARC-12/15, 2.2절, 3.1절 IFC 초안, IFH-04, 3.3절, STO-13, TBD 갱신)에 반영

### PM 정기 확인 (10:19)
- [사용자] RPi 담당 세션의 시험용 도구 내려받기 허락. `rpi-server/.tools/`에만 푼다.
- [PM] TBD-10은 미정. PM 의견: NOTI-03에 맞으므로 `camera_ok: false`이면 contactSensor 열림이 타당하다. RPi·Edge 구현안이 같으면 확정한다.
- [PM] 개발 단계(날짜 미정): 1 각 구성 요소 개발(진행 중), 2 IFC 확정, 3 공기계 실기기 시험(공기계 준비 뒤), 4 RPi 배포와 드라이버 설치(사용자 확인 뒤, CLI 로그인 확인 필요).
- [문서] design d4에 개발 단계, TBD-04 후보, TBD-10 PM 의견, 세션 이름 갱신 반영. requirements는 변경 없음.

### Edge 드라이버 구현
- [드라이버] `edge-driver/` 구현 완료: `config.yml`, `profiles/homecam.yml`, `src/init.lua`, `tests/stub_test.py`, `README.md`(설치 절차와 동작 설명).
- [드라이버] 식별: packageKey `homecam-rpi-hub`, 프로필 `homecam.v1`, 드라이버 이름 `Homecam RPi`. `device_network_id`는 고정값(문서에는 값을 적지 않음).
- [드라이버] 설정: `rpiAddress` 기본 빈 값(빈 값이면 조회하지 않음), `hubToken`은 password 형식으로 가림 표시.
- [드라이버] 조회: 실패 기준 정의(연결 실패·timeout 5초, HTTP 200 아님, JSON 아님, `ok`가 true 아님). seq 증가 시 `state_change`로 다시 보내고, 이미 inactive면 active 뒤 바로 inactive. seq가 줄면 RPi 재시작으로 보고 기준만 새로 잡음. 보낸 값과 seq는 persist. refresh는 모두 다시 보내고 실패 횟수에 넣지 않음.
- [드라이버] 스위치: 명령 처리 중이거나 조회 도중 명령이 끝나면 그 조회로는 동기화하지 않음. 재시도는 1초 뒤. 주소·토큰이 없거나 앞 명령 처리 중이면 바로 되돌림. 응답에 boolean `enabled`가 없으면 실패. 401/403은 "토큰 확인" 로그.
- [드라이버] TBD-10 잠정: `camera_ok: false`도 contactSensor 열림(상수 `CAMERA_FAIL_OPENS_CONTACT`로 끌 수 있음). PM 확인 중.
- [드라이버] RISK-02: CLI 3.0.0, 2026-12-03 21:56까지 토큰 갱신 401 → 재로그인 필요. 허브가 이미 수집기 채널에 등록돼 있으면 enroll 없이 assign과 install만 함.
- [문서] requirements v13(5장 preferences·실패 기준, RISK-02), design d4(2.3절 구현 세부, TBD-10)에 반영.

### 역할 분담
- [사용자] "Galaxy S20U 홈캠 설정" 세션이 PM을 맡는다. 개발은 담당 세션이 나눠 맡는다.
  - RPi 서버: "홈캠 RPi 서버 구현", `rpi-server/`(시작함)
  - 안드로이드 앱: "홈캠 공기계 안드로이드 앱 구현", `android-app/`(사용자 승인 대기)
  - Edge 드라이버: "홈캠 SmartThings Edge 드라이버 구현", `edge-driver/`
- [문서] design 머리말에 역할 분담 표 추가. 반복 확인 대상에 개발 세션들을 넣음(ListAgents에 나타난 뒤부터).

### 문서 개정 (사용자 요청, 주 개발 세션 경유)
- [사용자] 철회된 요구사항과 관련 서술 정리(requirements v12, design 대응표).
- [사용자] requirements v10: 표기만 변경, 내용 변경 없음.
  - RPi OS를 Raspberry Pi OS Lite로 표기(용어, HW-02).
  - 우선순위를 한글로 변경: M→필수, S→권장, C→옵션, 보류→보류, —→불요.
  - 2장 구성 개요를 Mermaid로 변경. `CLAUDE.md` 작성 규칙 참조 추가.
- [사용자] design d3:
  - 1장 전체 아키텍처 추가. 구성도 아래에 구성품별 제품 이름과 간단 설명(ARC-01~08, ARC-11~14).
  - 설계 식별자 도입(ARC, CAM, SRV, DRV, WEB, IFC/IFH/IFW/IFV, FLOW, STO, PRT, OPS, TBD).
  - 요구사항↔설계 대응표를 맨 아래 11장으로 이동. 텍스트 다이어그램을 Mermaid로 교체.
  - 개조식으로 정리. TBD-14(소리 감지 방법), TBD-15(말 걸기 방식) 추가.
- [사용자] design d3 보완: 구성품 표 열을 구성품 / 제품 이름 / 간단한 설명(역할)으로 정리. 집 안 서버, 허브, 스마트폰 설명 보강. 집 밖 접속을 그림에 점선 "보류"로 표시. 제품 이름은 아키텍처 장에만 둔다(CAP-01에는 쓰지 않음).
- [사용자] requirements v11: 사실·제약 항목(REC-05, HW-02, HW-04)의 우선순위를 "해당없음"으로 변경. 범례: 불요 = 범위에서 뺀 기능, 해당없음 = 하드웨어 사양이나 제약처럼 사실을 적은 항목.
- [사용자] 공유기 제품: ipTIME(모델명은 받지 않음). design ARC-06에 반영.
- [사용자] 언어 규칙: 대화, 세션 사이의 메시지, 문서는 한국어. 코드 식별자, 명령어, 제품명만 원문. `CLAUDE.md` "언어" 절, design 머리말에 참조 추가.
- [사용자] 문서 작성 규칙은 프로젝트 루트 `CLAUDE.md`에 둔다(개조식, Mermaid/SVG, 한글 우선순위, 설계 식별자, 대응표는 맨 아래).

### 빌드 (RISK-01)
- [주] 동시 인코딩 시험 앱 빌드 성공(디버그 APK). 앱 코드는 변경 없음.
- [주] 빌드 도구 변경: Android Studio 내장 JDK 25에 맞춰 AGP 9.5.3(Kotlin 내장), Gradle 9.9.3(래퍼 포함), compileSdk 37. targetSdk 33, minSdk 29는 그대로.
- [사용자] 공기계 시험은 공기계가 준비될 때까지 미룸.
- [주] 새 파일: 프로젝트 루트 `CLAUDE.md`, `prototypes/dual-encode-test/`의 `gradlew`, `gradlew.bat`, `gradle/wrapper/*`.

### 문서
- [문서] `docs/design.md` 첫 판(d1) 작성. 기준은 requirements v9. 미정 항목 TBD-01~13 정리.
- [문서] `docs/changelog.md` 작성.
- [문서] 개발 세션 변경 사항 확인을 약 2시간 간격으로 시작.

### 결정 (requirements v5~v9, 같은 날)
- [사용자] 기성 앱 대신 공기계 앱을 직접 개발한다. 저화질과 고화질을 동시에 인코딩한다.
- [사용자] 저화질 항상 녹화와 고화질 이벤트 녹화를 모두 공기계에 저장한다. RPi는 녹화를 저장하지 않는다(v9).
- [사용자] 공기계 녹화 용량 기본 64GB. 저화질 기본 7일(약 38GB, 480p).
- [사용자] 타임라인은 저화질 기준, 이벤트는 꺾쇠로 표시한다.
- [사용자] 집 밖 접속은 보류한다.
- [사용자][수집기] SmartThings 연동은 허브 v3 Edge 드라이버로 하고 RPi가 단독으로 중계한다. 수집기 드라이버와 같은 채널에 따로 올린다.
- [사용자] 영상통화는 앱 내장 WebRTC로 한다. SmartThings 스위치로 켜고 끈다(v7).

### 인터페이스
- [수집기] RPi ↔ 허브 인터페이스 초안: `GET /hub/status`(메모리 응답, `*_seq` 카운터, 최소 유지 30초), `POST /hub/call-enable`(`X-Hub-Token` 헤더). requirements 5장(v6~v7).

### 시험 준비 (RISK-01)
- [주] 동시 인코딩 시험 기준 설정: 고화질 1080p H.264 4Mbps 30fps, 저화질 480p(848x480 우선, 미지원 시 854/720x480 또는 640x360) 0.5Mbps 30fps, 키프레임 1초. 확정이 아니라 시험용이다.
- [주] 음성 AAC-LC 48kHz 모노 96kbps, 한 번 인코딩해 두 파일에 함께 넣음.
- [주] 구조: Camera2 세션 하나에 인코더 Surface 두 개. 포그라운드 서비스(camera, microphone)와 부분 웨이크락. targetSdk 33, minSdk 29.
- [주] 합격 기준 초안: 두 인코더 평균 29fps 이상, thermal_status 2 이하, 배터리 42℃ 이하, 하드웨어 인코더 사용, 영상과 소리 일치.
- [주] 파일 분할은 미정. 시험 앱은 시험 1회에 파일 하나.
- [주] 시험 결과 없음. 이 PC에 JDK, Android SDK, adb가 없어 빌드하지 못함. 도구 설치는 사용자 승인 대기.
- [문서] design.md d2에 반영(2.1절, TBD-01/13). requirements는 바꾸지 않음(시험용 설정이므로).

### 새 파일
- [주] `prototypes/dual-encode-test/`: 동시 인코딩 검증 앱. 빌드 파일, AndroidManifest, 소스 3개(`DualEncodeService.kt`, `Encoders.kt`, `MainActivity.kt`), `README.md`(시험 절차와 합격 기준). 결과물은 `stats.csv`(10초 간격), `hq.mp4`, `lq.mp4`.

### 인터페이스
- [주] 변경 없음.
- [수집기] Edge 드라이버, 채널, RISK-02 모두 변경 없음.

## 확인 기록
개발 세션에 변경 사항을 물은 기록. 답이 없으면 다시 묻지 않는다.

| 일시 | 대상 세션 | 결과 |
|---|---|---|
| 2026-12-04 첫 질의 | Galaxy S20U 홈캠 설정 | 답 받음. 시험 기준 설정, 새 파일 반영(design d2) |
| 2026-12-04 첫 질의 | [PM] SmartThings 센서 데이터 분석기 개발 | 변경 없음 |
| 2026-12-04 첫 질의 | 새 RPi 홈캠: 집 안 대시보드 영상 설계 | 다른 프로젝트(iot_cam, USB 웹캠 홈캠)라 관련 없다는 답. 이후 대상에서 제외 |
| 2026-12-04 (먼저 옴) | Galaxy S20U 홈캠 설정 | 문서 수정 요청과 빌드 변경을 보내옴. requirements v10, design d3 반영 |
| 2026-12-04 (먼저 옴) | 홈캠 SmartThings Edge 드라이버 구현 | 구현 완료 보고. requirements v13, design d4 반영 |
| 2026-12-04 10:19 정기 | [PM] 공기계 홈캠 개발(이전 이름 "Galaxy S20U 홈캠 설정") | 답 받음. 도구 허락, TBD-04·10 의견, 개발 단계 반영(design d4) |
| 2026-12-04 10:19 정기 | [개발] 홈캠 RPi 서버 구현 | 답 받음. requirements v14, design d5 반영 |
| 2026-12-04 10:19 정기 | 홈캠 공기계 안드로이드 앱 구현 | 답 받음. design d6 반영 |
| 2026-12-04 10:19 정기 | 홈캠 SmartThings Edge 드라이버 구현 | 변경 없음 |
| 2026-12-04 10:19 정기 | [PM] SmartThings 센서 데이터 분석기 개발 | 변경 없음 |
| 2026-12-04 10:19~12:47 (먼저 옴) | [PM] 공기계 홈캠 개발, RPi 서버, 공기계 앱, Edge 드라이버 | 각 세션이 결정·구현을 먼저 보내옴. requirements v20~v26, design d15~d38, 루트 README 반영 |
| 2026-12-04 12:47 정기 | [PM] 공기계 홈캠 개발 | 변경 없음(실기기 시험, 허브 설치 시점, TBD-15 미정). 진행 중: 드라이버 연동 시험에 실제 공기계 앱 상대 모드 추가(사용자 승인) |
| 2026-12-04 12:47 정기 | [개발] 공기계 안드로이드 앱 구현 | 변경 없음. 진행 중: Edge 담당이 드라이버 연동 시험을 에뮬레이터의 실제 앱에 붙여 돌림(PM 승인). 소리 감지 항목은 에뮬레이터 마이크가 너무 조용해 건너뛸 가능성 큼 |
| 2026-12-04 12:47 정기 | [개발] SmartThings Edge 드라이버 구현 | 답 받음. 연동 시험 실제 앱 모드 결과, design d39 반영 |
| 2026-12-04 12:47 정기 | [개발] RPi 서버 구현 | 세션 목록에 없어 묻지 않음 |
| 2026-12-04 12:47 정기 | [PM] SmartThings 센서 데이터 분석기 개발 | 세션 목록에 없어 묻지 않음 |
| 2026-12-04 14:47 정기 | [PM] 공기계 홈캠 개발 | 답 받음. 변경 없음(장비 대기). 홈캠 세션은 쉬는 중이라 세션 목록에 안 보일 뿐이고, 실기기 시험이나 허브 설치가 시작될 때까지 정기 확인은 PM에게만 묻기로 함 |
| 2026-12-04 14:47 정기 | [개발] RPi 서버·공기계 앱·Edge 드라이버, [PM] SmartThings 센서 데이터 분석기 개발 | 묻지 않음(장비 대기, PM 안내) |
| 2026-12-04 16:47 정기 | [PM] 공기계 홈캠 개발 | 답 받음. `.gitattributes` 결정 1건. 실기기 시험·RPi 배포·허브 설치 시점은 미정 |
| 2026-12-04 16:47 정기 | [개발] RPi 서버 구현 | 답 받음. 버전 표기 세부, 시험 35개, 에뮬레이터 종단 시험 RPi 쪽 문제 없음. design d44 반영 |
| 2026-12-04 16:47 정기 | [개발] SmartThings Edge 드라이버 구현 | 답 받음. 변경 없음. 기기 정보 model 표시는 허브 설치 뒤 알려 주기로 함 |
| 2026-12-04 16:47 정기 | [PM] SmartThings 센서 데이터 분석기 개발 | 답 받음. 드라이버·채널 변경 없음, CLI 로그인(RISK-02) 미해결 |
| 2026-12-04 16:47 정기 | [개발] 공기계 안드로이드 앱 구현 | 세션 목록에 없어 묻지 않음 |
| 2026-12-04 18:47 정기 | [PM] 공기계 홈캠 개발 | 답 받음. RPi 배포 완료, ufw 켬, 허브 포트 설정 기본값 8080 유지, RT-31 진행 중. design d47 반영 |
| 2026-12-04 18:47 정기 | [개발] RPi 서버 구현 | 답 받음. 변경 없음. 허브 포트 설정 기본값은 8080 그대로이고, 8081로 바꿀지는 PM 결정 대기 |
| 2026-12-04 18:47 정기 | [PM] SmartThings 센서 데이터 분석기 개발 | 답 받음. 변경 없음 |
| 2026-12-04 18:47 정기 | [개발] 공기계 안드로이드 앱 구현, [개발] SmartThings Edge 드라이버 구현 | 세션 목록에 없어 묻지 않음 |
| 2026-12-04 (먼저 옴) | [개발] RPi 서버 구현 | RT-31 진단 중 `[log] live_debug` 추가, 화면 숨김 동작 문서화 요청, 이어서 타임라인 재시도 간격·502/503 로그·중계 멈춤 직전 시청자 처리. design d48 반영 |
