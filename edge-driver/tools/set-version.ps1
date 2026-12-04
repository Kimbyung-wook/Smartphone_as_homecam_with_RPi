# 홈캠 Edge 드라이버 버전 표기 갱신
# - 저장소 루트 VERSION(단일 기준)과 빌드 일자로 src/init.lua의 DRIVER_VERSION, BUILD_DATE 두 줄만 바꾼다.
# - 패키징(smartthings edge:drivers:package) 바로 전에 실행한다.
# - 사용: powershell -ExecutionPolicy Bypass -File edge-driver/tools/set-version.ps1 [-Date 2026-12-04]
#   -Date를 빼면 오늘 날짜를 쓴다. -Check를 주면 파일을 바꾸지 않고 현재 값과 VERSION이 맞는지만 본다.
param(
  [string]$Date = (Get-Date -Format 'yyyy-MM-dd'),
  [switch]$Check
)
$ErrorActionPreference = 'Stop'

$driverDir = Split-Path -Parent $PSScriptRoot
$repoRoot = Split-Path -Parent $driverDir
$versionFile = Join-Path $repoRoot 'VERSION'
$initLua = Join-Path $driverDir 'src\init.lua'

$version = (Get-Content -Raw -Encoding UTF8 $versionFile).Trim()
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION 형식 오류: '$version' (예: 0.1.0)" }
if ($Date -notmatch '^\d{4}-\d{2}-\d{2}$') { throw "날짜 형식 오류: '$Date' (예: 2026-12-04)" }

$utf8 = New-Object System.Text.UTF8Encoding($false)
$text = [System.IO.File]::ReadAllText($initLua, $utf8)
# 줄 끝이 LF든 CRLF든(git autocrlf) 찾도록 \r 앞에서 멈춘다
$verPattern = '(?m)^local DRIVER_VERSION = "[^"]*"(?=\r?$)'
$datePattern = '(?m)^local BUILD_DATE = "[^"]*"(?=\r?$)'
if (([regex]::Matches($text, $verPattern)).Count -ne 1 -or ([regex]::Matches($text, $datePattern)).Count -ne 1) {
  throw "init.lua에서 DRIVER_VERSION 또는 BUILD_DATE 줄을 하나씩 찾지 못했습니다"
}
$curVer = [regex]::Match($text, '(?m)^local DRIVER_VERSION = "([^"]*)"(?=\r?$)').Groups[1].Value
$curDate = [regex]::Match($text, '(?m)^local BUILD_DATE = "([^"]*)"(?=\r?$)').Groups[1].Value

if ($Check) {
  Write-Output "init.lua: $curVer ($curDate), VERSION: $version"
  if ($curVer -ne $version) { Write-Output "버전이 VERSION과 다릅니다. -Check 없이 실행해 갱신하세요"; exit 1 }
  exit 0
}

$text = [regex]::Replace($text, $verPattern, "local DRIVER_VERSION = `"$version`"")
$text = [regex]::Replace($text, $datePattern, "local BUILD_DATE = `"$Date`"")
[System.IO.File]::WriteAllText($initLua, $text, $utf8)
Write-Output "init.lua 갱신: $curVer ($curDate) -> $version ($Date)"
