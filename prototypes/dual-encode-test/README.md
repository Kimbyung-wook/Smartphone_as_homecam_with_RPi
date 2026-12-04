# 동시 인코딩 검증 앱 (RISK-01)

공기계에서 카메라 1대로 **고화질(1080p, 4Mbps)과 저화질(480p, 0.5Mbps) H.264를 동시에 인코딩**하고, 음성(AAC 96kbps)을 두 파일에 함께 넣을 수 있는지 확인하는 시험 앱입니다. 성능과 발열을 장시간 측정합니다.

- 관련 요구사항: REC-01, REC-02, REC-03, CAP-02, CAP-06, HW-01, RISK-01
- 실제 홈캠 앱이 아니라 시험용입니다. 감지, 스트리밍, 용량 관리는 들어 있지 않습니다.

## 구성
| 파일 | 역할 |
|---|---|
| `app/src/main/java/com/homecam/dualtest/DualEncodeService.kt` | 포그라운드 서비스. Camera2 세션 하나에 인코더 Surface 두 개를 연결하고 10초마다 통계를 기록 |
| `app/src/main/java/com/homecam/dualtest/Encoders.kt` | 영상 인코더(MediaCodec), 음성 캡처와 AAC 인코더, MP4 기록(MediaMuxer) |
| `app/src/main/java/com/homecam/dualtest/MainActivity.kt` | 시작, 중지, 상태 표시 화면 |

**설계 포인트:**
- 음성은 한 번만 인코딩해서 두 파일에 똑같이 넣습니다. 음성 시각은 카메라 타임스탬프와 같은 시계를 씁니다.
- 키프레임은 1초 간격입니다. 이벤트 몇 초 전부터 저장하는 기능(REC-04)을 염두에 둔 설정입니다.
- 화면이 꺼져도 계속 돌도록 포그라운드 서비스(camera|microphone)와 부분 웨이크락을 씁니다.

## 빌드
**도구 버전:** AGP 9.5.3(Kotlin 내장), Gradle 9.9.3(래퍼 포함), compileSdk 37. JDK는 Android Studio에 들어 있는 JBR을 씁니다. `local.properties`에 SDK 경로가 있습니다.

```powershell
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat assembleDebug
```
결과물은 `app/build/outputs/apk/debug/app-debug.apk`입니다.

**공기계에 설치하기**
1. 공기계에서 USB 디버깅을 켜고 PC에 연결합니다. 설정 → 휴대전화 정보 → 소프트웨어 정보에서 빌드번호를 7번 누르면 개발자 옵션이 열리고, 그 안에서 USB 디버깅을 켭니다.
2. 아래 명령으로 설치합니다. Studio에서 Run을 눌러도 됩니다.
```powershell
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat installDebug
```

## 시험 절차
1. 공기계에서 **배터리 보호(85% 제한)를 켜고 충전기를 연결**합니다. 실제로 운영할 때와 같은 조건입니다.
2. 앱을 열고 권한(카메라, 마이크, 알림)을 허용합니다. 시간을 60분으로 두고 **시작**을 누릅니다.
3. **화면을 끄고** 실제로 설치할 자리에 두고 기다립니다.
4. 끝나면 결과를 PC로 가져옵니다.
   ```
   adb pull /sdcard/Android/data/com.homecam.dualtest/files/ ./results/
   ```
5. 시험은 두 번 합니다. 첫 번째는 60분, 문제가 없으면 두 번째는 8시간 이상(밤새)입니다.

## 결과 파일
- `test-<시각>/hq.mp4`, `lq.mp4`: 녹화 결과. 영상과 소리가 맞는지 재생해서 확인합니다.
- `test-<시각>/stats.csv`: 10초마다 한 줄씩 기록됩니다. 항목은 다음과 같습니다.
  - 고화질·저화질 fps, 누적 프레임 수
  - 음성 프레임 수
  - 파일 크기(MB)
  - 배터리 온도, 충전 상태
  - 발열 상태(`thermal_status`: 0=없음, 1=약함, 2=보통, 3=심함, 4 이상=위험)와 여유(`thermal_headroom`: 1.0에 가까울수록 발열 제한에 가까움)
- 첫 줄의 주석에는 실제로 쓰인 해상도, 코덱 이름, 하드웨어 인코더 여부가 적힙니다.

## 합격 기준 (RT-01, RT-02)
- 기준의 원본은 `docs/design.md`의 실기기 시험 RT-01(60분), RT-02(8시간)입니다. 둘이 다르면 설계 문서를 따릅니다.

| 항목 | 기준 |
|---|---|
| 프레임 | 두 인코더 모두 평균 29fps 이상, 25fps 미만인 구간이 연속 30초 이상 없음 |
| 발열 | `thermal_status` 2(보통) 이하 유지, 배터리 온도 42℃ 이하 |
| 하드웨어 | 두 인코더 모두 `hw=true` |
| 결과 | 두 파일 모두 재생되고 음성이 들리며, 영상과 소리가 어긋나지 않음 |
| 용량 | 저화질 파일 크기가 하루 약 5GB(시간당 약 0.22GB) 수준. REC-08 용량 계산의 근거가 됨 |

기준을 못 넘기면 다음 순서로 조정해 다시 시험합니다.
1. 고화질을 720p로 낮춘다.
2. 프레임을 15~20fps로 낮춘다.
3. 고화질 인코더는 이벤트가 있을 때만 켠다. 이 경우 이벤트 몇 초 전부터 저장하려면 저화질 영상을 대신 써야 합니다.
