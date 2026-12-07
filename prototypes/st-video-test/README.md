# SmartThings 앱 영상 시험(ST-04 재검토 1단계)

- 확인할 질문 하나: 우리가 만든 Edge 드라이버가 RTSP 주소를 넘기면 SmartThings 앱의 카메라 그룹에서 재생되는가
- 시험 전용이다. 기존 홈캠 드라이버(`edge-driver/`), RPi, 공기계, 웹 암호는 건드리지 않는다
- IP, 토큰, 기기 ID, 허브 id는 이 문서에 쓰지 않는다. `<…>` 자리에 실제 값을 넣는다

## 1. 참고 드라이버 정리(toddaustin07/Edge-ONVIF-Driver)
- 읽은 판: 기본 브랜치 마지막 커밋 2023-12-05. `hubpackage/src/init.lua`, `profiles/onvifcam_v3.yaml`, `README.md`
- capability: 표준 `videoStream`(버전 1) 하나
  - `videoCamera`, `videoCapture`는 쓰지 않는다
  - profile의 같은 컴포넌트에 `motionSensor`도 있지만 영상과는 관계없다
- 명령과 이벤트
  - 앱이 카메라 그룹을 열면 드라이버에 `videoStream.startStream` 명령이 온다. 닫으면 `stopStream`이 온다
  - 드라이버는 `videoStream.stream` 속성을 `{ InHomeURL = "rtsp://<id>:<pw>@<카메라 주소>/<경로>", OutHomeURL = "" }` 값으로 낸다
    - `visibility = { displayed = false }`로 기록에는 안 보이게 한다
  - `stopStream` 때는 두 값을 빈 문자열로 낸다
  - `OutHomeURL`은 주석 처리돼 있다. 그래서 영상은 집 네트워크 안에서만 나온다(참고 README도 같은 제한을 적어 둠)
- profile과 카메라 그룹
  - 컴포넌트 `categories: Camera`, `metadata.ocfDeviceType: oic.d.camera`
  - 기기 화면(Controls)에는 영상이 안 나온다. 앱에서 카메라 그룹을 만들어 그 안에서 본다
  - 카메라 그룹은 카메라가 두 대 이상이어야 만들 수 있다(참고 README. 한 대뿐이면 가상 카메라를 하나 더 둔다)
- 영상 조건(참고 README): H.264, 최대 1920×1080. 서브 스트림(저해상도)을 기본으로 쓴다. RTSP 인증은 주소 안의 `id:pw`로만 넘긴다(평문)

## 2. 시험 드라이버(이 폴더)
- `config.yml`: 이름 `Homecam ST Video Test`, packageKey `homecam-st-video-test`. 홈캠 드라이버(`homecam-rpi-hub`)와 수집기 드라이버와 겹치지 않는다
- `profiles/st-video-test.yml`: `videoStream` + `Camera` 분류 + `oic.d.camera`. 기기 설정 `RTSP URL`(최대 255자)
- `src/init.lua`
  - 주변 기기 검색을 한 번 할 때마다 시험 카메라를 한 대씩 만든다(최대 4대). 카메라 그룹을 만들려면 두 번 검색한다
  - `startStream`이 오면 설정의 `RTSP URL`을 `InHomeURL`로 낸다. 비었거나 `rtsp://`가 아니면 빈 값을 낸다
  - `stopStream`이 오면 빈 값을 낸다
  - 로그에는 주소를 그대로 찍지 않는다(`rtsp://***@<호스트>/...`)

## 3. RTSP 원본(이 PC)
- mediamtx(RTSP 서버)와 ffmpeg `testsrc2`로 H.264 합성 영상을 낸다. 화면 왼쪽 위에 지금 시각이 나와 지연을 볼 수 있다
  - 기본 1280×720, 15fps, 1.5Mbps, main 프로파일, 키프레임 1초, 소리 없음
- `rtsp/mediamtx.yml`
  - RTSP(TCP 8554)만 켠다
  - 올리기는 이 PC(루프백)에서만 받는다. 보기는 `test` 경로만, 인증 없이 받는다
- 도구
  - ffmpeg: `rpi-server/.tools/ffmpeg`(이미 있음)
  - mediamtx: `rpi-server/.tools/mediamtx/mediamtx.exe`(저장소에 올리지 않음). 받을 판은 PM 확인 뒤에 정한다
- 켜기(끄기는 그 창에서 Ctrl+C)

```powershell
powershell -ExecutionPolicy Bypass -File prototypes/st-video-test/rtsp/run-rtsp.ps1
```

- 방화벽(PM·사용자 동의 뒤에만)
  - 이 PC의 집 Wi-Fi는 Windows에서 "공용(Public)" 네트워크로 잡혀 있다. 그래서 규칙을 Wi-Fi 인터페이스와 같은 대역(LocalSubnet)으로만 좁힌다
  - 시험이 끝나면 규칙을 지운다

```powershell
New-NetFirewallRule -DisplayName "homecam-st-video-test RTSP" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8554 -InterfaceAlias "Wi-Fi" -RemoteAddress LocalSubnet -Program "<저장소>\rpi-server\.tools\mediamtx\mediamtx.exe"
```

```powershell
Remove-NetFirewallRule -DisplayName "homecam-st-video-test RTSP"
```

## 4. 사용자 순서(허브 설치와 앱 확인)
- 채널: 기존 채널(수집기·홈캠 드라이버 채널)을 쓴다
  - 허브가 이미 등록돼 있어 `enroll`이 필요 없다. packageKey가 달라 다른 드라이버를 덮어쓰지 않는다
  - 시험 채널을 따로 두면 채널 만들기와 허브 등록 두 단계가 늘어난다. 2단계에서 기존 드라이버에 합칠 것이라 따로 둘 이점이 적다
  - 시험이 끝나면 허브에서 지우고 채널에서 뺀다(아래 7)

1. PC에서 RTSP 원본을 켠다(3장). VLC 같은 플레이어로 `rtsp://<PC 주소>:8554/test`가 나오는지 먼저 본다
2. 로그인 확인: `smartthings edge:channels`(채널 목록이 나오면 로그인 상태)
3. 패키징: `iot_smartphone` 폴더에서

```powershell
smartthings edge:drivers:package prototypes/st-video-test
```

4. 채널 배정과 허브 설치(id는 목록에서 고를 수 있다)

```powershell
smartthings edge:channels:assign <driver-id> --channel <channel-id>
```

```powershell
smartthings edge:drivers:install <driver-id> --hub <hub-id> --channel <channel-id>
```

5. 기기 추가: SmartThings 앱 → 기기 추가(+) → 주변 기기 검색. 두 번 해서 "영상 시험 1", "영상 시험 2"를 만든다
6. 두 기기 각각 설정 → `RTSP URL`에 `rtsp://<PC 주소>:8554/test`를 넣는다
7. 카메라 그룹: 앱 → 기기 탭 → + → 카메라 그룹 추가 → 두 기기를 넣는다 → 그룹을 열어 영상이 나오는지 본다
   - 합격: 두 칸 중 하나라도 시험 영상(색 막대와 시각)이 나온다. 시각 차이로 지연을 적는다
   - 불합격이면 `smartthings edge:drivers:logcat`(허브, `Homecam ST Video Test`)에서 `startStream` 줄이 왔는지 보고 알려 준다
8. 정리: 앱에서 두 기기 삭제 → 아래 두 명령 → 방화벽 규칙 지우기 → RTSP 원본 끄기

```powershell
smartthings edge:drivers:uninstall <driver-id> --hub <hub-id>
```

```powershell
smartthings edge:channels:unassign <driver-id> --channel <channel-id>
```

## 5. 결과 기록
- 아직 하지 않음. 볼 것: 카메라 그룹에서 재생되는지, 시작까지 걸린 시간, 지연, 스마트폰이 집 Wi-Fi일 때와 아닐 때
