# -*- coding: utf-8 -*-
r"""
hs_dpapi -- Windows DPAPI 的最小封装（CryptProtectData / CryptUnprotectData）

只依赖 ctypes，不使用第三方库。用于把配对 token / 会话密钥等敏感字段
加密后落盘，避免同机其它普通用户或误拷贝文件直接读到明文。

注意：
  * DPAPI 绑定当前 Windows 用户（可选附加 entropy）；换用户或被复制到
    另一台机器时无法解密，这是预期行为，不是兼容性问题。
  * 非 Windows 或 API 不可用时，调用方应自行决定回退策略；本模块只抛
    OSError，不静默返回明文。
"""

import ctypes
from ctypes import wintypes

CRYPTPROTECT_UI_FORBIDDEN = 0x01

_DEFAULT_DESCRIPTION = "HeShu HS local state"
_ENTROPY = b"HeShuHS-DPAPI-v1"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _crypt32():
    if not hasattr(ctypes, "windll"):
        return None
    try:
        api = ctypes.windll.crypt32
        # 显式声明签名：默认 ctypes 会把指针/宽字符串按 32 位 int/ANSI 处理
        api.CryptProtectData.argtypes = [
            ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR,
            ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
        api.CryptProtectData.restype = wintypes.BOOL
        api.CryptUnprotectData.argtypes = [
            ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
        api.CryptUnprotectData.restype = wintypes.BOOL
        ctypes.windll.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        ctypes.windll.kernel32.LocalFree.restype = ctypes.c_void_p
        return api
    except Exception:
        return None


def available():
    """当前平台是否可用 DPAPI。"""
    return _crypt32() is not None


def _blob(data):
    raw = bytes(data or b"")
    buf = ctypes.create_string_buffer(raw, max(1, len(raw)))
    return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def protect(data, entropy=_ENTROPY):
    """明文 bytes -> DPAPI 密文 bytes；失败抛 OSError。"""
    api = _crypt32()
    if api is None:
        raise OSError("DPAPI 不可用（需要 Windows）")
    din, _keep_in = _blob(data)
    ent, _keep_ent = _blob(entropy) if entropy else (DATA_BLOB(0, None), None)
    dout = DATA_BLOB()
    ok = api.CryptProtectData(
        ctypes.byref(din), _DEFAULT_DESCRIPTION,
        ctypes.byref(ent) if entropy else None,
        None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dout))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dout.pbData, dout.cbData)
    finally:
        try:
            ctypes.windll.kernel32.LocalFree(dout.pbData)
        except Exception:
            pass


def unprotect(blob, entropy=_ENTROPY):
    """DPAPI 密文 bytes -> 明文 bytes；失败抛 OSError。"""
    api = _crypt32()
    if api is None:
        raise OSError("DPAPI 不可用（需要 Windows）")
    din, _keep_in = _blob(blob)
    ent, _keep_ent = _blob(entropy) if entropy else (DATA_BLOB(0, None), None)
    dout = DATA_BLOB()
    ok = api.CryptUnprotectData(
        ctypes.byref(din),
        None,
        ctypes.byref(ent) if entropy else None,
        None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dout))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dout.pbData, dout.cbData)
    finally:
        try:
            ctypes.windll.kernel32.LocalFree(dout.pbData)
        except Exception:
            pass
