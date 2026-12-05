-- 순수 Lua 5.3 SHA-256 / HMAC-SHA256 (FIPS 180-4, RFC 2104)
-- Edge 허브 Lua에는 해시 모듈이 없어 드라이버에 넣는다(IFH 서명 검증).
-- Lua 5.3의 64비트 정수와 비트 연산자만 쓴다. 32비트 값은 & 0xffffffff로 자른다.

local M = {}

local MASK = 0xffffffff

local K = {
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
}

local function rotr(x, n)
  return ((x >> n) | (x << (32 - n))) & MASK
end

local function process(block, H)
  local w = {}
  for i = 0, 15 do
    local a, b, c, d = block:byte(i * 4 + 1, i * 4 + 4)
    w[i] = (a << 24) | (b << 16) | (c << 8) | d
  end
  for i = 16, 63 do
    local v15, v2 = w[i - 15], w[i - 2]
    local s0 = rotr(v15, 7) ~ rotr(v15, 18) ~ (v15 >> 3)
    local s1 = rotr(v2, 17) ~ rotr(v2, 19) ~ (v2 >> 10)
    w[i] = (w[i - 16] + s0 + w[i - 7] + s1) & MASK
  end
  local a, b, c, d, e, f, g, h = H[1], H[2], H[3], H[4], H[5], H[6], H[7], H[8]
  for i = 0, 63 do
    local S1 = rotr(e, 6) ~ rotr(e, 11) ~ rotr(e, 25)
    local ch = (e & f) ~ ((~e) & g)
    local t1 = (h + S1 + (ch & MASK) + K[i + 1] + w[i]) & MASK
    local S0 = rotr(a, 2) ~ rotr(a, 13) ~ rotr(a, 22)
    local maj = (a & b) ~ (a & c) ~ (b & c)
    local t2 = (S0 + maj) & MASK
    h, g, f, e, d, c, b, a = g, f, e, (d + t1) & MASK, c, b, a, (t1 + t2) & MASK
  end
  H[1] = (H[1] + a) & MASK; H[2] = (H[2] + b) & MASK
  H[3] = (H[3] + c) & MASK; H[4] = (H[4] + d) & MASK
  H[5] = (H[5] + e) & MASK; H[6] = (H[6] + f) & MASK
  H[7] = (H[7] + g) & MASK; H[8] = (H[8] + h) & MASK
end

-- SHA-256 다이제스트(32바이트 문자열)
function M.sha256(msg)
  local H = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 }
  local len = #msg
  local pad = 64 - ((len + 9) % 64)
  if pad == 64 then pad = 0 end
  local bits = len * 8
  local tail = "\128" .. string.rep("\0", pad)
  local lenbytes = {}
  for i = 7, 0, -1 do
    lenbytes[#lenbytes + 1] = string.char((bits >> (i * 8)) & 0xff)
  end
  local data = msg .. tail .. table.concat(lenbytes)
  for i = 1, #data, 64 do
    process(data:sub(i, i + 63), H)
  end
  local out = {}
  for i = 1, 8 do
    local v = H[i]
    out[i] = string.char((v >> 24) & 0xff, (v >> 16) & 0xff, (v >> 8) & 0xff, v & 0xff)
  end
  return table.concat(out)
end

local function xor_pad(key, byte)
  local out = {}
  for i = 1, 64 do
    out[i] = string.char(((key:byte(i) or 0) ~ byte) & 0xff)
  end
  return table.concat(out)
end

-- HMAC-SHA256(32바이트 문자열)
function M.hmac(key, msg)
  if #key > 64 then key = M.sha256(key) end
  return M.sha256(xor_pad(key, 0x5c) .. M.sha256(xor_pad(key, 0x36) .. msg))
end

function M.hex(s)
  return (s:gsub(".", function(c) return string.format("%02x", c:byte()) end))
end

function M.hmac_hex(key, msg)
  return M.hex(M.hmac(key, msg))
end

-- 길이가 같으면 끝까지 비교한다(값에 따라 걸리는 시간이 달라지지 않게)
function M.equal(a, b)
  if type(a) ~= "string" or type(b) ~= "string" or #a ~= #b then return false end
  local diff = 0
  for i = 1, #a do
    diff = diff | (a:byte(i) ~ b:byte(i))
  end
  return diff == 0
end

return M
