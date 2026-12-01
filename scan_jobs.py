# -*- coding: utf-8 -*-
"""扫描任务注册表与任务函数。"""
from app_constants import (WINAPP2_RULES, BUILTIN_RULES_PATH, _diskmap_mod,
                           _sysreclaim_mod, _software_mod, _registry_mod, _startup_mod,
                           _hardware_mod, _drivers_mod, _virtual_mod,
                           _network_mod, _shredder_mod, _popup_mod,
                           _hs_rules_mod, _hs_syscache_mod, _hs_cleanmgr_mod)
from scanner import ScanEngine, format_size, get_size


# ==================== 扫描任务定义 ====================
# 每个任务：key -> (标题, 说明, 执行函数)
# 执行函数签名：fn(progress_cb) -> list[ScanResult]

def _job_deep(progress_cb):
    """深度清理 = 常规深度扫描 + 深层空间回收 + 注册表无效项"""
    engine = ScanEngine(progress_cb)
    results = list(engine.scan_deep())
    if _sysreclaim_mod:
        try:
            sr = _sysreclaim_mod.SysReclaimEngine(progress_cb)
            results += sr.scan_all_deep()
        except Exception:
            pass
    if _registry_mod:
        try:
            results += _registry_mod.RegistryEngine(progress_cb).scan_registry_junk()
        except Exception:
            pass
    return results


def _job_deep_reclaim(progress_cb):
    if not _sysreclaim_mod:
        return []
    return _sysreclaim_mod.SysReclaimEngine(progress_cb).scan_all_deep()


def _job_registry(progress_cb):
    if not _registry_mod:
        return []
    return _registry_mod.RegistryEngine(progress_cb).scan_registry_junk()


def _job_software_leftover(progress_cb):
    if not _software_mod:
        return []
    return _software_mod.SoftwareManager(progress_cb).scan_software_leftovers()


def _job_startup_junk(progress_cb):
    if not _startup_mod:
        return []
    return _startup_mod.StartupEngine(progress_cb).scan_startup_junk()


def _job_hardware_issues(progress_cb):
    if not _hardware_mod:
        return []
    return _hardware_mod.HardwareEngine(progress_cb).scan_hardware_issues()


def _job_driver_issues(progress_cb):
    if not _drivers_mod:
        return []
    return _drivers_mod.DriverEngine(progress_cb).scan_driver_issues()


def _job_virtual_issues(progress_cb):
    if not _virtual_mod:
        return []
    return _virtual_mod.VirtualDeviceEngine(progress_cb).scan_virtual_device_issues()


def _job_network_issues(progress_cb):
    if not _network_mod:
        return []
    return _network_mod.NetworkEngine(progress_cb).scan_network_issues()


def _job_shred_targets(progress_cb):
    if not _shredder_mod:
        return []
    return _shredder_mod.ShredEngine(progress_cb).scan_privacy_shred_targets()


def _job_popup_report(progress_cb):
    if not _popup_mod:
        return []
    return _popup_mod.PopupBlocker().scan_popup_report()


def _job_disk_report(progress_cb):
    if not _diskmap_mod:
        return []
    return _diskmap_mod.DiskMapEngine(progress_cb).scan_disk_report()


def _job_syscache(progress_cb):
    if not _hs_syscache_mod:
        return []
    return _hs_syscache_mod.scan_system_caches(progress_cb)


def _job_app_rules(progress_cb):
    if not _hs_rules_mod:
        return []
    rules = []
    try:
        rules.extend(_hs_rules_mod.load_rules(BUILTIN_RULES_PATH))
    except Exception:
        pass
    rules.extend(WINAPP2_RULES)
    return _hs_rules_mod.scan_rules(rules, progress_cb)


def _job_cache_clean(progress_cb):
    """缓存清理 = 系统缓存 + 应用缓存规则，合并成一次预览。"""
    results = []
    if _hs_syscache_mod:
        try:
            results += _hs_syscache_mod.scan_system_caches(
                lambda p, m: progress_cb(int(p * 0.5), m))
        except Exception:
            pass
    if _hs_rules_mod:
        rules = []
        try:
            rules.extend(_hs_rules_mod.load_rules(BUILTIN_RULES_PATH))
        except Exception:
            pass
        rules.extend(WINAPP2_RULES)
        try:
            results += _hs_rules_mod.scan_rules(
                rules, lambda p, m: progress_cb(50 + int(p * 0.5), m))
        except Exception:
            pass
    return results


def _job_targeted(progress_cb):
    """定向专清 = 微信 + QQ 缓存合并扫描。"""
    engine = ScanEngine(progress_cb)
    engine.reset()
    try:
        engine.scan_wechat()
    except Exception:
        pass
    try:
        engine.scan_qq()
    except Exception:
        pass
    return engine.results


SCAN_JOBS = {
    "quick": ("一键快速扫描", "快速扫描系统垃圾、临时文件、缓存、回收站等，耗时最短",
              lambda cb: ScanEngine(cb).scan_quick()),
    "all": ("C盘清理", "全方位扫描 C 盘：系统垃圾、缓存、社交软件缓存、隐私痕迹等（默认不含已接收文件）",
            lambda cb: ScanEngine(cb).scan_all()),
    "deep": ("深度清理", "深度扫描全部垃圾，并合并旧系统备份、组件存储、还原点、注册表无效项",
             _job_deep),
    "deep_reclaim": ("深层空间回收", "回收普通清理工具够不到的空间：Windows.old、WinSxS 组件存储、历史驱动、还原点、空文件夹",
                     _job_deep_reclaim),
    "syscache": ("系统缓存专项", "Delivery Optimization / WER / 着色器 / Store / 遥测日志",
                 _job_syscache),
    "app_rules": ("应用缓存清理", "规则引擎：内置应用缓存规则，可选导入 Winapp2.ini（先预览再清理）",
                  _job_app_rules),
    "cache_clean": ("缓存清理", "系统缓存 + 应用缓存规则合并扫描，可选导入 Winapp2.ini",
                    _job_cache_clean),
    "targeted": ("定向专清", "微信 + QQ 缓存合并扫描；已接收文件需勾选",
                 _job_targeted),
    "wechat": ("微信专清", "默认只清缓存/图片/视频；已接收文件需勾选",
               lambda cb: _single_scan(cb, lambda e: e.scan_wechat())),
    "qq": ("QQ专清", "默认只清缓存/图片/视频；已接收文件需勾选",
           lambda cb: _single_scan(cb, lambda e: e.scan_qq())),
    "privacy": ("隐私清理", "清理最近文档、剪贴板历史、图标缓存等隐私痕迹",
                lambda cb: _single_scan(cb, lambda e: e.scan_privacy_traces())),
    "large": ("系统大文件清理", "扫描 C 盘大容量文件（大于 100MB），供确认后搬家或删除",
              lambda cb: _single_scan(cb, lambda e: e.scan_large_files(min_size_mb=100))),
    "registry": ("注册表清理", "扫描无效的注册表项（卸载残留、失效路径引用、无效共享计数等）",
                 _job_registry),
    "software_leftover": ("卸载残留扫描", "比对注册表记录与磁盘目录，找出已卸载软件遗留的文件与失效记录",
                          _job_software_leftover),
    "startup": ("启动项问题扫描", "找出失效与可疑的开机自启项，加快开机速度",
                _job_startup_junk),
    "hardware": ("硬件健康检查", "检查硬盘健康、SSD TRIM 状态、电池健康与磁盘剩余空间",
                 _job_hardware_issues),
    "driver_issues": ("驱动残留检查", "检查内核驱动服务：驱动文件丢失的残留记录、未签名的第三方驱动",
                      _job_driver_issues),
    "virtual_issues": ("虚拟设备检查", "检查虚拟麦克风/声卡、虚拟网卡、虚拟摄像头等无真实硬件的设备是否残留",
                       _job_virtual_issues),
    "network": ("网络优化检查", "检查 DNS、hosts 映射、Winsock 目录等网络配置问题",
                _job_network_issues),
    "shred_targets": ("隐私文件粉碎", "扫描建议粉碎而非普通删除的敏感文件",
                      _job_shred_targets),
    "popup": ("弹窗扫描", "扫描当前屏幕上疑似广告的窗口",
              _job_popup_report),
    "disk_report": ("磁盘空间体检", "检查各磁盘剩余空间是否充足",
                    _job_disk_report),
}


def _single_scan(progress_cb, fn):
    """只跑单个扫描方法的小工具"""
    engine = ScanEngine(progress_cb)
    engine.reset()
    fn(engine)
    return engine.results
