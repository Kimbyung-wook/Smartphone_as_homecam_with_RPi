#!/bin/sh
# 웹(손님) 암호 바꾸기. 웹 로그인에 쓰는 암호이고, 로그인한 세션은 손님이다(관리자 암호는 set-admin-password.sh)
# - 암호는 사용자가 직접 입력한다(화면에 안 보임, 10자 이상, 관리자 암호와 달라야 함). 설정 파일에는 해시만 들어간다
# - 바꾸면 모든 기기가 로그아웃된다(세션 서명 키에 웹 암호 해시가 들어감). 새 암호로 다시 로그인한다
# - 지금 설정은 /root/homecam-config.web.<시각>.bak(권한 600)에 둔다. 이 스크립트가 만든 백업은 최근 2개만 남긴다
# - 홈캠만 다시 시작한다. 센서 쪽 서비스·포트·전역 설정은 건드리지 않는다
# 사용: sudo sh /opt/homecam/set-web-password.sh (설치한 뒤)
#       sudo sh deploy/set-web-password.sh       (저장소 사본에서)
set -eu
CFG=/etc/homecam/config.toml
[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
[ -f "$CFG" ] || { echo "$CFG 가 없습니다. install.sh 를 먼저 실행하세요"; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
# PYDIR 찾기 시작: homecam 패키지가 든 폴더. 설치본(/opt/homecam/homecam/__main__.py)을 먼저 본다.
# 폴더 이름만 보면 /opt/homecam 자신이 "../homecam" 에 걸려 PYDIR=/opt 가 된다(0.3.16 결함). 그래서 __main__.py 파일로 판정한다
if [ -f "$HERE/homecam/__main__.py" ]; then PYDIR="$HERE"; elif [ -f "$HERE/../homecam/__main__.py" ]; then PYDIR="$HERE/.."; else
  echo "homecam 코드를 찾지 못했습니다"; exit 1
fi
# PYDIR 찾기 끝
BAK=/root/homecam-config.web.$(date +%Y%m%d-%H%M%S).bak
(umask 077; cp "$CFG" "$BAK")
chmod 0600 "$BAK"
if ! (cd "$PYDIR" && umask 027 && python3 -E -s -m homecam set-web-password --config "$CFG"); then
  rm -f "$BAK"
  exit 1
fi
chown root:homecam "$CFG"; chmod 0640 "$CFG"
echo "백업: $BAK"
# 옛 웹 암호 해시가 든 백업이 쌓이지 않게 최근 2개만 둔다(이름에 시각이 있어 정렬 순서 = 시간 순서)
ls -1 /root/homecam-config.web.*.bak 2>/dev/null | sort -r | tail -n +3 | while read -r f; do rm -f "$f"; done
systemctl restart homecam
sleep 2
systemctl is-active homecam
echo "모든 기기가 로그아웃되었습니다. 스마트폰에서 새 웹 암호로 다시 로그인하세요"
