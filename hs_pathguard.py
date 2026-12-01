# -*- coding: utf-8 -*-
"""统一路径护栏（A1 / A5 / A14 / P2 长路径）。

设计要点：
  1. Windows junction / symlink 的 os.path.islink() 结果不可靠（junction 返回 False），
     因此这里同时检查 FILE_ATTRIBUTE_REPARSE_POINT / os.path.isjunction，并解析
     最终路径（GetFinalPathNameByHandleW -> os.path.realpath 回退）。
  2. 任何作为 os.walk top 的路径，只要自身或任一祖先是 junction，一律拒绝。
  3. 长路径支持 Windows \\\\?\\ 前缀；所有比较都在去掉前缀后做归一化。
  4. 本模块不 import 项目内其它模块，避免循环依赖。
"""
import ctypes
import os

_LONG = "\\\\?\\"

# Win32 常量
_FILE_READ_ATTRIBUTES = 0x0080
_FILE_SHARE_ALL = 0x00000007
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _kernel32():
    if os.name != "nt":
        return None
    try:
        return ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:
        try:
            return ctypes.windll.kernel32
        except Exception:
            return None


def norm(p):
    """字符串归一化：去 \\\\?\\ 前缀、展开 ~、normcase/normpath/abspath。"""
    if not isinstance(p, str) or not p:
        return ""
    s = p
    if s.startswith(_LONG):
        s = s[4:]
        # \\?\UNC\server\share -> \\server\share
        if s.upper().startswith("UNC\\"):
            s = "\\\\" + s[4:]
    try:
        s = os.path.expanduser(s)
    except Exception:
        pass
    return os.path.normcase(os.path.normpath(os.path.abspath(s)))


def long_path(p):
    """Windows 长路径：返回 \\\\?\\ 前缀形式；非 Windows 原样返回。

    已经是 \\\\?\\ 开头时直接返回；相对路径先转绝对路径。
    """
    if os.name != "nt" or not isinstance(p, str) or not p:
        return p
    if p.startswith(_LONG):
        return p
    abs_p = os.path.abspath(p)
    return _LONG + abs_p.replace("/", "\\")


def is_junction(p):
    """判断 junction / 目录重解析点。

    os.path.islink 在 Windows 上对 junction 返回 False，必须单独处理。
    优先用 Python 3.12 的 os.path.isjunction；回退用 GetFileAttributesW。
    """
    if not p or not isinstance(p, str):
        return False
    try:
        isj = getattr(os.path, "isjunction", None)
        if isj is not None and isj(p):
            return True
    except (OSError, ValueError):
        pass
    if os.name != "nt":
        return False
    try:
        k32 = _kernel32()
        if k32 is None:
            return False
        fn = k32.GetFileAttributesW
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_uint32
        attrs = fn(os.path.abspath(p))
        if attrs == 0xFFFFFFFF:
            return False
        if not (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
            return False
        # 符号链接由 os.path.islink 负责；这里只认 junction 与其它目录重解析点
        try:
            return not os.path.islink(p)
        except (OSError, ValueError):
            return True
    except Exception:
        return False


def _ancestors(p):
    """返回 p 自身以及所有父目录（不含盘符根）。"""
    cur = os.path.abspath(p)
    out = [cur]
    while True:
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        # 遇到盘符根就停止（盘符根自身不检查）
        if os.path.splitdrive(parent)[1].rstrip("\\/") == "":
            break
        out.append(parent)
        cur = parent
    return out


def junction_ancestor(p):
    """返回 p 自身/祖先中第一个 junction；没有则返回 ''。"""
    for a in _ancestors(p):
        if is_junction(a):
            return a
    return ""


def final_path(p, follow_reparse=True):
    """解析最终路径（优先 GetFinalPathNameByHandleW，回退 realpath）。"""
    if not p or not isinstance(p, str):
        return ""
    raw = os.path.abspath(p)
    if os.name == "nt" and follow_reparse and os.path.exists(raw):
        try:
            k32 = _kernel32()
            if k32 is not None:
                create = k32.CreateFileW
                create.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_void_p]
                create.restype = ctypes.c_void_p
                flags = _FILE_FLAG_BACKUP_SEMANTICS
                h = create(long_path(raw), _FILE_READ_ATTRIBUTES, _FILE_SHARE_ALL,
                           None, _OPEN_EXISTING, flags, None)
                if h not in (None, _INVALID_HANDLE_VALUE, 0):
                    try:
                        getfinal = k32.GetFinalPathNameByHandleW
                        getfinal.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                             ctypes.c_uint32, ctypes.c_uint32]
                        getfinal.restype = ctypes.c_uint32
                        buf = ctypes.create_unicode_buffer(32768)
                        n = getfinal(h, buf, 32768, 0)
                        if 0 < n < 32768 and buf.value:
                            return norm(buf.value)
                    finally:
                        try:
                            k32.CloseHandle.argtypes = [ctypes.c_void_p]
                            k32.CloseHandle.restype = ctypes.c_int
                            k32.CloseHandle(h)
                        except Exception:
                            pass
        except Exception:
            pass
    try:
        return norm(os.path.realpath(raw))
    except (OSError, ValueError):
        return norm(raw)


def resolve(p):
    """综合解析：先处理 junction 祖先（拼回相对尾巴），再做 realpath。

    这样安全根内的 junction 指向 Documents 时，最终路径会落在 Documents，
    护栏即可正确拒绝，而不是被 normpath 的字符串结果骗过。
    """
    if not p or not isinstance(p, str):
        return ""
    j = junction_ancestor(p)
    if j:
        base = final_path(j)
        if base:
            try:
                rel = os.path.relpath(os.path.abspath(p), j)
            except ValueError:
                rel = ""
            if rel and rel != ".":
                return norm(os.path.join(base, rel))
            return base
    return final_path(p)


def _expand(s):
    import re
    s = re.sub(r"%([^%]+)%",
               lambda m: os.environ.get(m.group(1), m.group(0)), s)
    return os.path.expandvars(s)


def _under(p, root):
    return bool(p) and bool(root) and (p == root or p.startswith(root + os.sep))


def _expand_list(items):
    out = []
    for x in items or []:
        x = _expand(x)
        if not x:
            continue
        n = norm(x)
        # P2：%TEMP% 被改成盘符根时，不允许它成为安全根
        drive, tail = os.path.splitdrive(n)
        if tail.rstrip("\\/") == "":
            continue
        out.append(n)
    return out


def default_roots():
    """返回 hs_rules 使用的 (safe, protected, excluded) 三组归一化路径。"""
    u = _expand("%USERPROFILE%")
    la = _expand("%LOCALAPPDATA%") or os.path.join(u, "AppData", "Local")
    ra = _expand("%APPDATA%") or os.path.join(u, "AppData", "Roaming")
    pd = _expand("%ProgramData%") or r"C:\ProgramData"
    wr = _expand("%SystemRoot%") or r"C:\Windows"
    safe = [la, ra, os.path.join(u, "AppData", "LocalLow"), pd,
            os.path.join(wr, "Temp"),
            os.path.join(wr, "SoftwareDistribution", "Download"),
            os.path.join(wr, "Logs"), os.path.join(wr, "Panther"),
            os.path.join(wr, "ServiceProfiles", "NetworkService", "AppData",
                         "Local", "Microsoft", "Windows", "DeliveryOptimization"),
            os.path.join(u, ".cache"), os.path.join(u, ".nuget"),
            os.path.join(u, ".gradle"), os.path.join(u, ".m2"),
            os.path.join(u, "go", "pkg"), os.path.join(u, ".cargo"),
            _expand("%TEMP%")]
    prot = [os.path.join(wr, "System32"), os.path.join(wr, "SysWOW64"),
            os.path.join(wr, "WinSxS"),
            _expand("%ProgramFiles%") or r"C:\Program Files",
            _expand("%ProgramFiles(x86)%") or r"C:\Program Files (x86)",
            os.path.join(u, "Documents"), os.path.join(u, "Desktop"),
            os.path.join(u, "Pictures"), os.path.join(u, "Music"),
            os.path.join(u, "Videos"),
            os.path.join(ra, "Microsoft", "Windows"),
            os.path.join(la, "Microsoft", "Windows"),
            os.path.join(pd, "Microsoft", "Windows"),
            os.path.join(pd, "Microsoft", "Windows Defender"),
            os.path.join(pd, "Microsoft", "Windows", "SystemData")]
    exc = [os.path.join(la, "Microsoft", "Windows", "INetCache"),
           os.path.join(la, "Microsoft", "Windows", "WER"),
           os.path.join(la, "Microsoft", "Windows", "Explorer")]
    return (_expand_list(safe), _expand_list(prot), _expand_list(exc))


_CRITICAL_CACHE = {}


def _critical_dirs():
    """分层黑名单：(严格子树, 仅精确匹配)。"""
    env_key = tuple(os.environ.get(k, "") for k in (
        "USERPROFILE", "SystemRoot", "ProgramData",
        "ProgramFiles", "ProgramFiles(x86)"))
    hit = _CRITICAL_CACHE.get(env_key)
    if hit is not None:
        return hit
    # 必须和 resolve() 用同一口径：norm() 可能保留 8.3 短名，
    # GetFinalPathNameByHandleW 返回长名，直接比较会漏判。
    u = resolve(_expand("%USERPROFILE%"))
    wr = resolve(_expand("%SystemRoot%"))
    pd = resolve(_expand("%ProgramData%"))
    pf = resolve(_expand("%ProgramFiles%"))
    pf86 = resolve(_expand("%ProgramFiles(x86)%"))
    # 严格子树：这些目录及其所有后代都拒绝
    strict = []
    if u:
        for name in ("Documents", "Desktop", "Pictures", "Music", "Videos",
                     "Downloads", "OneDrive"):
            strict.append(resolve(os.path.join(u, name)))
    if wr:
        for name in ("System32", "SysWOW64", "WinSxS", "Fonts"):
            strict.append(resolve(os.path.join(wr, name)))
    strict = [x for x in dict.fromkeys(strict) if x]
    # 仅精确匹配：其下的普通子目录（如 Program Files\Foo）是合法清理目标
    exact = [x for x in (u, wr, pd, pf, pf86) if x]
    if len(_CRITICAL_CACHE) > 8:
        _CRITICAL_CACHE.clear()
    _CRITICAL_CACHE[env_key] = (strict, exact)
    return _CRITICAL_CACHE[env_key]


def critical_guard(p):
    """通用最低护栏：拒绝盘符根 / 系统目录 / 用户根 / junction 逃逸。

    不要求目标落在安全根内，供 shredder / diskmap / 通用清理复用，
    避免"未传 guard 就什么都能删"。junction 祖先会被解析成最终路径，
    若最终落到 Documents 等严格黑名单则拒绝。
    """
    if not isinstance(p, str) or not p or "%" in p:
        return False, "环境变量未解析或路径为空"
    n = norm(p)
    drive, tail = os.path.splitdrive(n)
    if tail.rstrip("\\/") == "":
        return False, "拒绝盘符根目录"
    if is_junction(p):
        return False, "拒绝 junction / 目录重解析点作为清理目标"
    r = resolve(p)
    if not r:
        return False, "无法解析最终路径"
    if os.path.splitdrive(r)[1].rstrip("\\/") == "":
        return False, "最终路径指向盘符根目录"
    strict, exact = _critical_dirs()
    for c in strict:
        if r == c or _under(r, c):
            return False, "拒绝系统/用户关键目录：%s" % c
        if _under(c, r):
            return False, "拒绝位于关键目录之上的路径：%s" % c
    for c in exact:
        if r == c or _under(c, r):
            return False, "拒绝用户根目录：%s" % c
    return True, ""


_ROOT_RESOLVE_CACHE = {}


def clear_cache():
    """环境或 junction 变化后调用，清掉安全根/关键目录解析缓存。"""
    _ROOT_RESOLVE_CACHE.clear()
    _CRITICAL_CACHE.clear()


def safe_guard(p, roots=None):
    """完整安全根护栏（hs_rules.path_guard 的实现）。"""
    ok, why = critical_guard(p)
    if not ok:
        return False, why
    safe, prot, exc = roots if roots is not None else default_roots()
    # 安全根本身若是 junction，按最终路径比较，避免误伤 junctioned LOCALAPPDATA
    key = (tuple(safe), tuple(prot), tuple(exc))
    cached = _ROOT_RESOLVE_CACHE.get(key)
    if cached is None:
        cached = ([resolve(x) for x in safe],
                  [resolve(x) for x in prot],
                  [resolve(x) for x in exc])
        if len(_ROOT_RESOLVE_CACHE) > 8:
            _ROOT_RESOLVE_CACHE.clear()
        _ROOT_RESOLVE_CACHE[key] = cached
    safe, prot, exc = cached
    r = resolve(p)
    if any(r == x for x in safe):
        return False, "安全根目录本身不允许作为清理目标"
    if not any(_under(r, x) for x in safe):
        return False, "不在允许清理的安全根目录内"
    if any(_under(r, x) for x in prot) and not any(_under(r, x) for x in exc):
        return False, "属于受保护目录"
    return True, ""


def walk_targets(top):
    """给 os.walk 用的安全生成器：自动剪掉 junction 子目录。

    返回 (dirpath, dirnames, filenames)，调用方需 topdown=True。
    """
    for root, dirs, files in os.walk(top, topdown=True, onerror=lambda e: None):
        dirs[:] = [d for d in dirs if not is_junction(os.path.join(root, d))]
        yield root, dirs, files
