# -*- coding: utf-8 -*-
"""
垃圾清理引擎
负责执行实际的清理、搬家、压缩、转移等操作。
"""

import os
import stat
import time
import ctypes
import shutil
import subprocess
import tempfile
from ctypes import wintypes

from scanner import format_size


class _SHQUERYRBINFO(ctypes.Structure):
    """SHQueryRecycleBinW 的返回结构：当前用户回收站的总大小与文件数"""
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_longlong),
        ("i64NumItems", ctypes.c_longlong),
    ]


_shell32 = ctypes.windll.shell32
# 必须声明类型，否则 64 位下指针参数会被默认按 int 截断
_shell32.SHQueryRecycleBinW.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(_SHQUERYRBINFO)]
_shell32.SHQueryRecycleBinW.restype = ctypes.c_long
_shell32.SHEmptyRecycleBinW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.DWORD]
_shell32.SHEmptyRecycleBinW.restype = ctypes.c_long


class CleanResult:
    """清理结果"""

    def __init__(self, success, message, freed_bytes=0):
        self.success = success
        self.message = message
        self.freed_bytes = freed_bytes


def is_admin():
    """检查是否以管理员权限运行"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False


class CleanEngine:
    """垃圾清理引擎"""

    def __init__(self, progress_callback=None, guard=None, quarantine=None):
        self.progress_callback = progress_callback
        # P2：通用清理也可接入护栏；不传时至少用 hs_pathguard.critical_guard
        self.guard = guard
        # A4：隔离区默认由 HESHU_QUARANTINE=1 打开；显式参数优先
        if quarantine is None:
            quarantine = os.environ.get("HESHU_QUARANTINE", "0") == "1"
        self.quarantine = bool(quarantine)
        self.manifest = None
        self._quarantine = None
        self.quarantined_bytes = 0
        # 最近一次清理中被占用 / 无权限的文件，供界面提示
        self.last_skipped = []

    def _emit(self, percent, message):
        if self.progress_callback:
            self.progress_callback(percent, message)

    def _skip(self, path, reason):
        self.last_skipped.append((path, reason))

    # ==================== 通用清理 ====================

    def _guard_ok(self, path):
        """P2：通用清理统一过护栏；显式 guard 优先，否则用最低护栏。"""
        import hs_pathguard
        checks = [hs_pathguard.critical_guard]
        if self.guard is not None:
            checks.append(self.guard)
        for fn in checks:
            try:
                ok, why = fn(path)
            except Exception as e:
                ok, why = False, str(e)
            if not ok:
                self._skip(path, "安全护栏拦截：" + str(why))
                return False
        return True

    def _remove_one(self, path, quarantine=False):
        """删除或隔离单个文件，返回字节数。"""
        st = os.stat(path, follow_symlinks=False)
        sz = st.st_size
        q = None
        if quarantine:
            if self._quarantine is None:
                from hs_safety import Quarantine
                self._quarantine = Quarantine()
            q = self._quarantine
        if q is not None:
            dest = q.move(path)
            if self.manifest is not None:
                self.manifest.add_deleted(path, sz, dest)
        else:
            try:
                os.remove(path)
            except PermissionError:
                os.chmod(path, stat.S_IWRITE)
                os.remove(path)
        return sz

    def clean_directory_contents(self, path, min_age_days=0, quarantine=False):
        """
        清空目录内容（保留目录本身），返回**真正删除成功**的字节数。

        不再"先算大小再 rmtree(ignore_errors=True)"——被浏览器/微信占用的文件
        删不掉却仍计入释放量，会让用户误以为释放了很多空间。
        A1/P2：topdown 遍历并剪掉 junction 子目录，目标先过护栏。
        """
        freed = 0
        if not os.path.isdir(path) or not self._guard_ok(path):
            return 0
        import hs_pathguard
        if hs_pathguard.is_junction(path):
            self._skip(path, "安全护栏拦截：拒绝 junction 作为清理目标")
            return 0
        quarantine = self.quarantine if quarantine is None else quarantine
        cutoff = time.time() - min_age_days * 86400 if min_age_days > 0 else 0

        walked = []
        for root, dirs, files in os.walk(path, topdown=True,
                                         onerror=lambda e: None):
            dirs[:] = [d for d in dirs
                       if not hs_pathguard.is_junction(os.path.join(root, d))]
            walked.append((root, list(dirs), files))
        for root, dirs, files in reversed(walked):
            for name in files:
                full = os.path.join(root, name)
                try:
                    st = os.stat(full, follow_symlinks=False)
                    if cutoff and st.st_mtime > cutoff:
                        continue          # 太新的文件保留（自动清理的年龄阈值）
                    sz = self._remove_one(full, quarantine)
                    if quarantine:
                        self.quarantined_bytes += sz
                    else:
                        freed += sz
                except (OSError, PermissionError) as e:
                    try:
                        import hs_cleancore
                        cat, why = hs_cleancore.classify_error(e)
                        self._skip(full, "%s：%s" % (
                            hs_cleancore.CATEGORY_LABEL.get(cat, cat), why))
                    except Exception:
                        self._skip(full, "被占用或无权限")
            for name in dirs:
                try:
                    os.rmdir(os.path.join(root, name))
                except OSError:
                    pass
        return freed

    def clean_file(self, path, min_age_days=0, quarantine=False):
        """删除单个文件，返回真正释放的字节数"""
        if not self._guard_ok(path):
            return 0
        quarantine = self.quarantine if quarantine is None else quarantine
        try:
            st = os.stat(path, follow_symlinks=False)
            if min_age_days > 0 and st.st_mtime > time.time() - min_age_days * 86400:
                return 0
            sz = self._remove_one(path, quarantine)
            if quarantine:
                self.quarantined_bytes += sz
                return 0
            return sz
        except (OSError, PermissionError) as e:
            try:
                import hs_cleancore
                cat, why = hs_cleancore.classify_error(e)
                self._skip(path, "%s：%s" % (
                    hs_cleancore.CATEGORY_LABEL.get(cat, cat), why))
            except Exception:
                self._skip(path, "被占用或无权限")
            return 0

    def clean_results(self, scan_results, social_min_age_days=0,
                      quarantine=None, guard=None):
        """
        根据扫描结果列表执行清理，返回实际释放总字节。

        social_min_age_days > 0 时，社交软件缓存只删除早于该天数的文件，
        用于计划任务里"只清 30 天前的聊天缓存"。
        A4：quarantine=True 时普通文件清理走隔离区（默认取 self.quarantine）。
        A3：回收站只由显式 empty_recycle_bin* API 处理，不再在这里清空。
        """
        self.last_skipped = []
        self._quarantine = None
        self.quarantined_bytes = 0
        if quarantine is not None:
            self.quarantine = bool(quarantine)
        if guard is not None:
            self.guard = guard
        total_freed = 0
        total = len(scan_results)
        for i, r in enumerate(scan_results):
            if not getattr(r, "cleanable", True):
                self._skip(getattr(r, "path", ""), "提示项，未执行删除")
                continue

            paths = list(getattr(r, "paths", None) or [])
            if not paths:
                paths = [p.strip() for p in (getattr(r, "path", "") or "").split("; ")
                         if p.strip()]
            age = social_min_age_days if getattr(r, "social", False) else 0

            if r.path == "回收站(所有盘符)" and r.source == "回收站":
                # A3：回收站不再随普通清理一起清空；必须显式调用专用 API
                self._skip(r.path, "回收站需显式调用 empty_recycle_bin 系列 API")
                continue
            elif r.category == "系统大文件":
                # 大文件不自动删除，跳过
                continue
            elif r.category == "深度清理":
                # 休眠/虚拟内存特殊处理
                if "休眠文件" in r.source:
                    freed = self.disable_hibernation()
                else:
                    freed = 0
            else:
                # 通用：按 paths 列表逐个清理（不再依赖分号字符串）
                freed = 0
                for p in paths:
                    if not self._guard_ok(p):
                        continue
                    if os.path.isdir(p):
                        freed += self.clean_directory_contents(
                            p, min_age_days=age, quarantine=self.quarantine)
                    elif os.path.isfile(p):
                        freed += self.clean_file(
                            p, min_age_days=age, quarantine=self.quarantine)

            total_freed += freed
            percent = int((i + 1) / total * 100) if total > 0 else 100
            self._emit(percent, f"已清理: {r.source} (实际释放 {format_size(freed)})")

        return total_freed

    # ==================== 特殊清理 ====================

    @staticmethod
    def _recycle_bin_size():
        """当前用户所有盘符回收站的精确大小（不包含其它用户）"""
        try:
            info = _SHQUERYRBINFO()
            info.cbSize = ctypes.sizeof(info)
            res = _shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
            if res == 0:
                return max(0, int(info.i64Size))
        except Exception:
            pass
        return 0

    def empty_recycle_bin(self):
        """
        清空回收站，返回**实际**释放的字节数。

        旧写法用 $Recycle.Bin 目录体积当大小，且在 SHEmptyRecycleBinW
        返回 0x80004005（回收站本来为空）时仍然上报全量。这里改为
        SHQueryRecycleBinW 取当前用户的精确值，清理后再取一次做差值。
        """
        before = self._recycle_bin_size()
        try:
            # SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
            _shell32.SHEmptyRecycleBinW(None, None, 0x0007)
        except Exception:
            pass
        after = self._recycle_bin_size()
        return max(0, before - after)

    @staticmethod
    def recycle_bin_items():
        """列出当前可访问回收站中 $I 元数据文件（mtime 即删除时间）。"""
        items = []
        for drive in ("C:", "D:", "E:", "F:"):
            root = os.path.join(drive + os.sep, "$Recycle.Bin")
            if not os.path.isdir(root):
                continue
            try:
                for sid in os.listdir(root):
                    d = os.path.join(root, sid)
                    if not os.path.isdir(d):
                        continue
                    for n in os.listdir(d):
                        if n.startswith("$I"):
                            p = os.path.join(d, n)
                            try:
                                items.append((p, os.path.getmtime(p)))
                            except OSError:
                                pass
            except OSError:
                continue
        return items

    def recycle_bin_min_age_days(self):
        """回收站中最"年轻"条目的天数；空站返回 None。"""
        items = self.recycle_bin_items()
        if not items:
            return None
        return max(0.0, (time.time() - max(t for _, t in items)) / 86400.0)

    def empty_recycle_bin_if_older_than(self, days, dry_run=False):
        """A3：显式 opt-in + N 天阈值；任一条目不够旧则整站跳过。

        返回 (是否执行/可执行, 说明, 条目数)。
        """
        days = max(0, int(days))
        items = self.recycle_bin_items()
        if not items:
            return True, "回收站为空，无需清空", 0
        age = self.recycle_bin_min_age_days()
        if age is None or age < days:
            return False, ("回收站含 %d 天内的条目（最年轻 %.1f 天），已跳过清空"
                           % (days, age or 0)), len(items)
        if dry_run:
            return True, ("预览：将清空 %d 个条目（最年轻 %.1f 天）" % (len(items), age)), len(items)
        freed = self.empty_recycle_bin()
        return True, "已清空回收站 %d 个条目，释放 %d B" % (len(items), freed), len(items)

    def disable_hibernation(self):
        """关闭休眠（释放 hiberfil.sys），校验 powercfg 返回码与文件实际消失"""
        hiber = os.path.join(os.environ.get('SystemDrive', 'C:') + os.sep,
                             'hiberfil.sys')
        size = 0
        try:
            size = os.path.getsize(hiber)
        except (OSError, PermissionError):
            pass
        try:
            proc = subprocess.run(['powercfg', '/h', 'off'],
                                  capture_output=True, timeout=30)
            if proc.returncode != 0:
                self._emit(50, "关闭休眠失败（powercfg 返回非零），未释放空间")
                return 0
            self._emit(50, "已关闭休眠功能，hiberfil.sys 将被删除")
            return size if not os.path.exists(hiber) else 0
        except Exception as e:
            self._emit(50, f"关闭休眠失败: {e}")
            return 0

    def enable_hibernation(self):
        """开启休眠"""
        try:
            subprocess.run(['powercfg', '/h', 'on'], capture_output=True, timeout=30)
            return True
        except Exception:
            return False

    def _available_physical_memory(self):
        """读取当前可用物理内存（字节）"""
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        return stat.ullAvailPhys

    def clean_memory(self):
        """
        内存清理：对所有可访问的进程调用 EmptyWorkingSet，把各进程占用但闲置的
        物理内存（工作集）还给系统，从而增加可用物理内存。

        这是内存清理工具的标准做法（与 CCleaner/ Wise 等同原理），而不是
        "把 MinWorkingSet 设为 1" 这种并不真正释放内存的无效写法。

        返回 {"success": bool, "freed_bytes": int, "processes": int, "message": str}
        """
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi

        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_SET_QUOTA = 0x0100

        before = self._available_physical_memory()

        # 枚举所有进程
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        pids = (wintypes.DWORD * 4096)()
        needed = wintypes.DWORD()
        processed = 0
        ok = False

        try:
            if psapi.EnumProcesses(ctypes.byref(pids), ctypes.sizeof(pids), ctypes.byref(needed)):
                count = needed.value // ctypes.sizeof(wintypes.DWORD)
                self._emit(20, f"共枚举到 {count} 个进程，正在逐个回收工作集...")
                for i in range(count):
                    pid = pids[i]
                    if pid in (0, 4):  # System Idle Process / System
                        continue
                    # 优先用最低权限打开；失败再用更高权限
                    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA, False, pid)
                    if not handle:
                        handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, pid)
                    if not handle:
                        continue
                    try:
                        psapi.EmptyWorkingSet(handle)
                        processed += 1
                    except Exception:
                        pass
                    finally:
                        kernel32.CloseHandle(handle)
                ok = True
        except Exception as e:
            self._emit(50, f"枚举进程失败: {e}")

        after = self._available_physical_memory()
        freed_bytes = after - before if after > before else 0
        self._emit(90, f"已对 {processed} 个进程回收工作集")

        return {
            "success": ok,
            "freed_bytes": int(freed_bytes),
            "processes": processed,
            "message": (f"已对 {processed} 个进程回收工作集，"
                        f"可用物理内存增加约 {format_size(freed_bytes)}"
                        if ok else "内存清理未完成，可能是权限不足"),
        }

    # ==================== 虚拟内存转移 ====================

    def move_pagefile(self, target_drive='D'):
        """
        将虚拟内存从 C 盘转移到目标盘。
        目标盘必须是固定磁盘且 NTFS；U 盘/移动硬盘/网络盘一律拒绝。
        完全移除系统盘页文件后，蓝屏将无法生成内核转储。
        """
        try:
            drive = str(target_drive).rstrip(':\\').upper()
            if not drive:
                return False
            root = drive + ':\\'
            if os.name == 'nt':
                k32 = ctypes.windll.kernel32
                k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
                k32.GetDriveTypeW.restype = ctypes.c_uint
                if k32.GetDriveTypeW(root) != 3:      # DRIVE_FIXED
                    self._emit(90, f"{drive}: 不是固定磁盘，已取消")
                    return False
                fs = ctypes.create_unicode_buffer(64)
                k32.GetVolumeInformationW.argtypes = [
                    ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong,
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_wchar_p, ctypes.c_ulong]
                k32.GetVolumeInformationW.restype = ctypes.c_int
                ok = k32.GetVolumeInformationW(root, None, 0, None, None,
                                               None, fs, 64)
                if ok and fs.value and fs.value.upper() != 'NTFS':
                    self._emit(90, f"{drive}: 文件系统为 {fs.value}（需要 NTFS），已取消")
                    return False
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r'SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management',
                0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY
            )
            winreg.SetValueEx(key, "PagingFiles", 0, winreg.REG_MULTI_SZ,
                              [f"{drive}:\\pagefile.sys 0 0"])
            winreg.CloseKey(key)
            self._emit(90, f"虚拟内存已设置转移到 {drive}: 盘，重启后生效。"
                           "注意：完全移除系统盘页文件后，蓝屏将无法生成内核转储；"
                           "如需排障能力，请保留系统盘一个小页文件。")
            return True
        except Exception as e:
            self._emit(90, f"虚拟内存转移失败: {e}")
            return False

    # ==================== 磁盘碎片整理 ====================

    def defragment(self, drive='C'):
        """
        磁盘碎片整理。
        用 subprocess.run 而非 Popen(PIPE)+wait：避免输出塞满管道导致死锁，
        超时由 run 自动终止子进程，不留孤儿。
        """
        try:
            self._emit(10, f"开始整理 {drive}: 盘碎片...")
            proc = subprocess.run(
                ['defrag', f'{drive}:', '/O', '/U', '/V'],
                capture_output=True, text=True, timeout=1800
            )
            if proc.returncode == 0:
                self._emit(100, f"{drive}: 盘碎片整理完成")
                return True
            self._emit(100, f"碎片整理未成功（defrag 返回码 {proc.returncode}）")
            return False
        except subprocess.TimeoutExpired:
            self._emit(100, "碎片整理超时，已终止后台 defrag 进程")
            return False
        except Exception as e:
            self._emit(100, f"碎片整理失败: {e}")
            return False

    # ==================== 大文件搬家 ====================

    def move_large_file(self, src_path, dest_dir):
        """将大文件搬家到目标目录"""
        try:
            if not os.path.exists(dest_dir):
                os.makedirs(dest_dir)
            filename = os.path.basename(src_path)
            dest_path = os.path.join(dest_dir, filename)
            sz = os.path.getsize(src_path)
            shutil.move(src_path, dest_path)
            return True, sz
        except Exception as e:
            return False, str(e)

    # ==================== 软件压缩 ====================

    def compress_software(self, software_dir):
        """
        使用Windows NTFS压缩功能压缩软件目录。
        """
        try:
            self._emit(10, f"正在压缩 {software_dir} ...")
            # compact /c /s:directory
            proc = subprocess.run(
                ['compact', '/c', '/s:' + software_dir],
                capture_output=True, text=True, timeout=300
            )
            self._emit(100, f"压缩完成: {software_dir}")
            return True
        except Exception as e:
            self._emit(100, f"压缩失败: {e}")
            return False

    # ==================== 隐私深度清理 ====================

    def clean_dns_cache(self):
        """清理DNS缓存"""
        try:
            subprocess.run(['ipconfig', '/flushdns'], capture_output=True, timeout=15)
            return True
        except Exception:
            return False

    def clean_recent_documents(self):
        """清理最近文档记录"""
        recent = os.path.join(os.environ.get('APPDATA', ''), 'Microsoft', 'Windows', 'Recent')
        return self.clean_directory_contents(recent)

    def clean_temp_all(self):
        """清理所有临时文件"""
        total = 0
        # 系统Temp
        sys_temp = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'Temp')
        total += self.clean_directory_contents(sys_temp)
        # 用户Temp
        total += self.clean_directory_contents(tempfile.gettempdir())
        return total
