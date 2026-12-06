#!/bin/sh
# 0단계 부하 실측(RT-31 변형) 시작: RPi 설정을 공기계 3대([[camera]])로 바꾸고 홈캠을 다시 시작한다.
# - cam1 = 지금 공기계 값 그대로. b·c = PC camsim(<PC 주소>:8092, :8093). 토큰은 지금 공기계 토큰을 그대로 쓴다
#   (PC camsim 설정 config.dev-load.toml 의 camera.token 이 RPi 와 같은 값이다)
# - 지금 설정은 /root/homecam-config.phase0.bak 에 두고, 끝나면 phase0-rpi-restore.sh 로 되돌린다
# - IP·토큰·비밀값은 이 파일에 없다. PC 주소만 인자로 받는다
# 사용: sudo sh phase0-rpi-start.sh <PC 주소>
set -eu
PC="${1:?PC 주소를 인자로 주세요}"
CFG=/etc/homecam/config.toml
BAK=/root/homecam-config.phase0.bak
[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
[ ! -e "$BAK" ] || { echo "백업이 이미 있습니다($BAK). 앞 시험을 되돌렸는지 확인하세요"; exit 1; }
cp -p "$CFG" "$BAK"
python3 - "$CFG" "$PC" <<'PY'
import re, sys, tomllib
path, pc = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
raw = tomllib.loads(text)
cam = raw.get("camera")
if not isinstance(cam, dict):
    sys.exit("[camera] 하나 설정이 아닙니다(이미 [[camera]] 인가요?)")
m = re.search(r"(?m)^\[camera\][ \t]*\n(.*?)(?=^\[|\Z)", text, re.S)
body = m.group(1).rstrip("\n") + "\n"
tok = re.search(r'(?m)^token\s*=.*$', body).group(0)
new = '[[camera]]\nid = "cam1"\n' + body + "\n"
for cid, port in (("b", 8092), ("c", 8093)):
    new += f'[[camera]]\nid = "{cid}"\nbase_url = "http://{pc}:{port}"\n{tok}\n\n'
out = text[:m.start()] + new + text[m.end():]
tomllib.loads(out)   # 형식 확인
open(path, "w", encoding="utf-8").write(out)
print("설정을 공기계 3대(cam1, b, c)로 바꿈")
PY
systemctl restart homecam
sleep 12
systemctl is-active homecam
journalctl --namespace=homecam --since "-20s" --no-pager -o cat | grep -E "서버 시작|이벤트 스트림|오류|ERROR" || true
echo "위에 '공기계(b) 이벤트 스트림 연결', '공기계(c) 이벤트 스트림 연결'이 보이면 준비 끝"
