"""python -m homecam {serve,hash-password,gen-token}"""

from __future__ import annotations

import argparse
import getpass
import logging
import secrets
import signal
import sys
import threading

from . import config as config_mod
from . import version
from .auth import hash_password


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
    args = ap.parse_args(argv)

    if args.cmd == "hash-password":
        pw = getpass.getpass("비밀번호: ")
        if len(pw) < 8:
            print("8자 이상으로 정하세요", file=sys.stderr)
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
    if tls_srv:
        threading.Thread(target=tls_srv.serve_forever, kwargs={"poll_interval": 0.5},
                         name="https", daemon=True).start()
        logging.info("홈캠 서버 시작: 웹 HTTPS 포트 %s, 허브 HTTP 포트 %s", cfg.tls_port, cfg.port)
    else:
        logging.info("홈캠 서버 시작: HTTP 포트 %s (HTTPS 꺼짐)", cfg.port)

    def stop(*_):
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
    app.stop()
    logging.info("홈캠 서버 종료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
