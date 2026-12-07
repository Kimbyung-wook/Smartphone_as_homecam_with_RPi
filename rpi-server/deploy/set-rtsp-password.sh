#!/bin/sh
# RTSP 전용 암호 정하기·바꾸기(SmartThings 앱 카메라 그룹 영상, ST-04). 정하면 RTSP 를 켠다
# - 암호는 사용자가 직접 입력한다(화면에 안 보임, 12~64자, 영문·숫자·._~- 만, 웹·관리자 암호와 달라야 함)
#   설정 파일 [rtsp] 에는 Digest 값(digest_ha1)과 해시(password_hash)만 들어간다
# - 같은 암호를 SmartThings 드라이버 설정에도 넣는다
# - 지금 설정은 /root/homecam-config.rtsp.<시각>.bak(권한 600)에 둔다. 이 스크립트가 만든 백업은 최근 2개만 남긴다
# - ufw 에 RTSP 포트를 집 대역(install.sh 가 넣은 값)에서만 연다(홈캠 규칙 homecam-rtsp 하나)
# - 홈캠만 다시 시작한다. 센서 쪽 서비스·포트(8080)·전역 설정은 건드리지 않는다
# 사용: sudo sh /opt/homecam/set-rtsp-password.sh (설치한 뒤)
#       sudo sh deploy/set-rtsp-password.sh       (저장소 사본에서)
set -eu
CFG=/etc/homecam/config.toml
UNIT=/etc/systemd/system/homecam.service
[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
[ -f "$CFG" ] || { echo "$CFG 가 없습니다. install.sh 를 먼저 실행하세요"; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
# PYDIR 찾기 시작: homecam 패키지가 든 폴더. 설치본(/opt/homecam/homecam/__main__.py)을 먼저 본다.
# 폴더 이름만 보면 /opt/homecam 자신이 "../homecam" 에 걸려 PYDIR=/opt 가 된다(0.3.16 결함). 그래서 __main__.py 파일로 판정한다
if [ -f "$HERE/homecam/__main__.py" ]; then PYDIR="$HERE"; elif [ -f "$HERE/../homecam/__main__.py" ]; then PYDIR="$HERE/.."; else
  echo "homecam 코드를 찾지 못했습니다"; exit 1
fi
# PYDIR 찾기 끝
BAK=/root/homecam-config.rtsp.$(date +%Y%m%d-%H%M%S).bak
(umask 077; cp "$CFG" "$BAK")
chmod 0600 "$BAK"
if ! (cd "$PYDIR" && umask 027 && python3 -E -s -m homecam set-rtsp-password --config "$CFG"); then
  rm -f "$BAK"
  exit 1
fi
chown root:homecam "$CFG"; chmod 0640 "$CFG"
echo "백업: $BAK"
# 옛 RTSP 암호 값이 든 백업이 쌓이지 않게 최근 2개만 둔다(이름에 시각이 있어 정렬 순서 = 시간 순서)
ls -1 /root/homecam-config.rtsp.*.bak 2>/dev/null | sort -r | tail -n +3 | while read -r f; do rm -f "$f"; done

# ufw: install.sh 가 서비스 파일에 넣은 집 대역(IPAddressAllow 첫 값)에서만 RTSP 포트를 연다
RTSP_PORT=$(python3 -E -s - "$CFG" <<'PY'
import sys, tomllib
print(int(tomllib.load(open(sys.argv[1], "rb")).get("rtsp", {}).get("port", 8554)))
PY
)
if [ "$RTSP_PORT" = 8080 ]; then
  echo "RTSP 포트가 8080 입니다. 8080 은 센서 프로젝트 포트라 열지 않습니다. [rtsp] port 를 바꾸세요"; exit 1
fi
LAN=$(sed -n 's/^IPAddressAllow=\([^ ]*\) .*/\1/p' "$UNIT" 2>/dev/null | head -n 1)
if [ -z "$LAN" ]; then
  echo "경고: $UNIT 에서 집 대역을 찾지 못해 ufw 규칙을 넣지 않았습니다(install.sh 를 다시 실행하세요)"
elif command -v ufw >/dev/null 2>&1; then
  ufw allow from "$LAN" to any port "$RTSP_PORT" proto tcp comment homecam-rtsp
else
  echo "경고: ufw 가 없습니다(sudo apt install ufw). 세 겹 제한 중 하나가 빠집니다."
fi

systemctl restart homecam
sleep 2
systemctl is-active homecam
echo "RTSP 주소: rtsp://homecam:<암호>@<RPi 주소>:$RTSP_PORT/<카메라 id>(cam1 등). 드라이버 설정에 같은 암호를 넣으세요"
