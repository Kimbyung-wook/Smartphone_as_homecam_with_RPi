"""python -m homecam {serve,hash-password,gen-token,set-admin-password,set-web-password,set-rtsp-password}"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import secrets
import signal
import sys
import threading

from . import config as config_mod
from . import version
from .auth import hash_password, verify_password

ADMIN_PW_MIN = 12
RTSP_PW_MIN = 12   # RTSP 전용 암호(ST-04). 주소(rtsp://user:pw@...)에 그대로 넣을 수 있는 글자만
RTSP_PW_CHARS = "A-Za-z0-9._~-"
WEB_PW_MIN = 10   # 웹(손님) 암호. hash-password 와 같은 규칙(사용자 결정 0.3.18: 8 → 10자). 이미 쓰는 암호는 막지 않고 바꿀 때부터 적용


def set_admin_hash(path: str, new_hash: str) -> None:
    """설정 파일 [web] 의 admin_password_hash 를 바꾼다(없으면 password_hash 줄 뒤에 넣는다). 다른 줄은 그대로."""
    import re
    import tomllib
    text = open(path, encoding="utf-8").read()
    line = f'admin_password_hash = "{new_hash}"'
    m = re.search(r"(?m)^\[web\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text, re.S)
    if not m:
        raise ValueError("[web] 표가 없습니다")
    body = m.group(1)
    if re.search(r"(?m)^admin_password_hash\s*=", body):
        body = re.sub(r"(?m)^admin_password_hash\s*=.*$", lambda _: line, body, count=1)
    elif re.search(r"(?m)^password_hash\s*=.*$", body):
        body = re.sub(r"(?m)^(password_hash\s*=.*)$",
                      lambda mm: mm.group(1) + "\n# 관리자 암호(손님 모드). sudo sh /opt/homecam/set-admin-password.sh 로 바꾼다\n" + line,
                      body, count=1)
    else:
        body = line + "\n" + body
    out = text[:m.start(1)] + body + text[m.end(1):]
    if tomllib.loads(out)["web"].get("admin_password_hash") != new_hash:
        raise ValueError("설정 파일에 넣지 못했습니다")
    _write_config(path, out)


def set_web_hash(path: str, new_hash: str) -> None:
    """설정 파일 [web] 의 password_hash(웹·손님 암호)만 바꾼다(없으면 [web] 첫 줄에 넣는다). 다른 줄은 그대로."""
    import re
    import tomllib
    text = open(path, encoding="utf-8").read()
    line = f'password_hash = "{new_hash}"'
    m = re.search(r"(?m)^\[web\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text, re.S)
    if not m:
        raise ValueError("[web] 표가 없습니다")
    body = m.group(1)
    if re.search(r"(?m)^password_hash\s*=", body):
        body = re.sub(r"(?m)^password_hash\s*=[^\r\n]*", lambda _: line, body, count=1)
    else:
        body = line + "\n" + body
    out = text[:m.start(1)] + body + text[m.end(1):]
    web, old = tomllib.loads(out)["web"], tomllib.loads(text)["web"]
    if web.get("password_hash") != new_hash or web.get("admin_password_hash") != old.get("admin_password_hash"):
        raise ValueError("설정 파일에 넣지 못했습니다")
    _write_config(path, out)


def _rtsp_hash(path: str) -> str:
    """설정 파일의 RTSP 암호 해시(없으면 빈 값). 웹·관리자 암호가 RTSP 암호와 같지 않게 볼 때 쓴다(RT-02)."""
    import tomllib
    try:
        return str(tomllib.load(open(path, "rb")).get("rtsp", {}).get("password_hash", ""))
    except (OSError, ValueError):
        return ""


def set_rtsp_secret(path: str, ha1: str, pw_hash: str) -> None:
    """설정 파일 [rtsp] 의 digest_ha1·password_hash 를 바꾸고 enabled 를 켠다. [rtsp] 가 없으면 끝에 만든다.
    다른 표와 줄은 그대로 둔다."""
    import re
    import tomllib
    text = open(path, encoding="utf-8").read()
    want = {"digest_ha1": ha1, "password_hash": pw_hash, "enabled": True}
    lines = {"digest_ha1": f'digest_ha1 = "{ha1}"', "password_hash": f'password_hash = "{pw_hash}"',
             "enabled": "enabled = true"}
    m = re.search(r"(?m)^\[rtsp\][ \t]*\r?\n(.*?)(?=^\[|\Z)", text, re.S)
    if not m:
        sep = "" if text.endswith("\n") else "\n"
        out = (text + sep + "\n[rtsp]\n# SmartThings 앱 카메라 그룹용 RTSP(ST-04). 암호는 set-rtsp-password.sh 로 바꾼다\n"
               + "\n".join(lines.values()) + "\n")
    else:
        body = m.group(1)
        for k, line in lines.items():
            if re.search(rf"(?m)^{k}\s*=", body):
                body = re.sub(rf"(?m)^{k}\s*=[^\r\n]*", lambda _, ln=line: ln, body, count=1)
            else:
                body = line + "\n" + body
        out = text[:m.start(1)] + body + text[m.end(1):]
    new, old = tomllib.loads(out), tomllib.loads(text)
    others = lambda d: {k: v for k, v in d.items() if k != "rtsp"}   # noqa: E731
    if any(new.get("rtsp", {}).get(k) != v for k, v in want.items()) or others(new) != others(old):
        raise ValueError("설정 파일에 넣지 못했습니다")
    _write_config(path, out)


def _write_config(path: str, out: str) -> None:
    # 임시 파일은 처음부터 0640 으로 만들고 원래 파일의 소유자·그룹을 맞춘 뒤 바꾼다(토큰·해시가 잠시라도 0644 로 열리지 않게)
    tmp = path + ".tmp"
    try:
        os.unlink(tmp)   # 지난번에 남은 것
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(out)
        os.chmod(tmp, 0o640)   # umask 와 상관없이
        if hasattr(os, "chown"):
            st = os.stat(path)
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def main(argv=None) -> int:
    # Windows 콘솔에서도 한글이 깨지지 않게 출력을 UTF-8로
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="homecam", description="공기계 홈캠 RPi 서버")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="서버 실행")
    s.add_argument("--config", required=True)
    s.add_argument("--dev", action="store_true", help="필수 비밀값이 비어 있어도 실행(이 PC 시험용)")
    sub.add_parser("hash-password", help="웹 로그인 비밀번호 해시 만들기")
    sub.add_parser("gen-token", help="허브·공기계용 무작위 토큰 만들기")
    a = sub.add_parser("set-admin-password", help="관리자 암호(손님 모드) 정하기·바꾸기. 설정 파일에 해시를 쓴다")
    a.add_argument("--config", required=True)
    w = sub.add_parser("set-web-password", help="웹(손님) 암호 바꾸기. 설정 파일에 해시를 쓴다")
    w.add_argument("--config", required=True)
    r = sub.add_parser("set-rtsp-password", help="RTSP 전용 암호(SmartThings 앱 영상) 정하기. 설정 파일에 해시를 쓰고 RTSP 를 켠다")
    r.add_argument("--config", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "set-rtsp-password":
        import re
        import tomllib
        from .rtsp import digest_ha1
        try:
            raw = tomllib.load(open(args.config, "rb"))
        except (OSError, ValueError) as e:
            print(f"설정 파일을 읽지 못했습니다: {e}", file=sys.stderr)
            return 2
        web = raw.get("web", {})
        user = str(raw.get("rtsp", {}).get("user", "homecam"))
        if not config_mod.RTSP_USER.fullmatch(user):
            print("[rtsp] user 형식이 아닙니다(영문·숫자·._- 1~32자)", file=sys.stderr)
            return 2
        pw = getpass.getpass(f"새 RTSP 암호({RTSP_PW_MIN}~64자, 영문·숫자·._~- 만): ")
        if not re.fullmatch(rf"[{RTSP_PW_CHARS}]{{{RTSP_PW_MIN},64}}", pw):
            print(f"{RTSP_PW_MIN}~64자의 영문·숫자·._~- 로만 정하세요(주소에 그대로 넣기 때문)", file=sys.stderr)
            return 2
        if getpass.getpass("한 번 더: ") != pw:
            print("두 번 입력한 값이 다릅니다", file=sys.stderr)
            return 2
        for key, what in (("password_hash", "웹(손님)"), ("admin_password_hash", "관리자")):
            h = str(web.get(key, ""))
            if h and verify_password(pw, h):
                print(f"{what} 암호와 같습니다. 다른 암호로 정하세요", file=sys.stderr)
                return 2
        try:
            set_rtsp_secret(args.config, digest_ha1(user, pw), hash_password(pw))
        except (OSError, ValueError) as e:
            print(f"저장하지 못했습니다: {e}", file=sys.stderr)
            return 2
        print("RTSP 암호를 저장하고 RTSP 를 켰습니다. 홈캠을 다시 시작하면 적용됩니다. "
              "같은 암호를 SmartThings 드라이버 설정에도 넣으세요")
        return 0

    if args.cmd == "set-web-password":
        import tomllib
        try:
            web = tomllib.load(open(args.config, "rb")).get("web", {})
        except (OSError, ValueError) as e:
            print(f"설정 파일을 읽지 못했습니다: {e}", file=sys.stderr)
            return 2
        admin_hash = str(web.get("admin_password_hash", ""))
        rtsp_hash = _rtsp_hash(args.config)
        pw = getpass.getpass(f"새 웹(손님) 암호({WEB_PW_MIN}자 이상): ")
        if len(pw) < WEB_PW_MIN:
            print(f"{WEB_PW_MIN}자 이상으로 정하세요", file=sys.stderr)
            return 2
        if len(pw) > 1024:
            print("너무 깁니다(1024자까지)", file=sys.stderr)
            return 2
        if getpass.getpass("한 번 더: ") != pw:
            print("두 번 입력한 값이 다릅니다", file=sys.stderr)
            return 2
        if admin_hash and verify_password(pw, admin_hash):
            print("관리자 암호와 같습니다. 다른 암호로 정하세요", file=sys.stderr)
            return 2
        if rtsp_hash and verify_password(pw, rtsp_hash):
            print("RTSP 암호와 같습니다. 다른 암호로 정하세요(RTSP 암호는 SmartThings 클라우드를 거침)", file=sys.stderr)
            return 2
        try:
            set_web_hash(args.config, hash_password(pw))
        except (OSError, ValueError) as e:
            print(f"저장하지 못했습니다: {e}", file=sys.stderr)
            return 2
        print("웹(손님) 암호를 저장했습니다. 홈캠을 다시 시작하면 적용되고, 모든 기기가 다시 로그인해야 합니다")
        return 0

    if args.cmd == "set-admin-password":
        import tomllib
        try:
            web = tomllib.load(open(args.config, "rb")).get("web", {})
        except (OSError, ValueError) as e:
            print(f"설정 파일을 읽지 못했습니다: {e}", file=sys.stderr)
            return 2
        web_hash = str(web.get("password_hash", ""))
        if not web_hash:
            print("웹 암호(web.password_hash)를 먼저 정하세요", file=sys.stderr)
            return 2
        pw = getpass.getpass(f"관리자 암호({ADMIN_PW_MIN}자 이상): ")
        if len(pw) < ADMIN_PW_MIN:
            print(f"{ADMIN_PW_MIN}자 이상으로 정하세요", file=sys.stderr)
            return 2
        if getpass.getpass("한 번 더: ") != pw:
            print("두 번 입력한 값이 다릅니다", file=sys.stderr)
            return 2
        if verify_password(pw, web_hash):
            print("웹(손님) 암호와 같습니다. 다른 암호로 정하세요", file=sys.stderr)
            return 2
        rtsp_hash = _rtsp_hash(args.config)
        if rtsp_hash and verify_password(pw, rtsp_hash):
            print("RTSP 암호와 같습니다. 다른 암호로 정하세요(RTSP 암호는 SmartThings 클라우드를 거침)", file=sys.stderr)
            return 2
        try:
            set_admin_hash(args.config, hash_password(pw))
        except (OSError, ValueError) as e:
            print(f"저장하지 못했습니다: {e}", file=sys.stderr)
            return 2
        print("관리자 암호를 저장했습니다. 홈캠을 다시 시작하면 적용되고, 모든 기기가 다시 로그인해야 합니다")
        return 0

    if args.cmd == "hash-password":
        pw = getpass.getpass(f"웹(손님) 암호({WEB_PW_MIN}자 이상): ")
        if len(pw) < WEB_PW_MIN:
            print(f"{WEB_PW_MIN}자 이상으로 정하세요", file=sys.stderr)
            return 2
        if getpass.getpass("한 번 더: ") != pw:
            print("두 번 입력한 값이 다릅니다", file=sys.stderr)
            return 2
        print(hash_password(pw))
        return 0
    if args.cmd == "gen-token":
        print(secrets.token_urlsafe(32))
        return 0

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as e:
        print(f"설정 오류: {e}", file=sys.stderr)
        return 2
    logging.basicConfig(level=getattr(logging, cfg.log_level, logging.INFO),
                        format="%(levelname)s %(name)s: %(message)s")
    if cfg.log_live_debug:
        # 실시간 시청 연결 하나하나의 시작·끝만 더 남긴다(다른 DEBUG 로그는 켜지 않음)
        logging.getLogger("homecam.live").setLevel(logging.DEBUG)
    problems = config_mod.check_ready(cfg)
    if problems and not args.dev:
        for p in problems:
            print(f"설정 오류: {p}", file=sys.stderr)
        return 2
    for p in problems:
        logging.warning("(개발 모드) %s", p)

    from .server import App, make_server, make_tls_server
    app = App(cfg)
    app.config_path = args.config
    logging.info("홈캠 서버 %s", version.label(app.version))
    srv = make_server(app)
    tls_srv = make_tls_server(app) if cfg.tls_enabled else None
    app.start()
    if cfg.rtsp_enabled:
        from .rtsp import RtspServer
        try:
            app.rtsp = RtspServer(app)
        except OSError as e:
            logging.error("RTSP 포트 %s 를 열지 못했습니다: %s (웹·허브는 계속 돕니다)", cfg.rtsp_port, e.strerror or e)
        else:
            app.rtsp.start()
    if tls_srv:
        threading.Thread(target=tls_srv.serve_forever, kwargs={"poll_interval": 0.5},
                         name="https", daemon=True).start()
        logging.info("홈캠 서버 시작: 웹 HTTPS 포트 %s, 허브 HTTP 포트 %s", cfg.tls_port, cfg.port)
    else:
        logging.info("홈캠 서버 시작: HTTP 포트 %s (HTTPS 꺼짐)", cfg.port)

    def stop(*_):
        app.state.hub_stop()   # 기다리는 허브 요청(최대 25초)을 바로 돌려보내 종료가 늦어지지 않게
        def run():
            if tls_srv:
                tls_srv.shutdown()
            srv.shutdown()
        threading.Thread(target=run, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.server_close()
        if tls_srv:
            tls_srv.server_close()
    if app.rtsp:
        app.rtsp.stop()
    app.stop()
    logging.info("홈캠 서버 종료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
