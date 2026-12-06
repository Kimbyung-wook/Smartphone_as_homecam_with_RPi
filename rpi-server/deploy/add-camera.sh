#!/bin/sh
# 공기계 한 대를 RPi 설정에 더한다([[camera]] 블록 추가). 여러 대 설정 절차는 README·설계 문서 참고.
# - 지금 설정이 [camera] 하나면 [[camera]] id "cam1" 으로 바꾼 뒤 새 블록을 뒤에 붙인다(첫 공기계 값은 그대로)
# - 토큰은 파일로 받는다(명령줄·화면·로그에 남기지 않음). 다 쓰면 토큰 파일은 지운다
# - 지금 설정은 /root/homecam-config.camera.<시각>.bak(root:root 600)에 둔다. 이 스크립트가 만든 백업은 최근 2개만 남긴다(NET-08)
#   되돌리려면 그 파일을 /etc/homecam/config.toml 로 복사하고(root:homecam 0640) 재시작
#   옛 이름(/root/homecam-config.<시각>.bak) 백업은 지우지 않는다
# - 홈캠만 다시 시작한다. 센서 쪽 서비스·포트·전역 설정은 건드리지 않는다
# 사용: sudo sh add-camera.sh <id> <이름> <http://공기계 주소:포트> <토큰 파일> [첫 공기계 이름]
set -eu
CID="${1:?id}"; NAME="${2:?이름}"; URL="${3:?base_url}"; TOKF="${4:?토큰 파일}"; FIRST="${5:-}"
CFG=/etc/homecam/config.toml
[ "$(id -u)" = 0 ] || { echo "sudo 로 실행하세요"; exit 1; }
[ -s "$TOKF" ] || { echo "토큰 파일이 없거나 비었습니다"; exit 1; }
BAK=/root/homecam-config.camera.$(date +%Y%m%d-%H%M%S).bak
(umask 077; cp "$CFG" "$BAK")
chown root:root "$BAK"; chmod 0600 "$BAK"
trap 'rm -f "$BAK"' EXIT   # 설정을 바꾸지 못하고 끝나면 이번 백업은 지운다
python3 - "$CFG" "$CID" "$NAME" "$URL" "$TOKF" "$FIRST" <<'PY'
import json, re, sys, tomllib
path, cid, name, url, tokf, first = sys.argv[1:7]
if not re.fullmatch(r"[a-z0-9_-]{1,16}", cid):
    sys.exit("id 는 영문 소문자·숫자·-·_ 1~16자입니다")
if not re.fullmatch(r"http://[^/\s]+:\d+", url):
    sys.exit("주소는 http://<공기계 주소>:<포트> 형식입니다")
tok = open(tokf, encoding="utf-8").read().strip()
if len(tok) < 20 or not re.fullmatch(r"[A-Za-z0-9_-]+", tok):
    sys.exit("토큰 형식이 이상합니다(gen-token 값인지 확인)")
text = open(path, encoding="utf-8").read()
raw = tomllib.loads(text)
cam = raw.get("camera")
q = lambda s: json.dumps(s, ensure_ascii=False)   # TOML 기본 문자열과 같은 따옴표·이스케이프
if isinstance(cam, dict):
    # [camera] 하나 → [[camera]] id "cam1"(옛 설정이 쓰던 id. 웹 기억값·접속 기록·파일 이름이 이어진다)
    m = re.search(r"(?m)^\[camera\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text, re.S)
    body = m.group(1).rstrip("\r\n") + "\n"
    head = '[[camera]]\nid = "cam1"\n' + (f"name = {q(first)}\n" if first and "name" not in cam else "")
    text = text[:m.start()] + head + body + "\n" + text[m.end():]
    cams = [{"id": "cam1", "token": cam.get("token"), "base_url": cam.get("base_url")}]
elif isinstance(cam, list):
    cams = cam
else:
    sys.exit("camera 설정이 없습니다")
for c in cams:
    if c.get("id") == cid:
        sys.exit(f"id {cid} 는 이미 있습니다")
    if c.get("token") == tok:
        sys.exit("다른 공기계와 같은 토큰입니다. 공기계마다 다른 값을 쓰세요")
    if str(c.get("base_url", "")).rstrip("/") == url:
        sys.exit("다른 공기계와 같은 주소입니다")
# 마지막 [[camera]] 블록 뒤(다음 표 앞)에 새 블록을 넣는다
blocks = list(re.finditer(r"(?m)^\[\[camera\]\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text, re.S))
end = blocks[-1].end()
new = f"[[camera]]\nid = {q(cid)}\nname = {q(name)}\nbase_url = {q(url)}\ntoken = {q(tok)}\n\n"
out = text[:end] + new + text[end:]
parsed = tomllib.loads(out)   # 형식 확인
ids = [c["id"] for c in parsed["camera"]]
open(path, "w", encoding="utf-8").write(out)
print("공기계:", ", ".join(ids))
PY
trap - EXIT
chown root:homecam "$CFG"; chmod 0640 "$CFG"
rm -f "$TOKF"
echo "백업: $BAK"
# 옛 토큰이 든 백업이 쌓이지 않게 이 스크립트가 만든 것은 최근 2개만 둔다(이름에 시각이 있어 정렬 순서 = 시간 순서)
ls -1 /root/homecam-config.camera.*.bak 2>/dev/null | sort -r | tail -n +3 | while read -r f; do rm -f "$f"; done
systemctl restart homecam
sleep 3
systemctl is-active homecam
