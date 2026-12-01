# -*- coding: utf-8 -*-
"""全局常量与可选引擎导入：所有模块共享，避免循环依赖。"""
import os
import importlib


def _try_import(module_name):
    try:
        return importlib.import_module(module_name)
    except Exception:
        return None


_diskmap_mod = _try_import("diskmap")
_disktrend_mod = _try_import("disktrend")
_sysreclaim_mod = _try_import("sysreclaim")
_software_mod = _try_import("software_manager")
_registry_mod = _try_import("registry_cleaner")
_startup_mod = _try_import("startup_manager")
_hardware_mod = _try_import("hardware_info")
_drivers_mod = _try_import("drivers")
_virtual_mod = _try_import("virtual_devices")
_network_mod = _try_import("network_tools")
_shredder_mod = _try_import("shredder")
_popup_mod = _try_import("popup_blocker")
_health_mod = _try_import("health")
_hs_rules_mod = _try_import("hs_rules")
_hs_syscache_mod = _try_import("hs_syscache")
_hs_cleanmgr_mod = _try_import("hs_cleanmgr")
_hs_winapp2_mod = _try_import("hs_winapp2")
_hs_safety_mod = _try_import("hs_safety")

# 用户导入的 Winapp2 规则只保存在内存，不随包分发
WINAPP2_RULES = []
BUILTIN_RULES_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "rules", "builtin_apps.json")


# ==================== 颜色主题 ====================

class Theme:
    BG = "#f0f4f8"
    CARD_BG = "#ffffff"
    PRIMARY = "#1890ff"
    PRIMARY_DARK = "#096dd9"
    ACCENT = "#52c41a"
    WARNING = "#faad14"
    DANGER = "#ff4d4f"
    PURPLE = "#722ed1"
    TEXT = "#262626"
    TEXT_LIGHT = "#8c8c8c"
    SIDEBAR = "#001529"
    SIDEBAR_ITEM = "#d9d9d9"
    SIDEBAR_HOVER = "#12263f"
    SIDEBAR_ACTIVE = "#1890ff"
    BORDER = "#e8e8e8"
    GHOST_BG = "#e6f7ff"


# ==================== 侧边栏导航结构 ====================

NAV_GROUPS = [
    ("清理", [
        ("🏠  首页", "home"),
        ("⚡  一键扫描", "quick_scan"),
        ("🩺  电脑体检", "checkup"),
        ("🧹  C盘清理", "c_clean"),
        ("🔍  深度清理", "deep_clean"),
        ("🧩  缓存清理", "cache_clean"),
        ("🎯  定向专清", "targeted"),
        ("🪟  Windows 官方清理", "official_clean"),
    ]),
    ("空间", [
        ("🗺️  磁盘空间分析", "page:page_diskmap"),
        ("♻️  重复文件", "page:page_diskmap_dup"),
        ("📈  磁盘占用趋势", "page:page_disktrend"),
        ("🔮  空间洞察", "page:page_insights"),
        ("↩️  撤销与时间线", "page:page_undo"),
    ]),
    ("软件与系统", [
        ("📋  软件管理", "page:page_software"),
        ("🚀  启动项管理", "page:page_startup"),
        ("🧩  规则市场", "page:page_rules"),
        ("🗜️  软件压缩", "compress"),
    ]),
    ("磁盘维护", [
        ("💿  磁盘碎片整理", "defrag"),
        ("🔄  虚拟内存转移", "pagefile"),
        ("🧠  内存清理", "memory"),
    ]),
    ("隐私与安全", [
        ("🔥  文件粉碎", "page:page_shredder"),
        ("🔒  隐私清理", "privacy"),
        ("🛡️  弹窗拦截", "page:page_popup"),
    ]),
    ("系统", [
        ("🖥️  系统信息与网络", "page:page_systeminfo"),
        ("🎛️  虚拟设备管理", "page:page_virtual"),
        ("🔧  内核驱动服务", "page:page_drivers"),
    ]),
    ("工具", [
        ("📱  手机互传", "page:page_transfer"),
        ("🔗  设备协同", "page:page_link"),
        ("🔁  连续体验", "page:page_continuity"),
        ("🛡️  设备与信任", "page:page_devices"),
        ("⚙️  设置", "page:page_settings"),
    ]),
]

def get_size_safe(path):
    """安全获取路径体积"""
    try:
        if not os.path.exists(path):
            return 0
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        for dirpath, _dirnames, filenames in os.walk(path, onerror=lambda e: None):
            for f in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except (OSError, PermissionError):
                    pass
        return total
    except (OSError, PermissionError):
        return 0
