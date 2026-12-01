# -*- coding: utf-8 -*-
"""P2：cleanmgr /sageset:64 + 白名单 VolumeCaches + /sagerun:64。
不可逆项（旧安装/更新清理/回收站）必须显式二次确认。
白名单外处理器只把 StateFlags0064 清零，绝不代为勾选。"""
import os
import subprocess
import hs_cleancore

# 白名单：注册表子键名 -> (中文名, 说明, 是否不可逆)
HANDLERS = {
    "Delivery Optimization Files": ("传递优化文件", "更新分发缓存", False),
    "Downloaded Program Files": ("已下载的程序文件", "ActiveX/Java 缓存", False),
    "Temporary Files": ("临时文件", "系统临时目录", False),
    "Thumbnail Cache": ("缩略图缓存", "资源管理器缩略图", False),
    "Windows Error Reporting Files": ("错误报告文件", "WER 报告", False),
    "System error memory dump files": ("系统内存转储", "蓝屏转储", False),
    "System error minidump files": ("系统小转储", "蓝屏小转储", False),
    "Windows Upgrade Log Files": ("升级日志", "安装/升级日志", False),
    "Temporary Setup Files": ("临时安装文件", "安装残留", False),
    "Update Cleanup": ("更新清理", "删除被取代的更新组件，之后无法卸载这些更新", True),
    "Previous Installations": ("以前的 Windows 安装", "Windows.old，删除后无法回退旧版本", True),
    "Recycle Bin": ("回收站", "清空后不可恢复", True),
}
IRREVERSIBLE = {k for k, v in HANDLERS.items() if v[2]}
_BASE = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\VolumeCaches"


def _admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def set_selection(selected):
    """
    只勾选白名单内选中项，并把所有非白名单处理器的 StateFlags0064 清零。
    必须清零：否则上一次 /sageset 留下的旧选择会被 /sagerun 一并执行。
    """
    if os.name != "nt":
        return False, "仅支持 Windows"
    if not _admin():
        return False, "需要管理员权限"
    import winreg
    unknown = [s for s in selected if s not in HANDLERS]
    if unknown:
        return False, "不在白名单内：" + "、".join(unknown)
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _BASE, 0,
                              winreg.KEY_READ | winreg.KEY_SET_VALUE)
        try:
            count = winreg.QueryInfoKey(root)[0]
            names = [winreg.EnumKey(root, i) for i in range(count)]
        finally:
            winreg.CloseKey(root)
        written = 0
        for name in names:
            try:
                key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                     _BASE + "\\" + name, 0, winreg.KEY_SET_VALUE)
            except OSError:
                continue      # 该处理器在此系统不存在/无权限，跳过
            try:
                winreg.SetValueEx(key, "StateFlags0064", 0, winreg.REG_DWORD,
                                  2 if name in selected else 0)
                written += 1
            finally:
                winreg.CloseKey(key)
        return True, "已写入 %d 项选择（白名单外已清零）" % len(selected)
    except OSError as e:
        return False, "写入 VolumeCaches 失败：%s" % e


def run(selected, confirm_irreversible=False, timeout=3600):
    """执行官方清理。返回 CleanReport（释放量以磁盘差值为参考）。"""
    rep = hs_cleancore.CleanReport()
    bad = [s for s in selected if s in IRREVERSIBLE]
    if bad and not confirm_irreversible:
        rep.add_skip("unsafe", "、".join(HANDLERS[b][0] for b in bad),
                     "不可逆项未二次确认，已拒绝执行")
        return rep.finish()
    ok, msg = set_selection(selected)
    if not ok:
        rep.add_skip("denied", "cleanmgr", msg)
        return rep.finish()
    rep.disk_before = hs_cleancore.disk_snapshot("C:\\")
    try:
        proc = subprocess.run(["cleanmgr", "/sagerun:64"],
                              capture_output=True, timeout=timeout)
        if proc.returncode != 0:
            rep.add_skip("other", "cleanmgr", "返回码 %d" % proc.returncode)
    except subprocess.TimeoutExpired:
        rep.add_skip("busy", "cleanmgr", "执行超时")
    except OSError as e:
        rep.add_skip("other", "cleanmgr", str(e))
    rep.disk_after = hs_cleancore.disk_snapshot("C:\\")
    return rep.finish()


def open_sageset():
    """打开官方选择界面，让用户自己看一遍（只读引导，不代选）。"""
    if os.name != "nt":
        return False, "仅支持 Windows"
    try:
        subprocess.Popen(["cleanmgr", "/sageset:64"])
        return True, "已打开官方磁盘清理选择界面"
    except OSError as e:
        return False, str(e)