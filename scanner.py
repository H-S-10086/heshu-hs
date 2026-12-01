# -*- coding: utf-8 -*-
"""
垃圾文件扫描引擎
负责扫描系统中各类垃圾文件，并标注垃圾来源。
"""

import os
import shutil
import ctypes
import tempfile
import configparser
from pathlib import Path
from collections import defaultdict


def get_size(path):
    """安全获取文件/目录大小（字节）。

    性能说明：用 os.scandir 并复用 DirEntry 缓存的 stat 信息，
    比 os.walk + os.path.getsize 快约一个数量级。
    （os.path.getsize 会对每个文件单独发起一次 stat 系统调用，
      在装了杀毒软件的机器上每次调用都可能被拦截，大目录下会非常慢。）
    实测：14 万个文件的 Documents 目录，scandir 方案 0.8 秒，getsize 方案约 98 秒。
    """
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        stack = [path]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            else:
                                total += entry.stat(follow_symlinks=False).st_size
                        except (OSError, PermissionError):
                            continue
            except (OSError, PermissionError):
                continue
        return total
    except (OSError, PermissionError):
        return 0


def format_size(size_bytes):
    """将字节数格式化为易读字符串"""
    if size_bytes == 0:
        return "0 B"
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} PB"


class ScanResult:
    """单项扫描结果。

    paths     : 真正需要清理的路径列表（A2：不再用分号拼接字符串当协议）
    path      : 仅供界面展示的位置说明（可以是多个路径的摘要）
    cleanable : False 表示"提示项"，只展示、永不自动删除
    social    : 社交软件缓存，自动清理时需要额外的年龄阈值
    """

    def __init__(self, category, source, path, size, description="",
                 paths=None, cleanable=True, social=False):
        self.category = category      # 大分类：系统垃圾/微信专清/QQ专清/隐私痕迹/大文件...
        self.source = source          # 垃圾来源备注：如"Windows临时目录"
        self.path = path              # 展示用位置
        # paths=[] 表示“明确没有可删路径”（例如全部被护栏拦截），
        # 不能回退成把展示文本 path 当删除路径。
        if paths is not None:
            self.paths = list(paths)
        else:
            self.paths = [path] if path else []
        self.size = size              # 大小（字节）
        self.description = description  # 详细说明
        self.cleanable = bool(cleanable)
        self.social = bool(social)

    def __repr__(self):
        return f"<ScanResult {self.category}|{self.source}|{format_size(self.size)}>"


# 是否把"已接收的文件/附件"（FileRecv、Attachment、FileStorage\File 等）纳入扫描。
# 默认关闭：交互界面由勾选框控制，自动清理由 --include-social 控制。
_INCLUDE_SOCIAL_FILES = False


def set_social_include_files(flag):
    """供界面/自动清理脚本设置：是否包含已接收文件与附件"""
    global _INCLUDE_SOCIAL_FILES
    _INCLUDE_SOCIAL_FILES = bool(flag)


def get_social_include_files():
    return _INCLUDE_SOCIAL_FILES


# 正在运行的扫描引擎实例。界面上的「停止扫描」必须作用于这些真实实例，
# 而不是 CleanerApp.__init__ 中那个从未参与扫描的空壳引擎。
_ACTIVE_SCAN_ENGINES = []


def stop_all():
    """请求停止当前所有扫描任务。线程安全由 GIL + 幂等 stop 保证。"""
    for engine in list(_ACTIVE_SCAN_ENGINES):
        try:
            engine.stop()
        except Exception:
            pass
    _ACTIVE_SCAN_ENGINES[:] = []


def _display_paths(paths, limit=3):
    """把路径列表压成一段展示文本，避免表格里塞进一长串分号路径"""
    paths = [p for p in (paths or []) if p]
    if not paths:
        return ""
    shown = "；".join(paths[:limit])
    if len(paths) > limit:
        shown += f" 等 {len(paths)} 项"
    return shown


class ScanEngine:
    """垃圾文件扫描引擎"""

    def __init__(self, progress_callback=None):
        self.progress_callback = progress_callback
        self.results = []
        self._stop = False
        _ACTIVE_SCAN_ENGINES.append(self)
        if len(_ACTIVE_SCAN_ENGINES) > 64:
            del _ACTIVE_SCAN_ENGINES[:-64]

    def stop(self):
        self._stop = True

    def reset(self):
        self.results = []
        self._stop = False

    def _emit(self, percent, message):
        if self.progress_callback:
            self.progress_callback(percent, message)

    # ==================== 系统垃圾扫描 ====================

    def scan_system_temp(self):
        """扫描 Windows 系统临时目录 (C:\\Windows\\Temp)"""
        self._emit(5, "正在扫描系统临时文件...")
        path = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'Temp')
        size = get_size(path)
        if size > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="Windows系统临时目录",
                path=path,
                size=size,
                description="Windows 系统运行过程中产生的临时文件，可安全清理。"
            ))

    def scan_user_temp(self):
        """扫描用户临时目录 (%TEMP%)"""
        self._emit(10, "正在扫描用户临时文件...")
        path = tempfile.gettempdir()
        size = get_size(path)
        if size > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="用户临时目录",
                path=path,
                size=size,
                description="当前用户应用程序产生的临时文件，通常可安全删除。"
            ))

    def scan_recycle_bin(self):
        """扫描回收站：与清理口径一致，用 SHQueryRecycleBinW 统计当前用户"""
        self._emit(15, "正在扫描回收站...")
        total_size = 0
        if os.name == 'nt':
            try:
                import ctypes
                from ctypes import wintypes

                class _RBINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.DWORD),
                                ("i64Size", ctypes.c_longlong),
                                ("i64NumItems", ctypes.c_longlong)]

                info = _RBINFO()
                info.cbSize = ctypes.sizeof(info)
                fn = ctypes.windll.shell32.SHQueryRecycleBinW
                fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_RBINFO)]
                fn.restype = ctypes.c_long
                if fn(None, ctypes.byref(info)) == 0:
                    total_size = max(0, int(info.i64Size))
            except Exception:
                total_size = 0
        if total_size > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="回收站",
                path="回收站(所有盘符)",
                size=total_size,
                description="已删除文件的回收站暂存内容，清空后不可恢复。"
            ))

    def scan_windows_update_cache(self):
        """扫描 Windows 更新下载缓存"""
        self._emit(20, "正在扫描Windows更新缓存...")
        path = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                            'SoftwareDistribution', 'Download')
        size = get_size(path)
        if size > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="Windows更新下载缓存",
                path=path,
                size=size,
                description="Windows Update 下载的更新安装包缓存，安装完成后可清理。"
            ))

    def scan_prefetch(self):
        """扫描预读取文件"""
        self._emit(25, "正在扫描预读取文件...")
        path = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'Prefetch')
        size = get_size(path)
        if size > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="系统预读取缓存",
                path=path,
                size=size,
                description="Windows 预读取缓存文件，用于加速程序启动，可清理后由系统重建。"
            ))

    def scan_thumbnail_cache(self):
        """扫描缩略图缓存：paths 精确到 thumbcache 文件，避免误删 Explorer 目录其它内容"""
        self._emit(30, "正在扫描缩略图缓存...")
        local_appdata = os.environ.get('LOCALAPPDATA', '')
        base = os.path.join(local_appdata, 'Microsoft', 'Windows', 'Explorer')
        files = []
        total = 0
        if os.path.isdir(base):
            for f in os.listdir(base):
                if f.lower().startswith('thumbcache'):
                    fp = os.path.join(base, f)
                    s = get_size(fp)
                    if s > 0:
                        total += s
                        files.append(fp)
        if total > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="资源管理器缩略图缓存",
                path=_display_paths(files),
                paths=files,
                size=total,
                description="文件夹/图片缩略图缓存，清理后浏览图片会稍慢但会自动重建。"
            ))

    def scan_log_files(self):
        """扫描系统日志文件"""
        self._emit(35, "正在扫描系统日志文件...")
        total = 0
        paths = []
        for log_dir in [
            os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'Logs'),
            os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'Panther'),
        ]:
            if os.path.exists(log_dir):
                s = get_size(log_dir)
                if s > 0:
                    total += s
                    paths.append(log_dir)
        if total > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="Windows系统日志",
                path=_display_paths(paths),
                paths=paths,
                size=total,
                description="系统安装日志、错误日志等，用于排查问题后可清理。"
            ))

    def scan_memory_dumps(self):
        """扫描内存转储文件"""
        self._emit(40, "正在扫描内存转储文件...")
        total = 0
        files_found = []
        win_dir = os.environ.get('SystemRoot', r'C:\Windows')
        for dump_file in ['Memory.dmp', 'Minidump']:
            full = os.path.join(win_dir, dump_file)
            if os.path.exists(full):
                s = get_size(full)
                if s > 0:
                    total += s
                    files_found.append(full)
        if total > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="蓝屏内存转储文件",
                path=_display_paths(files_found),
                paths=files_found,
                size=total,
                description="系统崩溃(蓝屏)时生成的内存转储文件，用于诊断后可清理。"
            ))

    def scan_browser_cache(self):
        """扫描浏览器缓存：多 Profile + Code Cache/GPUCache/ShaderCache"""
        self._emit(45, "正在扫描浏览器缓存...")
        local_appdata = os.environ.get('LOCALAPPDATA', '')
        appdata = os.environ.get('APPDATA', '')
        total = 0
        detail = []
        paths = []

        chromium = [
            ("Chrome", os.path.join(local_appdata, 'Google', 'Chrome', 'User Data')),
            ("Edge", os.path.join(local_appdata, 'Microsoft', 'Edge', 'User Data')),
            ("Brave", os.path.join(local_appdata, 'BraveSoftware', 'Brave-Browser', 'User Data')),
            ("Vivaldi", os.path.join(local_appdata, 'Vivaldi', 'User Data')),
            ("Chromium", os.path.join(local_appdata, 'Chromium', 'User Data')),
            ("Opera", os.path.join(local_appdata, 'Opera Software', 'Opera Stable')),
        ]
        subs = ('Cache', 'Code Cache', 'GPUCache', 'ShaderCache', 'GrShaderCache',
                os.path.join('Service Worker', 'CacheStorage'))
        for label, root in chromium:
            if not os.path.isdir(root):
                continue
            try:
                if label == 'Opera':
                    profiles = ['']
                else:
                    profiles = [p for p in os.listdir(root)
                                if p == 'Default' or p.startswith('Profile ')]
            except Exception:
                continue
            for prof in profiles:
                base = os.path.join(root, prof) if prof else root
                for sub in subs:
                    p = os.path.join(base, sub)
                    if not os.path.isdir(p):
                        continue
                    s = get_size(p)
                    if s > 0:
                        total += s
                        paths.append(p)
                        detail.append("%s/%s/%s:%s" % (
                            label, prof or '.', sub, format_size(s)))

        # Firefox
        for ff_root in (os.path.join(appdata, 'Mozilla', 'Firefox', 'Profiles'),
                        os.path.join(local_appdata, 'Mozilla', 'Firefox', 'Profiles')):
            if not os.path.isdir(ff_root):
                continue
            try:
                profiles = os.listdir(ff_root)
            except Exception:
                continue
            for prof in profiles:
                pdir = os.path.join(ff_root, prof)
                for sub in ('cache2', 'startupCache', 'shader-cache'):
                    p = os.path.join(pdir, sub)
                    if not os.path.isdir(p):
                        continue
                    s = get_size(p)
                    if s > 0:
                        total += s
                        paths.append(p)
                        detail.append("Firefox/%s/%s:%s" % (prof, sub, format_size(s)))

        if total > 0:
            self.results.append(ScanResult(
                category="系统垃圾",
                source="浏览器缓存文件",
                path=_display_paths(paths),
                paths=paths,
                size=total,
                description="; ".join(detail[:6]) + "。浏览网页产生的临时缓存，清理后网页首次打开略慢。"
            ))

    # ==================== 微信专清 ====================

    def scan_wechat(self):
        """扫描微信缓存（版本感知：3.x 旧目录 + 4.0 xwechat_files）"""
        self._emit(55, "正在扫描微信缓存...")
        user = os.environ.get('USERPROFILE', '')
        appdata = os.environ.get('APPDATA', '')
        include_files = _INCLUDE_SOCIAL_FILES
        clean_items = []      # [(path, size)]
        hint_items = []       # [(path, size)] 仅提示，不可清理

        # ---------- 微信 3.x：Documents\\WeChat Files\\<账号> ----------
        legacy_root = os.path.join(user, 'Documents', 'WeChat Files')
        if os.path.isdir(legacy_root):
            for acc in os.listdir(legacy_root):
                base = os.path.join(legacy_root, acc)
                if not os.path.isdir(base):
                    continue
                # 默认只清缓存与聊天图片/视频；FileStorage\File、Attachment 属于"已接收文件"
                default_subs = [
                    'Cache', 'Image', 'Video',
                    os.path.join('FileStorage', 'Cache'),
                    os.path.join('FileStorage', 'Image'),
                    os.path.join('FileStorage', 'Video'),
                ]
                optin_subs = [
                    'Attachment',
                    os.path.join('FileStorage', 'File'),
                    os.path.join('FileStorage', 'Attachment'),
                ]
                for sub in default_subs + (optin_subs if include_files else []):
                    p = os.path.join(base, sub)
                    if os.path.isdir(p):
                        s = get_size(p)
                        if s > 0:
                            clean_items.append((p, s))

        # ---------- 微信 4.0：Documents\\xwechat_files\\<账号> ----------
        new_root = os.path.join(user, 'Documents', 'xwechat_files')
        if os.path.isdir(new_root):
            for acc in os.listdir(new_root):
                base = os.path.join(new_root, acc)
                if not os.path.isdir(base) or acc.lower() in ('all_users', 'applet'):
                    continue
                # 只处理看起来像账号根目录的文件夹
                marks = ('msg', 'cache', 'image', 'video', 'attachment')
                if not any(os.path.isdir(os.path.join(base, m)) for m in marks):
                    continue
                default_subs = ['cache', 'temp', 'image', 'video', 'log']
                optin_subs = ['attachment', 'msg_attach', 'file']
                for sub in default_subs + (optin_subs if include_files else []):
                    p = os.path.join(base, sub)
                    if os.path.isdir(p):
                        s = get_size(p)
                        if s > 0:
                            clean_items.append((p, s))

        # ---------- AppData：登录态/配置，一律只提示 ----------
        for rel in (('Tencent', 'WeChat'),
                    ('Tencent', 'WeChatAppEx'),
                    ('Tencent', 'xwechat')):
            p = os.path.join(appdata, *rel)
            if os.path.isdir(p):
                s = get_size(p)
                if s > 0:
                    hint_items.append((p, s))

        if clean_items:
            total = sum(s for _, s in clean_items)
            paths = [p for p, _ in clean_items]
            self.results.append(ScanResult(
                category="微信专清",
                source=("微信缓存/图片/视频 + 已接收文件" if include_files
                        else "微信缓存/图片/视频（不含已接收文件）"),
                path=_display_paths(paths),
                paths=paths,
                size=total,
                social=True,
                description=("默认清理缓存与聊天图片/视频，不碰消息数据库。"
                             "已接收文件与附件需要勾选后才能清理。" if not include_files
                             else "已包含已接收文件与附件；消息数据库仍不会被删除。"),
            ))

        for p, s in hint_items:
            self.results.append(ScanResult(
                category="提示项",
                source="微信 AppData 配置目录（仅提示）",
                path=p,
                size=s,
                cleanable=False,
                description=("新版微信把登录态、配置与部分消息数据放在这里。"
                             "整体删除会影响登录甚至丢消息，本工具只提示，不会自动清理。"),
            ))

    # ==================== QQ专清 ====================

    def scan_qq(self):
        """扫描 QQ 缓存（版本感知：经典目录 + QQ NT）"""
        self._emit(62, "正在扫描QQ缓存...")
        user = os.environ.get('USERPROFILE', '')
        appdata = os.environ.get('APPDATA', '')
        include_files = _INCLUDE_SOCIAL_FILES
        clean_items = []
        hint_items = []

        legacy_root = os.path.join(user, 'Documents', 'Tencent Files')
        if os.path.isdir(legacy_root):
            for acc in os.listdir(legacy_root):
                base = os.path.join(legacy_root, acc)
                if not os.path.isdir(base):
                    continue
                nt_root = os.path.join(base, 'nt_qq')
                if os.path.isdir(nt_root):
                    # QQ NT：只碰明确的缓存/媒体目录，绝不碰 nt_db 消息库
                    scan_root = nt_root
                    default_subs = [
                        'nt_temp',
                        os.path.join('nt_data', 'Log'),
                        os.path.join('nt_data', 'Pic'),
                        os.path.join('nt_data', 'Video'),
                        os.path.join('nt_data', 'Avatar'),
                    ]
                    optin_subs = [
                        os.path.join('nt_data', 'File'),
                        os.path.join('nt_data', 'Emoji'),
                    ]
                else:
                    # 经典 QQ：默认图片/视频/照片，FileRecv 属于"已接收文件"
                    scan_root = base
                    default_subs = ['Image', 'Video', 'Photo']
                    optin_subs = ['FileRecv', 'Audio']
                for sub in default_subs + (optin_subs if include_files else []):
                    p = os.path.join(scan_root, sub)
                    if os.path.isdir(p):
                        s = get_size(p)
                        if s > 0:
                            clean_items.append((p, s))

        # ---------- AppData：配置/登录态，只提示 ----------
        for rel in (('Tencent', 'QQ'), ('Tencent', 'QQNT'), ('Tencent', 'QQProtect')):
            p = os.path.join(appdata, *rel)
            if os.path.isdir(p):
                s = get_size(p)
                if s > 0:
                    hint_items.append((p, s))

        if clean_items:
            total = sum(s for _, s in clean_items)
            paths = [p for p, _ in clean_items]
            self.results.append(ScanResult(
                category="QQ专清",
                source=("QQ缓存/图片/视频 + 已接收文件" if include_files
                        else "QQ缓存/图片/视频（不含已接收文件）"),
                path=_display_paths(paths),
                paths=paths,
                size=total,
                social=True,
                description=("默认只清图片/视频/缓存，QQ NT 的 nt_db 消息库不会被触碰。"
                             "FileRecv / nt_data\\File 等已接收文件需勾选后才能清理。"
                             if not include_files else
                             "已包含已接收文件；nt_db 消息库仍不会被删除。"),
            ))

        for p, s in hint_items:
            self.results.append(ScanResult(
                category="提示项",
                source="QQ AppData 配置目录（仅提示）",
                path=p,
                size=s,
                cleanable=False,
                description=("QQ NT 的登录态、配置与部分数据放在这里。"
                             "整体删除会影响登录，本工具只提示，不会自动清理。"),
            ))

    # ==================== 隐私清理 ====================

    def scan_privacy_traces(self):
        """扫描隐私痕迹：图标缓存精确到文件，避免误删 Explorer 目录其它内容"""
        self._emit(70, "正在扫描隐私痕迹...")
        total = 0
        items = []
        paths = []
        local_appdata = os.environ.get('LOCALAPPDATA', '')

        # 最近使用的文档
        recent = os.path.join(os.environ.get('APPDATA', ''), 'Microsoft', 'Windows', 'Recent')
        if os.path.isdir(recent):
            s = get_size(recent)
            if s > 0:
                total += s
                items.append(("最近文档记录", s))
                paths.append(recent)

        # 剪贴板历史
        clipboard = os.path.join(local_appdata, 'Microsoft', 'Windows', 'Clipboard')
        if os.path.isdir(clipboard):
            s = get_size(clipboard)
            if s > 0:
                total += s
                items.append(("剪贴板历史", s))
                paths.append(clipboard)

        # 图标缓存：只列 iconcache 文件本身
        event_cache = os.path.join(local_appdata, 'Microsoft', 'Windows', 'Explorer')
        icon_files = []
        icon_size = 0
        if os.path.isdir(event_cache):
            for f in os.listdir(event_cache):
                if 'iconcache' in f.lower():
                    fp = os.path.join(event_cache, f)
                    fs = get_size(fp)
                    if fs > 0:
                        icon_size += fs
                        icon_files.append(fp)
        if icon_size > 0:
            total += icon_size
            items.append(("图标缓存", icon_size))
            paths.extend(icon_files)

        if total > 0:
            self.results.append(ScanResult(
                category="隐私清理",
                source="最近文档/剪贴板/图标缓存",
                path=_display_paths(paths),
                paths=paths,
                size=total,
                description="; ".join(f"{n}:{format_size(s)}" for n, s in items) + "。清理后保护隐私，不影响系统运行。"
            ))

    # ==================== 深度扫描 ====================

    def scan_large_files(self, min_size_mb=100, scope="user"):
        """
        扫描大文件。

        scope="user"（默认）：只扫描用户目录（Downloads/Desktop/Documents/Videos 等），
                             速度快且这些才是适合搬家的用户数据。
        scope="all"         ：扫描整个 C 盘，耗时较长，供深度清理使用。
        """
        self._emit(78, "正在扫描大文件...")
        min_size = min_size_mb * 1024 * 1024
        large_files = []

        # 大文件搬家的目标是"用户数据"，系统目录（Windows/Program Files/ProgramData）
        # 里的文件不能随意搬动，否则会导致软件/系统失效。因此默认只扫描用户目录，
        # 这既更快，也更安全。scope="all" 时才扫描整个 C 盘（深度清理用）。
        skip_dirs = {'Windows', '$Recycle.Bin', 'System Volume Information', '$WinREAgent',
                     'Program Files', 'Program Files (x86)', 'ProgramData'}

        if scope == "user":
            # 只扫描用户主动存放文件的目录（下载/桌面/文档/视频/图片/音乐）。
            # 刻意不包含 AppData：它包含数十万个小文件，遍历慢，且其中数据
            # 属于各应用程序，不适合搬家。这样快速扫描能在几秒内完成。
            user_profile = os.environ.get('USERPROFILE', 'C:\\Users')
            roots = [os.path.join(user_profile, d) for d in
                     ('Downloads', 'Desktop', 'Documents', 'Videos', 'Pictures',
                      'Music')]
            roots = [r for r in roots if os.path.isdir(r)]
        else:
            roots = ['C:\\']

        file_count = 0
        for root in roots:
            # 用 scandir + DirEntry 缓存的 stat，而不是 os.walk + os.path.getsize，
            # 后者每个文件都单独发起一次系统调用，在大目录下慢约 100 倍。
            stack = [root]
            while stack:
                if self._stop:
                    break
                current = stack.pop()
                try:
                    with os.scandir(current) as it:
                        for entry in it:
                            if self._stop:
                                break
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    # 跳过系统关键目录
                                    if entry.name not in skip_dirs:
                                        stack.append(entry.path)
                                else:
                                    sz = entry.stat(follow_symlinks=False).st_size
                                    file_count += 1
                                    # 每检查一定数量的文件就回报一次进度，避免用户以为卡死
                                    if file_count % 5000 == 0:
                                        self._emit(78, f"正在扫描大文件...已检查 {file_count} 个文件")
                                    if sz >= min_size:
                                        large_files.append(ScanResult(
                                            category="系统大文件",
                                            source=f"大文件({format_size(sz)})",
                                            path=entry.path,
                                            size=sz,
                                            description="C盘大容量文件，建议确认无用后搬家或删除以释放空间。"
                                        ))
                            except (OSError, PermissionError):
                                continue
                except (OSError, PermissionError):
                    continue
            if self._stop:
                break

        large_files.sort(key=lambda x: x.size, reverse=True)
        # 只保留前50个
        self.results.extend(large_files[:50])

    def scan_hibernation(self):
        """扫描休眠文件"""
        self._emit(90, "正在扫描休眠文件...")
        hiberfil = os.path.join('C:\\', 'hiberfil.sys')
        if os.path.exists(hiberfil):
            try:
                size = os.path.getsize(hiberfil)
                if size > 0:
                    self.results.append(ScanResult(
                        category="深度清理",
                        source="系统休眠文件(hiberfil.sys)",
                        path=hiberfil,
                        size=size,
                        description="休眠功能占用的磁盘空间(通常等于内存大小)。关闭休眠可释放此空间。"
                    ))
            except (OSError, PermissionError):
                pass

    def scan_pagefile(self):
        """扫描虚拟内存文件"""
        self._emit(95, "正在扫描虚拟内存文件...")
        pagefile = os.path.join('C:\\', 'pagefile.sys')
        if os.path.exists(pagefile):
            try:
                size = os.path.getsize(pagefile)
                if size > 0:
                    self.results.append(ScanResult(
                        category="深度清理",
                        source="虚拟内存页面文件(pagefile.sys)",
                        path=pagefile,
                        size=size,
                        description="C盘虚拟内存文件。可将虚拟内存转移到其他盘以释放C盘空间。"
                    ))
            except (OSError, PermissionError):
                pass

    # ==================== 一键扫描 ====================

    def scan_all(self):
        """一键扫描全部垃圾"""
        self.reset()
        self.scan_system_temp()
        if self._stop: return
        self.scan_user_temp()
        if self._stop: return
        self.scan_recycle_bin()
        if self._stop: return
        self.scan_windows_update_cache()
        if self._stop: return
        self.scan_prefetch()
        if self._stop: return
        self.scan_thumbnail_cache()
        if self._stop: return
        self.scan_log_files()
        if self._stop: return
        self.scan_memory_dumps()
        if self._stop: return
        self.scan_browser_cache()
        if self._stop: return
        self.scan_wechat()
        if self._stop: return
        self.scan_qq()
        if self._stop: return
        self.scan_privacy_traces()
        if self._stop: return
        self.scan_hibernation()
        if self._stop: return
        self.scan_pagefile()
        self._emit(100, "扫描完成！")
        return self.results

    def scan_quick(self):
        """快速扫描（系统垃圾+回收站+缓存）"""
        self.reset()
        self.scan_system_temp()
        if self._stop: return
        self.scan_user_temp()
        if self._stop: return
        self.scan_recycle_bin()
        if self._stop: return
        self.scan_windows_update_cache()
        if self._stop: return
        self.scan_prefetch()
        if self._stop: return
        self.scan_thumbnail_cache()
        if self._stop: return
        self.scan_browser_cache()
        self._emit(100, "快速扫描完成！")
        return self.results

    def scan_deep(self):
        """深度扫描（包含全盘大文件识别，耗时较长）"""
        self.reset()
        self.scan_all()
        if self._stop: return
        self.scan_large_files(min_size_mb=100, scope="all")
        self._emit(100, "深度扫描完成！")
        return self.results

    def get_summary(self):
        """按分类汇总扫描结果"""
        summary = defaultdict(lambda: {"count": 0, "size": 0, "items": []})
        for r in self.results:
            summary[r.category]["count"] += 1
            summary[r.category]["size"] += r.size
            summary[r.category]["items"].append(r)
        return dict(summary)
