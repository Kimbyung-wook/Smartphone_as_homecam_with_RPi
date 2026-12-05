"""src/hmac_sha256.lua 를 Python hashlib·hmac 과 맞춰 보는 시험.

- 실행: python -X utf8 edge-driver/tests/hmac_test.py
- RFC 4231 시험 벡터, 길이 0~300바이트 임의 메시지, 64바이트보다 긴 키, hex·비교 함수
"""
import hashlib, hmac, os, random, sys, time
from lupa import lua53

lua = lua53.LuaRuntime(encoding=None)
src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "hmac_sha256.lua")
H = lua.execute(open(src, "rb").read())

failures = []
def check(label, got, want):
    ok = got == want
    print(("OK  " if ok else "FAIL"), label, "" if ok else f"\n     got={got!r}\n    want={want!r}")
    if not ok:
        failures.append(label)

# RFC 4231
vectors = [
    (b"\x0b" * 20, b"Hi There", "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
    (b"Jefe", b"what do ya want for nothing?", "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
    (b"\xaa" * 20, b"\xdd" * 50, "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"),
    (b"\xaa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First",
     "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"),
]
check("RFC 4231 시험 벡터 4개", [H.hmac_hex(k, m) for k, m, _ in vectors], [h.encode() for _, _, h in vectors])

# RPi 담당이 준 서명 시험 벡터(IFH 서명 문자열 형식)
_tok, _nonce, _what, _body = b"h" * 32, b"0123456789abcdef" * 2, b"GET /hub/status", b'{"ok":true}'
_text = b"homecam-hub-v1\n" + _what + b"\n" + _nonce + b"\n" + _body
check("IFH 서명 시험 벡터(RPi 담당)", H.hmac_hex(_tok, _text), hmac.new(_tok, _text, hashlib.sha256).hexdigest().encode())

check("SHA-256 빈 문자열", H.hex(H.sha256(b"")), hashlib.sha256(b"").hexdigest().encode())

rnd = random.Random(1)
bad = []
for n in list(range(0, 130)) + [255, 300, 1000]:
    m = bytes(rnd.getrandbits(8) for _ in range(n))
    k = bytes(rnd.getrandbits(8) for _ in range(rnd.choice([0, 1, 16, 32, 63, 64, 65, 100])))
    if H.hex(H.sha256(m)) != hashlib.sha256(m).hexdigest().encode():
        bad.append(("sha", n))
    if H.hmac_hex(k, m) != hmac.new(k, m, hashlib.sha256).hexdigest().encode():
        bad.append(("hmac", n, len(k)))
check("길이 0~129, 255, 300, 1000바이트 임의 메시지·키 133가지", bad, [])

check("equal: 같음·다름·길이 다름·nil", [H.equal(b"abc", b"abc"), H.equal(b"abc", b"abd"), H.equal(b"abc", b"ab"),
                                        H.equal(b"abc", None)], [True, False, False, False])

# 속도 참고(PC). 허브는 더 느리다.
body = b'{"ok": true, "motion": "inactive", "motion_seq": 12, "sound": "not detected", "sound_seq": 3, ' \
       b'"call_enabled": false, "call_allow_remaining_s": 0, "camera_ok": true, "nonce": "' + b"a" * 32 + b'"}'
t = time.perf_counter()
for _ in range(100):
    H.hmac_hex(b"k" * 43, body)
print("참고: 상태 응답 크기(%d바이트) HMAC 한 번 %.2f ms (PC, lupa)" % (len(body), (time.perf_counter() - t) * 10))

print("\n실패:", failures if failures else "없음")
sys.exit(1 if failures else 0)
