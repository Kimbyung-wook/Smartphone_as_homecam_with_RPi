#!/bin/sh
# 공기계 앱 새 버전(APK)을 RPi에 올린다(OTA). 홈캠 서버가 30초 안에 알아채고
# 공기계에 "새 버전 있음"을 알린다. 설치 승인은 사람이 공기계 화면에서 한다.
# 사용: sudo sh publish-apk.sh <APK 파일> <버전 예: 0.4.0> [빌드 일자 YYYY-MM-DD, 기본 오늘]
#       sudo sh publish-apk.sh --remove     올린 것을 지운다(제안을 멈춤)
# 버전은 앱 build.gradle.kts 의 versionName 과 같아야 한다(공기계가 versionCode 로 다시 확인).
set -eu

DIR=${HOMECAM_OTA_DIR:-/var/lib/homecam/ota}

[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }

if [ "${1:-}" = "--remove" ]; then
  rm -f "$DIR/offer.json" "$DIR/app.apk"
  echo "올린 앱 업데이트를 지웠습니다."
  exit 0
fi

APK=${1:?"APK 파일 경로를 주세요"}
VER=${2:?"버전(예: 0.4.0)을 주세요"}
DATE=${3:-$(date +%F)}

[ -f "$APK" ] || { echo "파일이 없습니다: $APK"; exit 1; }
echo "$VER" | grep -Eq '^[0-9]+\.[0-9]{1,2}\.[0-9]{1,2}$' || { echo "버전 형식이 틀립니다(예: 0.4.0, 부·수는 99 이하)"; exit 1; }
echo "$DATE" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' || { echo "빌드 일자 형식이 틀립니다(YYYY-MM-DD)"; exit 1; }
SIZE=$(wc -c < "$APK" | tr -d ' ')
[ "$SIZE" -gt 0 ] && [ "$SIZE" -le 104857600 ] || { echo "APK 크기가 0 이거나 100MB 를 넘습니다"; exit 1; }
# APK(zip)인지 첫 바이트로 확인
[ "$(head -c 2 "$APK")" = "PK" ] || { echo "APK 파일이 아닙니다"; exit 1; }

MAJ=${VER%%.*}; REST=${VER#*.}; MIN=${REST%%.*}; PAT=${REST#*.}
CODE=$((MAJ * 10000 + MIN * 100 + PAT))
SHA=$(sha256sum "$APK" | cut -d ' ' -f 1)

id homecam >/dev/null 2>&1 || { echo "homecam 계정이 없습니다(install.sh 를 먼저)"; exit 1; }
install -d -m 0750 -o homecam -g homecam "$DIR"
# APK 를 먼저, 제안(offer.json)을 나중에 바꾼다. 서버는 둘의 크기·해시가 맞을 때만 쓴다
install -m 0640 -o homecam -g homecam "$APK" "$DIR/app.apk.tmp"
mv -f "$DIR/app.apk.tmp" "$DIR/app.apk"
printf '{"version":"%s","version_code":%s,"build_date":"%s","size":%s,"sha256":"%s"}\n' \
  "$VER" "$CODE" "$DATE" "$SIZE" "$SHA" > "$DIR/offer.json.tmp"
chown homecam:homecam "$DIR/offer.json.tmp"
chmod 0640 "$DIR/offer.json.tmp"
mv -f "$DIR/offer.json.tmp" "$DIR/offer.json"

echo "공기계 앱 $VER (빌드 $DATE, ${SIZE}바이트) 를 올렸습니다."
echo "SHA-256 $SHA"
echo "30초 안에 공기계에 알립니다. 진행: 웹 상태 탭, sudo journalctl --namespace=homecam -f"
