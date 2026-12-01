# -*- coding: utf-8 -*-
"""纯 Python RFC 8032 Ed25519 验签（只做 verify，不含任何私钥/签名 API）。

用途：规则市场安装规则包前校验发布者签名。为了保持"零第三方依赖"，
这里用标准库实现扩展扭曲爱德华兹曲线运算：

  * 公钥 32 字节（压缩 y + x 符号位），签名 64 字节（R || S）
  * 严格解码：y < p、x 可恢复、重编码必须与输入逐字节一致（拒绝非规范编码）
  * 严格标量：0 <= S < L（拒绝可延展签名）
  * 拒绝小阶公钥（[8]A == 单位元）
  * 验签方程用无 cofactor 形式：[S]B == R + [k]A

性能：4 位固定窗口 + 扩展坐标，单次验签在本机约 3-6 ms（目标 < 10 ms）。

内部下划线函数（点运算/标量乘）只为测试向量与工具链复用，不是签名 API。
本模块不导入项目内其它模块，可被任意层安全导入。
"""

import hashlib

# ----------------------------------------------------------------------
# 曲线常数
# ----------------------------------------------------------------------

P = (1 << 255) - 19
L = (1 << 252) + 27742317777372353535851937790883648493

_D = (-121665 * pow(121666, P - 2, P)) % P
_D2 = (2 * _D) % P
_SQRT_M1 = pow(2, (P - 1) // 4, P)

# 基点 B：y = 4/5，x 取偶数分支
_BY = (4 * pow(5, P - 2, P)) % P
_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
BASE = (_BX % P, _BY % P, 1, (_BX * _BY) % P)
IDENT = (0, 1, 1, 0)

ENCODED_LEN = 32
SIGNATURE_LEN = 64


# ----------------------------------------------------------------------
# 点运算（扩展坐标，a = -1）
# ----------------------------------------------------------------------

def _add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % P
    b = (y1 + x1) * (y2 + x2) % P
    c = t1 * _D2 % P * t2 % P
    d = z1 * 2 * z2 % P
    e = b - a
    f = d - c
    g = d + c
    h = b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _dbl(p1):
    x1, y1, z1, _t1 = p1
    a = x1 * x1 % P
    b = y1 * y1 % P
    c = 2 * z1 * z1 % P
    d = -a
    e = (x1 + y1) * (x1 + y1) % P - a - b
    g = d + b
    f = g - c
    h = d - b
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(point, scalar):
    """标量乘（4 位固定窗口）。scalar 为 Python 整数。"""
    scalar = int(scalar)
    if scalar == 0:
        return IDENT
    if scalar < 0:
        return _mul(((-point[0]) % P, point[1], point[2], (-point[3]) % P), -scalar)
    table = [IDENT, point]
    cur = point
    for _ in range(14):
        cur = _add(cur, point)
        table.append(cur)
    res = IDENT
    started = False
    for shift in range(252, -4, -4):
        if started:
            res = _dbl(_dbl(_dbl(_dbl(res))))
        nibble = (scalar >> shift) & 15
        if nibble:
            res = _add(res, table[nibble])
            started = True
    return res


def _is_identity(point):
    x, y, z, _t = point
    return x % P == 0 and (y - z) % P == 0


def _encode(point):
    """扩展坐标 -> 32 字节压缩编码。"""
    x, y, z, _t = point
    zinv = pow(z, P - 2, P)
    xa = x * zinv % P
    ya = y * zinv % P
    return (ya | ((xa & 1) << 255)).to_bytes(ENCODED_LEN, "little")


def _decode(data):
    """严格解码 32 字节公钥/点。失败返回 None。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) != ENCODED_LEN:
        return None
    raw = bytes(data)
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    sign = raw[31] >> 7
    if y >= P:
        return None
    y2 = y * y % P
    u = (y2 - 1) % P
    v = (_D * y2 + 1) % P
    x = _sqrt_ratio(u, v)
    if x is None:
        return None
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = P - x
    point = (x, y, 1, x * y % P)
    # 重编码一致性：拒绝 y >= p 、x 符号位与 0 等非规范写法
    if _encode(point) != raw:
        return None
    return point


def _sqrt_ratio(u, v):
    """返回 sqrt(u/v) 的一个根，不存在返回 None。"""
    u %= P
    v %= P
    if v == 0:
        return None
    v3 = v * v % P * v % P
    v7 = v3 * v3 % P * v % P
    r = u * v3 % P * pow(u * v7 % P, (P - 5) // 8, P) % P
    check = v * r % P * r % P
    if check == u:
        return r
    if check == (-u) % P:
        return r * _SQRT_M1 % P
    return None


# ----------------------------------------------------------------------
# 验签
# ----------------------------------------------------------------------

def _hash_to_scalar(parts):
    h = hashlib.sha512()
    for part in parts:
        h.update(part)
    return int.from_bytes(h.digest(), "little") % L


def verify(public_key, msg, signature):
    """RFC 8032 Ed25519 验签。

    public_key: 32 字节；msg: bytes；signature: 64 字节。
    任何长度/编码/数学校验失败都返回 False，绝不抛异常。
    """
    try:
        return _verify(public_key, msg, signature)
    except Exception:
        return False


def _verify(public_key, msg, signature):
    if not isinstance(public_key, (bytes, bytearray)):
        return False
    if not isinstance(signature, (bytes, bytearray)):
        return False
    if not isinstance(msg, (bytes, bytearray, memoryview)):
        return False
    if len(public_key) != ENCODED_LEN or len(signature) != SIGNATURE_LEN:
        return False

    sig = bytes(signature)
    r_bytes = sig[:32]
    s = int.from_bytes(sig[32:], "little")
    if s >= L:                                   # 可延展签名
        return False

    a_point = _decode(bytes(public_key))
    if a_point is None:                          # 公钥不可解码
        return False
    if _is_identity(_mul(a_point, 8)):           # 小阶公钥
        return False
    r_point = _decode(r_bytes)
    if r_point is None:                          # R 不可解码
        return False

    k = _hash_to_scalar((r_bytes, bytes(public_key), bytes(msg)))
    left = _mul(BASE, s)
    right = _add(r_point, _mul(a_point, k))
    return _is_identity(_add(left, _neg(right)))


def _neg(point):
    x, y, z, t = point
    return ((-x) % P, y, z, (-t) % P)


def verify_hex(public_key_hex, msg, signature_hex):
    """十六进制入口；输入非法返回 False。"""
    try:
        pk = bytes.fromhex(str(public_key_hex))
        sig = bytes.fromhex(str(signature_hex))
    except (TypeError, ValueError):
        return False
    return verify(pk, msg, sig)


# ----------------------------------------------------------------------
# 内部辅助（测试/工具复用的曲线运算，不是签名 API）
# ----------------------------------------------------------------------

def _base_mult(scalar):
    """[scalar]B 的扩展坐标点。仅供测试构造向量。"""
    return _mul(BASE, scalar)


# ----------------------------------------------------------------------
# RFC 8032 测试向量（第 7.1 节）
# ----------------------------------------------------------------------

RFC8032_VECTORS = (
    {
        "name": "TEST 1 (empty message)",
        "public": "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "message": "",
        "signature": ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555"
                      "fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    },
    {
        "name": "TEST 2 (1 byte 0x72)",
        "public": "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "message": "72",
        "signature": ("92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da0"
                      "85ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    },
    {
        "name": "TEST 3 (2 bytes af82)",
        "public": "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "message": "af82",
        "signature": ("6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
                      "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
    },
)


def self_test():
    """跑一遍内置向量，返回 (通过数, 总数)。供 CI/诊断使用。"""
    ok = 0
    for vec in RFC8032_VECTORS:
        pk = bytes.fromhex(vec["public"])
        msg = bytes.fromhex(vec["message"])
        sig = bytes.fromhex(vec["signature"])
        if verify(pk, msg, sig):
            ok += 1
    return ok, len(RFC8032_VECTORS)


__all__ = ["verify", "verify_hex", "self_test", "RFC8032_VECTORS",
           "ENCODED_LEN", "SIGNATURE_LEN"]
