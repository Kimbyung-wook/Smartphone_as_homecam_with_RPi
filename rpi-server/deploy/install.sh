#!/bin/sh
# 홈캠 RPi 서버 설치(Raspberry Pi OS Lite). 여러 번 실행해도 된다.
# 사용: sudo HOMECAM_LAN=<집 대역 CIDR> sh deploy/install.sh
#  - 다른 서비스와 같은 RPi 에 올릴 때(README 5.11):
#    HOMECAM_HUB_PORT=8081  허브 HTTP 포트(8080 이 이미 쓰이면). 새로 만드는 설정 파일의 [server] port 와 ufw 에 쓴다
#  - 사용자·PM 확인 뒤에만 실제 RPi 에서 실행한다.
#  - 비밀값은 /etc/homecam 아래 실제 설정 파일에만 들어간다.
set -eu

SRC=$(cd "$(dirname "$0")/.." && pwd)
LAN=${HOMECAM_LAN:?"HOMECAM_LAN 에 집 네트워크 대역(CIDR)을 넣으세요"}

[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
python3 -c 'import sys; assert sys.version_info >= (3, 11)' || { echo "python3 3.11 이상이 필요합니다"; exit 1; }

id homecam >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin homecam

# 코드
install -d -m 0755 /opt/homecam
rm -rf /opt/homecam/homecam
cp -r "$SRC/homecam" /opt/homecam/
find /opt/homecam -name '__pycache__' -prune -exec rm -rf {} +
install -m 0755 "$SRC/deploy/make-certs.sh" /opt/homecam/make-certs.sh
# 공기계 앱 업데이트(OTA) 올리기: sudo sh /opt/homecam/publish-apk.sh <APK> <버전>
install -m 0755 "$SRC/deploy/publish-apk.sh" /opt/homecam/publish-apk.sh

# 버전(저장소 루트 VERSION 이 단일 기준)과 빌드 일자(설치한 날)
if [ -f "$SRC/VERSION" ]; then VER="$SRC/VERSION"; else VER="$SRC/../VERSION"; fi
[ -f "$VER" ] || { echo "VERSION 파일이 없습니다(저장소 루트의 VERSION 을 함께 복사하세요)"; exit 1; }
install -m 0644 "$VER" /opt/homecam/VERSION
date +%F > /opt/homecam/BUILD_DATE
chmod 0644 /opt/homecam/BUILD_DATE
echo "홈캠 $(head -n 1 /opt/homecam/VERSION) (빌드 $(cat /opt/homecam/BUILD_DATE)) 설치"

# 설정(없을 때만 만든다)
# 설정 파일에는 토큰·비밀번호 해시가 있어 서비스 계정만 읽는다(600, PRT-10).
# 서비스는 ProtectSystem=strict 라 소유자여도 /etc 를 고치지 못한다. 실행할 때마다 권한을 다시 맞춘다
install -d -m 0750 -o root -g homecam /etc/homecam
if [ ! -f /etc/homecam/config.toml ]; then
  install -m 0600 -o homecam -g homecam "$SRC/config.example.toml" /etc/homecam/config.toml
  if [ -n "${HOMECAM_HUB_PORT:-}" ]; then
    # [server] 의 port 줄(예시 파일에서 처음 나오는 "port = 8080")만 바꾼다
    sed -i "0,/^port = 8080\r\?\$/s//port = $HOMECAM_HUB_PORT/" /etc/homecam/config.toml
  fi
  echo "/etc/homecam/config.toml 을 만들었습니다. 비밀번호 해시와 토큰, 허브 IP, [tls] san_ips 를 채우세요."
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

chown homecam:homecam /etc/homecam/config.toml
chmod 0600 /etc/homecam/config.toml

# systemd
sed "s|@LAN@|$LAN|" "$SRC/deploy/homecam.service" > /etc/systemd/system/homecam.service

# 로그: 홈캠 전용 journald 네임스페이스(유닛의 LogNamespace=homecam). 메모리에만 둔다.
# 시스템 전체 journald 설정과 다른 서비스 로그는 건드리지 않는다. 조회: sudo journalctl --namespace=homecam
install -m 0644 "$SRC/deploy/journald-homecam.conf" /etc/systemd/journald@homecam.conf
# 설정이 바뀌었을 때 홈캠 네임스페이스 인스턴스만 다시 읽힌다(돌고 있을 때만. 전역 journald 는 재시작하지 않음)
systemctl try-restart systemd-journald@homecam.service || true

# ufw: 집 대역에서만. 8443 = 웹 HTTPS(스마트폰), 8080 = HTTP(허브 /hub/ 만, 그 밖은 8443 으로 안내).
# 포트를 설정에서 바꿨으면 HOMECAM_WEB_PORT, HOMECAM_HUB_PORT 로 넘긴다.
# 영상통화 미디어는 스마트폰과 공기계가 직접 주고받아 RPi 포트가 필요 없다
if command -v ufw >/dev/null 2>&1; then
  ufw allow from "$LAN" to any port "${HOMECAM_WEB_PORT:-8443}" proto tcp comment homecam-web
  ufw allow from "$LAN" to any port "${HOMECAM_HUB_PORT:-8080}" proto tcp comment homecam-hub
else
  echo "경고: ufw 가 없습니다(sudo apt install ufw). 세 겹 제한 중 하나가 빠집니다."
fi

systemctl daemon-reload
systemctl enable homecam.service
systemctl restart homecam.service
systemctl --no-pager --lines=5 status homecam.service || true
