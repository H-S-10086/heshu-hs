# -*- coding: utf-8 -*-
"""P0 系统缓存扫描：只产出 ScanResult(category='系统垃圾')，直接走现有清理分派。
图标缓存/缩略图已在 scanner.py，这里不重复。不自动停服务——被占用的文件交给报告分类。"""
import os
from scanner import ScanResult, get_size, format_size


def _env(name, default=""):
    return os.environ.get(name, default)


def _targets():
    wr = _env("SystemRoot", r"C:\Windows")
    la = _env("LOCALAPPDATA")
    pd = _env("ProgramData", r"C:\ProgramData")
    return [
        ("Delivery Optimization 缓存",
         [os.path.join(wr, "ServiceProfiles", "NetworkService", "AppData",
                       "Local", "Microsoft", "Windows", "DeliveryOptimization", "Cache")],
         "【需管理员】Windows 更新分发缓存。文件常被 DoSvc 占用，占用项会如实跳过；"
         "建议优先用「官方清理」的 Delivery Optimization 项。"),
        ("Windows 错误报告(WER)",
         [os.path.join(pd, "Microsoft", "Windows", "WER", "ReportQueue"),
          os.path.join(pd, "Microsoft", "Windows", "WER", "ReportArchive"),
          os.path.join(la, "Microsoft", "Windows", "WER", "ReportQueue"),
          os.path.join(la, "Microsoft", "Windows", "WER", "ReportArchive")],
         "崩溃报告队列/归档。删除后不影响系统运行，但会丢失排障线索。"),
        ("DirectX 着色器缓存",
         [os.path.join(la, "D3DSCache")],
         "游戏/应用的着色器缓存，删除后首次启动会重新编译，短暂变慢属正常。"),
        ("Microsoft Store 缓存",
         [os.path.join(la, "Packages", "Microsoft.WindowsStore_8wekyb3d8bbwe", "LocalCache")],
         "商店应用缓存，删除后自动重建。"),
        ("WinINet 网络缓存",
         [os.path.join(la, "Microsoft", "Windows", "INetCache")],
         "系统组件的网络缓存。部分文件被占用时会如实跳过。"),
        ("遥测日志(ETL)",
         [os.path.join(pd, "Microsoft", "Diagnosis", "ETLLogs", "AutoLogger"),
          os.path.join(pd, "Microsoft", "Diagnosis", "ETLLogs", "ShutdownLogger")],
         "【需管理员】DiagTrack 日志。服务运行中的文件会被占用跳过，"
         "本工具不会自动停止服务。"),
    ]


def scan_system_caches(progress_cb=None):
    results = []
    items = _targets()
    for i, (source, paths, desc) in enumerate(items):
        if progress_cb:
            progress_cb(int((i + 1) / len(items) * 100), "正在扫描 " + source)
        real, total = [], 0
        for p in paths:
            if p and os.path.isdir(p):
                s = get_size(p)
                if s > 0:
                    real.append(p)
                    total += s
        if total > 0:
            results.append(ScanResult(
                category="系统垃圾", source=source,
                path="；".join(real[:3]) + (" 等 %d 项" % len(real) if len(real) > 3 else ""),
                paths=real, size=total, description=desc))
    return results