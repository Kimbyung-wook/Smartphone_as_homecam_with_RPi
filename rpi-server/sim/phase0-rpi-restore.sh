#!/bin/sh
# 0단계 부하 실측 끝: phase0-rpi-start.sh 전 설정으로 되돌리고 홈캠을 다시 시작한 뒤 백업을 지운다.
# 사용: sudo sh phase0-rpi-restore.sh
set -eu
CFG=/etc/homecam/config.toml
BAK=/root/homecam-config.phase0.bak
[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
[ -e "$BAK" ] || { echo "백업이 없습니다($BAK). 이미 되돌렸을 수 있습니다"; exit 1; }
cp -p "$BAK" "$CFG"
systemctl restart homecam
sleep 12
systemctl is-active homecam
if grep -q '^\[\[camera\]\]' "$CFG"; then echo "설정에 아직 [[camera]] 가 있습니다. 백업을 지우지 않습니다"; exit 1; fi
rm -f "$BAK"
journalctl --namespace=homecam --since "-20s" --no-pager -o cat | grep -E "서버 시작|이벤트 스트림|오류|ERROR" || true
echo "되돌림 끝. 공기계 1대(cam1) 설정, 백업 지움"
