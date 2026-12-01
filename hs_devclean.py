# -*- coding: utf-8 -*-
"""开发者垃圾扫描（只扫描、只报告，绝不自己删文件）。

覆盖目标：
  * 依赖目录：node_modules、.venv / venv（需 pyvenv.cfg）
  * 构建产物：dist / build / target / out（需同目录有工程标记文件）
  * Python 缓存：__pycache__、.pytest_cache、.mypy_cache、.ruff_cache、.tox
  * 包管理器缓存：npm / pip / NuGet / Yarn / pnpm
  * 虚拟机磁盘：Docker Desktop ext4.vhdx、WSL ext4.vhdx（**只提示**，cleanable=False）
  * IDE 索引：JetBrains caches / index、VS Code 缓存、.vs

所有结果 ``category="开发者清理"``，``risk`` 取 medium/high，默认不勾选；
删除一律交给 ``cleaner.CleanEngine`` / ``hs_rules`` 等既有引擎，本模块不调用
任何删除 API。

扫描有硬边界（深度/目录数/时间/条数），支持取消：
``scanner.stop()`` 或传入 ``stop_flag``（threading.Event 或返回 bool 的可调用对象）。
"""

import os
import time

from scanner import ScanResult, get_size

DEV_CATEGORY = "开发者清理"

# kind -> (展示名, risk, cleanable, 说明)
_KINDS = {
    "node_modules": ("node_modules 依赖目录", "medium", True,
                     "可通过 npm/yarn/pnpm install 重新生成；删除后需重新安装依赖。"),
    "venv": ("Python 虚拟环境", "high", True,
             "由 venv 创建，可用 requirements 重建；删除后需重新创建环境。"),
    "pycache": ("Python 字节码缓存", "medium", True,
                "解释器会自动重建，删除无副作用。"),
    "pytest_cache": ("pytest 缓存", "medium", True,
                     "测试运行缓存（lastfailed/nodeids），删除只会让下次统计重建。"),
    "mypy_cache": ("mypy 缓存", "medium", True, "类型检查缓存，可重建。"),
    "ruff_cache": ("ruff 缓存", "medium", True, "静态检查缓存，可重建。"),
    "tox": ("tox 环境", "medium", True, "tox 创建的隔离环境，可重建。"),
    "build": ("构建产物目录", "medium", True,
              "dist/build/target/out 等编译输出，可由构建命令重新生成。"),
    "npm_cache": ("npm 缓存", "medium", True, "npm 包缓存，下次安装会重新下载。"),
    "pip_cache": ("pip 缓存", "medium", True, "pip wheel 缓存，可重新下载。"),
    "nuget_cache": ("NuGet 缓存", "medium", True, "NuGet 包缓存，可重新下载。"),
    "yarn_cache": ("Yarn 缓存", "medium", True, "Yarn 包缓存，可重新下载。"),
    "pnpm_cache": ("pnpm 存储", "medium", True, "pnpm 内容寻址存储，可重新下载。"),
    "ide": ("IDE 索引/缓存", "medium", True,
            "IDE 会重建索引；首次打开工程可能变慢。"),
    "docker": ("Docker Desktop 虚拟磁盘", "high", False,
               "ext4.vhdx 内含全部镜像与容器数据，删除等于重置 Docker；"
               "请用 Docker Desktop 的清理功能，本工具只提示。"),
    "wsl": ("WSL 发行版虚拟磁盘", "high", False,
            "ext4.vhdx 就是整个 Linux 发行版的文件系统，删除会丢失数据；"
            "请用 wsl --manage <distro> --set-sparse 或导出后重建，本工具只提示。"),
}

_BUILD_NAMES = {"dist", "build", "target", "out", "debug", "release"}
_BUILD_LOWER = {name.lower() for name in _BUILD_NAMES}
_BUILD_MARKERS = ("package.json", "pyproject.toml", "setup.py", "Cargo.toml",
                  "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
                  "go.mod", "CMakeLists.txt", "tsconfig.json", "Makefile")

_SKIP_DIRS = {"windows", "$recycle.bin", "system volume information",
              "program files", "program files (x86)", "programdata",
              "appdata", "windows.old", "$winreagent", "recovery",
              "system32", "syswow64", "winsxs", ".git", ".hg", ".svn",
              ".gradle", ".nuget", ".cache", "venv", ".venv"}

_SIMPLE_NAMES = {
    "node_modules": "node_modules",
    "__pycache__": "pycache",
    ".pytest_cache": "pytest_cache",
    ".mypy_cache": "mypy_cache",
    ".ruff_cache": "ruff_cache",
    ".tox": "tox",
    ".venv": "venv",
    "venv": "venv",
    ".vs": "ide",
}


def _env(name, default=""):
    return os.environ.get(name) or default


def _user_home():
    return _env("USERPROFILE") or os.path.expanduser("~")


def _default_roots():
    """用户目录 + 常见开发目录；不做全盘遍历，避免卡死。"""
    home = _user_home()
    roots = [home]
    for drive in "CDEFG":
        base = drive + ":\\"
        if not os.path.isdir(base):
            continue
        for name in ("dev", "projects", "code", "workspace", "src", "git",
                     "repos", "work"):
            path = os.path.join(base, name)
            if os.path.isdir(path):
                roots.append(path)
        # 非系统盘整盘扫描（深度/目录数/时间都有硬上限），系统盘只扫用户目录
        if drive != "C":
            roots.append(base)
    seen, out = set(), []
    for path in roots:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and os.path.isdir(path):
            seen.add(key)
            out.append(path)
    return out


def _glob_dirs(base, pattern):
    """base 下匹配一层通配的目录列表（不用 glob 以免递归）。"""
    try:
        import fnmatch
        return [os.path.join(base, name) for name in os.listdir(base)
                if fnmatch.fnmatch(name.lower(), pattern.lower())
                and os.path.isdir(os.path.join(base, name))]
    except OSError:
        return []


class DevCleanScanner(object):
    """开发者垃圾扫描器；可复用、可取消。"""

    def __init__(self, roots=None, max_depth=5, max_dirs=12000,
                 max_seconds=15.0, max_items=200):
        self.roots = list(roots) if roots else None
        self.max_depth = max(1, int(max_depth))
        self.max_dirs = max(50, int(max_dirs))
        self.max_seconds = max(0.5, float(max_seconds))
        self.max_items = max(1, int(max_items))
        self._stopped = False
        self._found = {}
        self._visited = 0
        self._deadline = 0.0
        self._stop_flag = None
        self.truncated = False

    # ------------------------------------------------------------------

    def stop(self):
        self._stopped = True

    def _should_stop(self):
        if self._stopped:
            return True
        if time.time() > self._deadline:
            self.truncated = True
            return True
        if self._visited > self.max_dirs:
            self.truncated = True
            return True
        flag = self._stop_flag
        if flag is not None:
            try:
                if callable(flag):
                    if flag():
                        return True
                elif hasattr(flag, "is_set") and flag.is_set():
                    return True
            except Exception:
                return True
        return False

    def _record(self, kind, path):
        bucket = self._found.setdefault(kind, [])
        if len(bucket) >= self.max_items:
            self.truncated = True
            return
        norm = os.path.normcase(os.path.abspath(path))
        for existing in bucket:
            if norm == existing:
                return
        bucket.append(norm)

    # ------------------------------------------------------------------

    def scan(self, progress_cb=None, stop_flag=None):
        self._stopped = False
        self._found = {}
        self._visited = 0
        self.truncated = False
        self._stop_flag = stop_flag
        self._deadline = time.time() + self.max_seconds
        roots = self.roots or _default_roots()

        self._scan_explicit(progress_cb)          # 固定缓存/虚拟机路径
        if not self._should_stop():
            self._scan_roots(roots, progress_cb)
        return self._build_results()

    # ------------------------------------------------------------------

    def _scan_explicit(self, progress_cb):
        """固定路径：包管理器缓存、Docker/WSL 虚拟磁盘、IDE 索引。"""
        la = _env("LOCALAPPDATA") or os.path.join(_user_home(), "AppData", "Local")
        ra = _env("APPDATA") or os.path.join(_user_home(), "AppData", "Roaming")
        home = _user_home()

        fixed = [
            ("npm_cache", os.path.join(la, "npm-cache")),
            ("npm_cache", os.path.join(ra, "npm-cache")),
            ("pip_cache", os.path.join(la, "pip", "Cache")),
            ("pip_cache", os.path.join(home, ".cache", "pip")),
            ("nuget_cache", os.path.join(home, ".nuget", "packages")),
            ("nuget_cache", os.path.join(la, "NuGet", "Cache")),
            ("nuget_cache", os.path.join(la, "NuGet", "v3-cache")),
            ("yarn_cache", os.path.join(la, "Yarn", "Cache")),
            ("yarn_cache", os.path.join(la, "Yarn", "Berry", "cache")),
            ("pnpm_cache", os.path.join(la, "pnpm", "store")),
            ("pnpm_cache", os.path.join(la, "pnpm-cache")),
            ("docker", os.path.join(la, "Docker", "wsl", "data", "ext4.vhdx")),
            ("docker", os.path.join(la, "Docker", "wsl", "distro", "ext4.vhdx")),
            ("docker", os.path.join(la, "Docker", "wsl",
                                    "docker-desktop-data", "ext4.vhdx")),
            ("ide", os.path.join(ra, "Code", "Cache")),
            ("ide", os.path.join(ra, "Code", "CachedData")),
            ("ide", os.path.join(ra, "Code", "CachedExtensionVSIXs")),
            ("ide", os.path.join(la, "Microsoft", "VisualStudio")),
        ]
        for kind, path in fixed:
            if self._should_stop():
                return
            if os.path.exists(path):
                if kind == "ide" and os.path.isdir(path):
                    for sub in _glob_dirs(path, "*"):
                        cache = os.path.join(sub, "ComponentModelCache")
                        if os.path.isdir(cache):
                            self._record("ide", cache)
                    continue
                self._record(kind, path)

        # WSL 发行版：%LOCALAPPDATA%\Packages\*\LocalState\ext4.vhdx 与 wsl\*\ext4.vhdx
        for base, pattern in ((os.path.join(la, "Packages"), "*"),
                              (os.path.join(la, "wsl"), "*")):
            for sub in _glob_dirs(base, pattern):
                disk = os.path.join(sub, "LocalState", "ext4.vhdx")
                if os.path.isfile(disk):
                    self._record("wsl", disk)
                disk = os.path.join(sub, "ext4.vhdx")
                if os.path.isfile(disk):
                    self._record("wsl", disk)

        # JetBrains 索引
        for base in (os.path.join(la, "JetBrains"), os.path.join(ra, "JetBrains")):
            for sub in _glob_dirs(base, "*"):
                for name in ("caches", "index", "log"):
                    target = os.path.join(sub, name)
                    if os.path.isdir(target) and name != "log":
                        self._record("ide", target)
        if progress_cb:
            _emit(progress_cb, 8, "已检查包管理器与虚拟机缓存")

    # ------------------------------------------------------------------

    def _scan_roots(self, roots, progress_cb):
        total = max(1, len(roots))
        for index, root in enumerate(roots):
            if self._should_stop():
                break
            root = os.path.abspath(root)
            if not os.path.isdir(root):
                continue
            _emit(progress_cb, 8 + int(88 * index / total),
                  "正在扫描 " + root)
            self._walk(root)
        _emit(progress_cb, 100, "开发者垃圾扫描完成")

    def _walk(self, root):
        base_depth = root.rstrip("\\/").count(os.sep)
        stack = [(root, 0)]
        while stack:
            if self._should_stop():
                return
            current, depth = stack.pop()
            self._visited += 1
            try:
                entries = list(os.scandir(current))
            except (OSError, PermissionError):
                continue
            names = {e.name.lower() for e in entries}
            for entry in entries:
                if self._should_stop():
                    return
                try:
                    if entry.is_symlink():
                        continue
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                name = entry.name
                low = name.lower()
                kind = _SIMPLE_NAMES.get(low)
                if kind is None and low in _BUILD_LOWER:
                    if self._is_build_dir(entry.path, names):
                        kind = "build"
                if kind == "venv" and not os.path.isfile(
                        os.path.join(entry.path, "pyvenv.cfg")):
                    kind = None
                if kind:
                    self._record(kind, entry.path)
                    continue          # 命中即剪枝，不进入内部
                if low in _SKIP_DIRS:
                    continue
                if depth + 1 > self.max_depth:
                    continue
                if entry.path.rstrip("\\/").count(os.sep) - base_depth > self.max_depth:
                    continue
                stack.append((entry.path, depth + 1))

    @staticmethod
    def _is_build_dir(path, sibling_names):
        lowered = {n.lower() for n in sibling_names}
        return any(marker.lower() in lowered for marker in _BUILD_MARKERS)

    # ------------------------------------------------------------------

    def _build_results(self):
        pruned = _prune_nested(self._found)
        results = []
        for kind in sorted(pruned, key=lambda k: -_kind_rank(k)):
            paths = pruned[kind]
            if not paths:
                continue
            title, risk, cleanable, note = _KINDS[kind]
            size = 0
            for path in paths:
                size += get_size(path)
            if size <= 0 and kind not in ("docker", "wsl"):
                continue
            preview = "；".join(paths[:3])
            if len(paths) > 3:
                preview += " 等 %d 处" % len(paths)
            desc = note
            if not cleanable:
                desc += " 【仅提示，不提供一键删除】"
            if self.truncated:
                desc += " （扫描达到上限，结果可能不完整）"
            res = ScanResult(category=DEV_CATEGORY, source=title, path=preview,
                             size=size, description=desc, paths=paths,
                             cleanable=cleanable, social=False)
            res.risk = risk
            res.requires_confirm = bool(risk == "high" or not cleanable)
            res.kind = kind
            res.devclean = True
            results.append(res)
        results.sort(key=lambda r: r.size, reverse=True)
        return results


def _kind_rank(kind):
    return 1 if _KINDS.get(kind, ("", "", True, ""))[2] else 0


def _prune_nested(found):
    """去掉被同批其它命中目录包含的路径，避免重复统计。"""
    flat = []
    for kind, paths in found.items():
        for path in paths:
            flat.append((kind, os.path.normcase(os.path.abspath(path))))
    flat.sort(key=lambda item: len(item[1]))
    kept_paths, out = [], {}
    for kind, path in flat:
        if any(path == root or path.startswith(root + os.sep) for root in kept_paths):
            continue
        kept_paths.append(path)
        out.setdefault(kind, []).append(path)
    return out


def _emit(progress_cb, percent, message):
    if not progress_cb:
        return
    try:
        progress_cb(int(percent), message)
    except Exception:
        pass


def scan(progress_cb=None, roots=None, stop_flag=None):
    """模块级入口；每次调用新建扫描器，互不影响。"""
    return DevCleanScanner(roots=roots).scan(progress_cb=progress_cb,
                                             stop_flag=stop_flag)


__all__ = ["scan", "DevCleanScanner", "DEV_CATEGORY"]
