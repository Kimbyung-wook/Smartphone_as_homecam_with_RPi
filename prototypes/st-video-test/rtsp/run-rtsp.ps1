# ST-04 재검토 1단계: 이 PC에서 RTSP 시험 원본 켜기(mediamtx + ffmpeg testsrc2, H.264)
# 사용: powershell -ExecutionPolicy Bypass -File prototypes/st-video-test/rtsp/run-rtsp.ps1 [-Size 1280x720] [-Fps 15]
# - mediamtx 는 rpi-server/.tools/mediamtx/mediamtx.exe(저장소에 올리지 않음)
# - 끄려면 이 창에서 Ctrl+C. mediamtx 도 같이 끈다
param([string]$Size = "1280x720", [int]$Fps = 15)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..\..")
$mtx = Join-Path $root "rpi-server\.tools\mediamtx\mediamtx.exe"
$ff = Join-Path $root "rpi-server\.tools\ffmpeg\ffmpeg.exe"
$cfg = Join-Path $PSScriptRoot "mediamtx.yml"
foreach ($f in $mtx, $ff) { if (-not (Test-Path $f)) { throw "없음: $f" } }

# 작업 폴더를 mediamtx 폴더로(혹시 만드는 파일이 저장소 루트에 생기지 않게)
$m = Start-Process -FilePath $mtx -ArgumentList "`"$cfg`"" -WorkingDirectory (Split-Path $mtx) -PassThru -NoNewWindow
Start-Sleep -Seconds 2
try {
  # 프로파일 baseline 이 아닌 main(앱 플레이어 호환 넓게), 키프레임 1초, 지연 줄이기. 소리 없음(1단계는 영상만)
  & $ff -hide_banner -loglevel warning -re `
    -f lavfi -i "testsrc2=size=${Size}:rate=${Fps}" `
    -vf "drawtext=fontfile='C\:/Windows/Fonts/arial.ttf':text='%{localtime\:%H\\\:%M\\\:%S}':x=20:y=20:fontsize=48:fontcolor=white:box=1:boxcolor=black@0.6" `
    -c:v libx264 -profile:v main -pix_fmt yuv420p -preset veryfast -tune zerolatency `
    -g $Fps -keyint_min $Fps -b:v 1500k -maxrate 1500k -bufsize 3000k `
    -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:8554/test
} finally {
  if (-not $m.HasExited) { Stop-Process -Id $m.Id -Force }
}
