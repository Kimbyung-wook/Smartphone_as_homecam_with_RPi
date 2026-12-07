#!/bin/sh
# 홈캠 RPi 서버 설치(Raspberry Pi OS Lite). 여러 번 실행해도 된다.
# 사용: sudo HOMECAM_LAN=<집 대역 CIDR> sh deploy/install.sh
#  - 다른 서비스와 같은 RPi 에 올릴 때(README 5.11):
#    HOMECAM_HUB_PORT=<포트>  허브 HTTP 포트(기본 8081). 새로 만드는 설정 파일의 [server] port 에 쓴다.
#    ufw 에 여는 포트는 실제 설정 파일의 [server] port·[tls] port 에서 읽는다(SECR-10).
#    8080 은 센서 프로젝트 포트라 홈캠이 절대 열지 않는다. 설정이 8080 이면 멈춘다
#  - 사용자·PM 확인 뒤에만 실제 RPi 에서 실행한다.
#  - 비밀값은 /etc/homecam 아래 실제 설정 파일에만 들어간다.
set -eu

SRC=$(cd "$(dirname "$0")/.." && pwd)
LAN=${HOMECAM_LAN:?"HOMECAM_LAN 에 집 네트워크 대역(CIDR)을 넣으세요"}

[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
python3 -c 'import sys; assert sys.version_info >= (3, 11)' || { echo "python3 3.11 이상이 필요합니다"; exit 1; }

# 손님 모드: 이미 쓰던 설정에 관리자 암호가 없으면 아무것도 바꾸기 전에 멈춘다(관리자 기능을 쓸 수 없게 되므로).
# 새로 설치(설정 파일 없음)는 계속하고, 끝에 안내한다
if [ -f /etc/homecam/config.toml ] && ! python3 -c '
import sys, tomllib
sys.exit(0 if tomllib.load(open("/etc/homecam/config.toml", "rb")).get("web", {}).get("admin_password_hash") else 1)'; then
  echo "관리자 암호가 아직 없습니다(손님 모드). 먼저 정한 뒤 다시 실행하세요:"
  echo "  sudo sh $SRC/deploy/set-admin-password.sh"
  exit 1
fi

id homecam >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin homecam

# 코드
install -d -m 0755 /opt/homecam
rm -rf /opt/homecam/homecam
cp -r "$SRC/homecam" /opt/homecam/
find /opt/homecam -name '__pycache__' -prune -exec rm -rf {} +
install -m 0755 "$SRC/deploy/make-certs.sh" /opt/homecam/make-certs.sh
# 공기계 앱 업데이트(OTA) 올리기: sudo sh /opt/homecam/publish-apk.sh <APK> <버전>
install -m 0755 "$SRC/deploy/publish-apk.sh" /opt/homecam/publish-apk.sh
# 관리자 암호(손님 모드) 바꾸기: sudo sh /opt/homecam/set-admin-password.sh
install -m 0755 "$SRC/deploy/set-admin-password.sh" /opt/homecam/set-admin-password.sh
# 웹(손님) 암호 바꾸기: sudo sh /opt/homecam/set-web-password.sh
install -m 0755 "$SRC/deploy/set-web-password.sh" /opt/homecam/set-web-password.sh
# RTSP 전용 암호(SmartThings 앱 영상) 정하기·바꾸기, RTSP 켜기: sudo sh /opt/homecam/set-rtsp-password.sh
install -m 0755 "$SRC/deploy/set-rtsp-password.sh" /opt/homecam/set-rtsp-password.sh

# 버전(저장소 루트 VERSION 이 단일 기준)과 빌드 일자(설치한 날)
if [ -f "$SRC/VERSION" ]; then VER="$SRC/VERSION"; else VER="$SRC/../VERSION"; fi
[ -f "$VER" ] || { echo "VERSION 파일이 없습니다(저장소 루트의 VERSION 을 함께 복사하세요)"; exit 1; }
install -m 0644 "$VER" /opt/homecam/VERSION
date +%F > /opt/homecam/BUILD_DATE
chmod 0644 /opt/homecam/BUILD_DATE
echo "홈캠 $(head -n 1 /opt/homecam/VERSION) (빌드 $(cat /opt/homecam/BUILD_DATE)) 설치"

# 설정(없을 때만 만든다)
# 설정 파일에는 토큰·비밀번호 해시가 있어 root 와 서비스 그룹만 읽는다(root:homecam 640, PRT-10·SECR-11).
# 서비스 계정은 읽기만 하고 소유자가 아니다. 실행할 때마다 권한을 다시 맞춘다
install -d -m 0750 -o root -g homecam /etc/homecam
if [ ! -f /etc/homecam/config.toml ]; then
  install -m 0640 -o root -g homecam "$SRC/config.example.toml" /etc/homecam/config.toml
  if [ -n "${HOMECAM_HUB_PORT:-}" ]; then
    # [server] 의 port 줄(예시 파일에서 처음 나오는 "port = 8081")만 바꾼다
    sed -i "0,/^port = 8081\r\?\$/s//port = $HOMECAM_HUB_PORT/" /etc/homecam/config.toml
  fi
  echo "/etc/homecam/config.toml 을 만들었습니다. 비밀번호 해시와 토큰, 허브 IP, [tls] san_ips 를 채우세요."
  echo "관리자 암호(손님 모드)는 sudo sh /opt/homecam/set-admin-password.sh 로 정하세요."
fi

# HTTPS 인증서 폴더(TBD-06). 서버 인증서·키는 서비스가 읽고(root:homecam 750),
# CA 개인키 폴더는 root 만(700). 인증서는 설정을 채운 뒤 make-certs.sh init 으로 만든다
install -d -m 0750 -o root -g homecam /etc/homecam/tls
install -d -m 0700 -o root -g root /etc/homecam/ca
# 서버 개인키도 서비스 계정만(600). 예전 설치(root:homecam 640)도 여기서 맞춘다
if [ -f /etc/homecam/tls/server.key ]; then
  chown homecam:homecam /etc/homecam/tls/server.key
  chmod 0600 /etc/homecam/tls/server.key
fi
if [ ! -f /etc/homecam/tls/server.crt ]; then
  echo "HTTPS 인증서가 아직 없습니다. 설정을 채운 뒤: sudo sh /opt/homecam/make-certs.sh init"
fi

chown root:homecam /etc/homecam/config.toml
chmod 0640 /etc/homecam/config.toml

# systemd
sed "s|@LAN@|$LAN|" "$SRC/deploy/homecam.service" > /etc/systemd/system/homecam.service

# 로그: 홈캠 전용 journald 네임스페이스(유닛의 LogNamespace=homecam). 메모리에만 둔다.
# 시스템 전체 journald 설정과 다른 서비스 로그는 건드리지 않는다. 조회: sudo journalctl --namespace=homecam
install -m 0644 "$SRC/deploy/journald-homecam.conf" /etc/systemd/journald@homecam.conf
# 설정이 바뀌었을 때 홈캠 네임스페이스 인스턴스만 다시 읽힌다(돌고 있을 때만. 전역 journald 는 재시작하지 않음)
systemctl try-restart systemd-journald@homecam.service || true

# ufw: 집 대역에서만. 웹 HTTPS(스마트폰, 기본 8443), 허브 HTTP(/hub/ 만, 기본 8081),
# RTSP(SmartThings 앱 영상, [rtsp] enabled 일 때만, 기본 8554).
# 포트는 실제 설정 파일에서 읽는다(SECR-10). 8080(센서 프로젝트)은 절대 열지 않는다.
# 영상통화 미디어는 스마트폰과 공기계가 직접 주고받아 RPi 포트가 필요 없다
PORTS=$(python3 - /etc/homecam/config.toml <<'PY'
import sys, tomllib
c = tomllib.load(open(sys.argv[1], "rb"))
r = c.get("rtsp", {})
print(int(c.get("server", {}).get("port", 8081)), int(c.get("tls", {}).get("port", 8443)),
      int(r.get("port", 8554)) if r.get("enabled") else 0)
PY
) || { echo "설정 파일에서 포트를 읽지 못했습니다(/etc/homecam/config.toml)"; exit 1; }
set -- $PORTS
HUB_PORT=$1
WEB_PORT=$2
RTSP_PORT=$3   # 0 이면 RTSP 꺼짐(규칙을 넣지 않음). set-rtsp-password.sh 가 켜면서 규칙을 넣는다
for p in "$HUB_PORT" "$WEB_PORT" "$RTSP_PORT"; do
  if [ "$p" = 8080 ]; then
    echo "설정의 포트가 8080 입니다. 8080 은 센서 프로젝트 포트라 열지 않습니다. [server] port 를 8081 등으로 바꾸세요"
    exit 1
  fi
done
if command -v ufw >/dev/null 2>&1; then
  ufw allow from "$LAN" to any port "$WEB_PORT" proto tcp comment homecam-web
  ufw allow from "$LAN" to any port "$HUB_PORT" proto tcp comment homecam-hub
  if [ "$RTSP_PORT" != 0 ]; then
    ufw allow from "$LAN" to any port "$RTSP_PORT" proto tcp comment homecam-rtsp
  fi
else
  echo "경고: ufw 가 없습니다(sudo apt install ufw). 세 겹 제한 중 하나가 빠집니다."
fi

systemctl daemon-reload
systemctl enable homecam.service
systemctl restart homecam.service
systemctl --no-pager --lines=5 status homecam.service || true
