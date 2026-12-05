#!/bin/sh
# 홈캠 웹 HTTPS 인증서 만들기(TBD-06: 자체 CA + 스마트폰에 CA 설치).
#
# 사용
#   sudo sh make-certs.sh init  [설정 파일]   CA(없을 때만)와 서버 인증서를 만든다
#   sudo sh make-certs.sh renew [설정 파일]   같은 CA로 서버 인증서만 새로 만든다(스마트폰 재설치 없음)
#   sudo sh make-certs.sh show  [설정 파일]   만료일과 CA 지문(SHA-256), 이름 제약 여부를 보여 준다
#   sudo sh make-certs.sh rotate-ca [설정 파일]
#                                  CA를 새로 만들고(이름 제약 포함) 서버 인증서도 다시 만든다.
#                                  스마트폰마다 CA를 다시 설치해야 한다. PM·사용자가 정한 때에만 실행(SECR-04)
#   설정 파일 기본값: /etc/homecam/config.toml
#
# - 새로 만드는 CA에는 이름 제약(nameConstraints)을 넣는다(SECR-04). CA 키가 새도 홈캠 주소 밖의
#   인증서(은행·메일 사이트 등)는 스마트폰이 믿지 않는다
#   - 허용 IP: [tls] ca_permitted(CIDR 목록, 예: 집 대역). 없으면 san_ips 각 주소 하나씩(/32)
#   - 허용 이름: [tls] ca_permitted_names(도메인 목록, 그 아래 이름 모두 허용), 없으면 san_names.
#     둘 다 없으면 쓰지 않는 이름 하나만 허용(다른 모든 도메인 차단)
#   - 나중에 VPN 으로 접속할 계획이면 VPN 쪽 대역·이름도 미리 ca_permitted·ca_permitted_names 에 넣어 둔다
#     (넣어 두지 않으면 그때 CA를 다시 바꾸고 스마트폰마다 다시 설치해야 함)
#   - CA 이름에 만든 달을 붙인다(예: "Homecam Local CA 2026-12"). 스마트폰에서 옛 CA와 구분해 지울 수 있게
#   - 이미 있는 CA는 init 이 바꾸지 않는다(교체는 rotate-ca)
#
# - 파일 경로와 서버 주소(SAN)는 설정 파일 [tls] 에서 읽는다. 이 스크립트에 IP를 적지 않는다.
# - CA 개인키는 이 기기에만 둔다(root 600). 저장소, 메시지, 스마트폰으로 옮기지 않는다.
# - 서버 개인키는 homecam 600(서비스 계정만 읽음, PRT-10).
# - 기간: CA 3650일(10년), 서버 인증서 800일(Android Chrome 상한 825일보다 짧게).
# - 실제 RPi 에서는 사용자·PM 확인 뒤에만 실행한다.
set -eu

CMD=${1:-}
CONF=${2:-/etc/homecam/config.toml}
PY=${PYTHON:-python3}
CA_DAYS=3650
SERVER_DAYS=800
OWNER_GROUP=${HOMECAM_GROUP:-homecam}

[ -f "$CONF" ] || { echo "설정 파일이 없습니다: $CONF"; exit 1; }
command -v openssl >/dev/null 2>&1 || { echo "openssl 이 필요합니다(sudo apt install openssl)"; exit 1; }

# [tls] 값 읽기: 한 줄에 하나씩(cert_file, key_file, ca_file, ca_key_file, 그리고 san 목록)
read_conf() {
  "$PY" - "$CONF" <<'PYEOF'
import ipaddress, sys, tomllib
t = tomllib.load(open(sys.argv[1], "rb")).get("tls", {})
need = ("cert_file", "key_file", "ca_file", "ca_key_file")
miss = [k for k in need if not t.get(k)]
if miss:
    sys.exit("설정 [tls] 에 값이 없습니다: " + ", ".join(miss))
sans = []
for v in t.get("san_ips", []):
    sans.append("IP:" + str(ipaddress.ip_address(str(v).strip())))
for v in t.get("san_names", []):
    v = str(v).strip()
    if not v.replace("-", "").replace(".", "").isalnum():
        sys.exit("san_names 형식 오류")
    sans.append("DNS:" + v)
if not sans:
    sys.exit("설정 [tls] san_ips 에 RPi 고정 IP를 넣으세요")
nc = []
cidrs = t.get("ca_permitted") or [s[3:] for s in sans if s.startswith("IP:")]
for c in cidrs:
    net = ipaddress.ip_network(str(c).strip(), strict=False)
    nc.append(f"permitted;IP:{net.network_address}/{net.netmask}")
names = [str(v).strip() for v in t.get("ca_permitted_names", [])]
for v in names:
    if not v.replace("-", "").replace(".", "").isalnum():
        sys.exit("ca_permitted_names 형식 오류")
names = names or [s[4:] for s in sans if s.startswith("DNS:")]
for n in names or ["homecam.invalid"]:
    nc.append(f"permitted;DNS:{n}")
for k in need:
    print(t[k])
print(",".join(sans))
print("critical," + ",".join(nc))
PYEOF
}

CONF_OUT=$(read_conf) || exit 1
CERT=$(echo "$CONF_OUT" | sed -n 1p)
KEY=$(echo "$CONF_OUT" | sed -n 2p)
CA=$(echo "$CONF_OUT" | sed -n 3p)
CA_KEY=$(echo "$CONF_OUT" | sed -n 4p)
SAN=$(echo "$CONF_OUT" | sed -n 5p)
NAME_CONSTRAINTS=$(echo "$CONF_OUT" | sed -n 6p)

set_owner() {  # 파일, 모드, 소유: root(root 만) | group(root:서비스 그룹) | service(서비스 계정)
  chmod "$2" "$1"
  [ "$(id -u)" = 0 ] || return 0
  if [ "$3" = group ] && getent group "$OWNER_GROUP" >/dev/null 2>&1; then
    chown "root:$OWNER_GROUP" "$1"
  elif [ "$3" = service ] && id "$OWNER_GROUP" >/dev/null 2>&1; then
    chown "$OWNER_GROUP:$OWNER_GROUP" "$1"
  fi
}

make_ca() {
  if [ -f "$CA_KEY" ] && [ -f "$CA" ]; then
    echo "CA가 이미 있습니다. 그대로 씁니다: $CA"
    return
  fi
  umask 077
  mkdir -p "$(dirname "$CA_KEY")" "$(dirname "$CA")"
  openssl ecparam -name prime256v1 -genkey -noout -out "$CA_KEY"
  set_owner "$CA_KEY" 600 root
  openssl req -x509 -new -key "$CA_KEY" -sha256 -days "$CA_DAYS" \
    -subj "/CN=Homecam Local CA $(date +%Y-%m)" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" \
    -addext "nameConstraints=$NAME_CONSTRAINTS" \
    -out "$CA"
  set_owner "$CA" 644 group
  echo "CA를 만들었습니다: $CA (개인키는 $CA_KEY, 이 기기 밖으로 옮기지 마세요)"
  echo "이름 제약: $NAME_CONSTRAINTS"
}

rotate_ca() {
  # 예전 CA를 같은 폴더에 날짜를 붙여 남기고(되돌리기용) 새 CA를 만든다
  STAMP=$(date +%Y%m%d-%H%M%S)
  for f in "$CA_KEY" "$CA"; do
    [ -f "$f" ] && mv "$f" "$f.old-$STAMP"
  done
  make_ca
  echo "예전 CA는 .old-$STAMP 로 남겼습니다. 스마트폰마다 새 CA를 설치한 뒤 지우세요"
}

make_server() {
  [ -f "$CA_KEY" ] && [ -f "$CA" ] || { echo "CA가 없습니다. 먼저 init 을 실행하세요"; exit 1; }
  umask 077
  mkdir -p "$(dirname "$KEY")" "$(dirname "$CERT")"
  # 같은 폴더 안 임시 폴더(권한 700). 다 만든 뒤 mv 로 바꿔 넣는다
  TMP=$(mktemp -d "$(dirname "$KEY")/.make-certs.XXXXXX")
  trap 'rm -rf "$TMP"' EXIT
  openssl ecparam -name prime256v1 -genkey -noout -out "$TMP/server.key"
  openssl req -new -key "$TMP/server.key" -subj "/CN=Homecam" -out "$TMP/server.csr"
  cat > "$TMP/ext.cnf" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$SAN
authorityKeyIdentifier=keyid
subjectKeyIdentifier=hash
EOF
  openssl x509 -req -in "$TMP/server.csr" -CA "$CA" -CAkey "$CA_KEY" -CAcreateserial \
    -CAserial "$TMP/ca.srl" -sha256 -days "$SERVER_DAYS" -extfile "$TMP/ext.cnf" -out "$TMP/server.crt"
  openssl verify -CAfile "$CA" "$TMP/server.crt" >/dev/null
  # 다 만든 뒤에 바꿔 넣는다(중간에 실패해도 쓰던 인증서는 남음)
  mv "$TMP/server.key" "$KEY"
  set_owner "$KEY" 600 service   # 서버 개인키: 서비스 계정만 읽음(PRT-10)
  mv "$TMP/server.crt" "$CERT"
  set_owner "$CERT" 644 group
  echo "서버 인증서를 만들었습니다: $CERT ($SERVER_DAYS 일)"
  echo "적용: sudo systemctl restart homecam"
}

show() {
  [ -f "$CA" ] && echo "CA 만료: $(openssl x509 -in "$CA" -noout -enddate | cut -d= -f2)"
  [ -f "$CA" ] && echo "CA 지문 $(openssl x509 -in "$CA" -noout -fingerprint -sha256 | cut -d= -f2)"
  if [ -f "$CA" ]; then
    if openssl x509 -in "$CA" -noout -text | grep -q "Name Constraints"; then
      echo "CA 이름 제약: 있음"
    else
      echo "CA 이름 제약: 없음(rotate-ca 로 교체 가능, 스마트폰 재설치 필요)"
    fi
  fi
  [ -f "$CERT" ] && echo "서버 인증서 만료: $(openssl x509 -in "$CERT" -noout -enddate | cut -d= -f2)"
  return 0
}

case "$CMD" in
  init) make_ca; make_server; show ;;
  renew) make_server; show ;;
  show) show ;;
  rotate-ca) rotate_ca; make_server; show ;;
  *) echo "사용: sh make-certs.sh init|renew|show|rotate-ca [설정 파일]"; exit 1 ;;
esac
