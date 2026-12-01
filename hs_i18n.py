# -*- coding: utf-8 -*-
"""界面文案国际化（zh / en）。

设计要点
--------
* 纯标准库、无第三方依赖，import 期不做任何 UI 操作。
* ``t(key, **kw)`` 支持 ``str.format`` 占位符；未知 key 依次回退
  当前语言 -> 中文 -> key 本身，永不抛异常。
* ``_`` 是 ``t`` 的简写，方便在 UI 代码中少量替换。
* 语言持久化到 ``hs_config``（惰性 import）；配置不可用时退化为内存状态。
* ``NAV_LABELS`` 提供导航 key -> {"zh": ..., "en": ...}，供主控替换
  ``app_constants.NAV_GROUPS`` 中的标签文本。

主控接入（main.py / app_shell.py）::

    import hs_i18n
    hs_i18n.set_language("en")
    label = hs_i18n.NAV_LABELS.get(key, {}).get(hs_i18n.get_language(), text)
"""

import threading

LANGUAGES = ("zh", "en")

_DEFAULT_LANGUAGE = "zh"

LOCK = threading.RLock()

_language = _DEFAULT_LANGUAGE
_config_obj = None
_config_path = None

# ----------------------------------------------------------------------
# 导航标签（25 项，与 app_constants.NAV_GROUPS 一一对应）
# ----------------------------------------------------------------------

NAV_LABELS = {
    "home": {"zh": "🏠  首页", "en": "🏠  Home"},
    "quick_scan": {"zh": "⚡  一键扫描", "en": "⚡  Quick Scan"},
    "checkup": {"zh": "🩺  电脑体检", "en": "🩺  Checkup"},
    "c_clean": {"zh": "🧹  C盘清理", "en": "🧹  C: Cleanup"},
    "deep_clean": {"zh": "🔍  深度清理", "en": "🔍  Deep Clean"},
    "cache_clean": {"zh": "🧩  缓存清理", "en": "🧩  Cache Clean"},
    "targeted": {"zh": "🎯  定向专清", "en": "🎯  Targeted Clean"},
    "official_clean": {"zh": "🪟  Windows 官方清理", "en": "🪟  Windows Cleanup"},
    "page:page_diskmap": {"zh": "🗺️  磁盘空间分析", "en": "🗺️  Disk Space Map"},
    "page:page_diskmap_dup": {"zh": "♻️  重复文件", "en": "♻️  Duplicate Files"},
    "page:page_disktrend": {"zh": "📈  磁盘占用趋势", "en": "📈  Disk Trend"},
    "page:page_software": {"zh": "📋  软件管理", "en": "📋  Software"},
    "page:page_startup": {"zh": "🚀  启动项管理", "en": "🚀  Startup Items"},
    "compress": {"zh": "🗜️  软件压缩", "en": "🗜️  Compression"},
    "defrag": {"zh": "💿  磁盘碎片整理", "en": "💿  Defragment"},
    "pagefile": {"zh": "🔄  虚拟内存转移", "en": "🔄  Pagefile Move"},
    "memory": {"zh": "🧠  内存清理", "en": "🧠  Memory Cleanup"},
    "page:page_shredder": {"zh": "🔥  文件粉碎", "en": "🔥  File Shredder"},
    "privacy": {"zh": "🔒  隐私清理", "en": "🔒  Privacy Cleanup"},
    "page:page_popup": {"zh": "🛡️  弹窗拦截", "en": "🛡️  Popup Blocker"},
    "page:page_systeminfo": {"zh": "🖥️  系统信息与网络", "en": "🖥️  System & Network"},
    "page:page_virtual": {"zh": "🎛️  虚拟设备管理", "en": "🎛️  Virtual Devices"},
    "page:page_drivers": {"zh": "🔧  内核驱动服务", "en": "🔧  Kernel Drivers"},
    "page:page_transfer": {"zh": "📱  手机互传", "en": "📱  Phone Transfer"},
    "page:page_link": {"zh": "🔗  设备协同", "en": "🔗  Device Link"},
    "page:page_insights": {"zh": "🔮  空间洞察", "en": "🔮  Insights"},
    "page:page_undo": {"zh": "↩️  撤销与时间线", "en": "↩️  Undo Timeline"},
    "page:page_rules": {"zh": "🧩  规则市场", "en": "🧩  Rule Market"},
    "page:page_continuity": {"zh": "🔁  连续体验", "en": "🔁  Continuity"},
    "page:page_devices": {"zh": "🛡️  设备与信任", "en": "🛡️  Device Trust"},
    "page:page_settings": {"zh": "⚙️  设置", "en": "⚙️  Settings"},
}

NAV_GROUPS_TEXT = {
    "清理": {"zh": "清理", "en": "Cleanup"},
    "空间": {"zh": "空间", "en": "Space"},
    "软件与系统": {"zh": "软件与系统", "en": "Software & System"},
    "磁盘维护": {"zh": "磁盘维护", "en": "Disk Maintenance"},
    "隐私与安全": {"zh": "隐私与安全", "en": "Privacy & Security"},
    "系统": {"zh": "系统", "en": "System"},
    "工具": {"zh": "工具", "en": "Tools"},
}

_ZH = {
    # ---- 应用级 ----
    "app.title": "合枢 HS - 电脑清理与设备互联",
    "app.slogan": "清理系统盘 · 释放空间 · 手机互联",
    "app.ready": "就绪",

    # ---- 导航分组 ----
    "nav.group.cleanup": "清理",
    "nav.group.space": "空间",
    "nav.group.software": "软件与系统",
    "nav.group.disk": "磁盘维护",
    "nav.group.privacy": "隐私与安全",
    "nav.group.system": "系统",
    "nav.group.tools": "工具",

    # ---- 设置页 ----
    "settings.title": "设置",
    "settings.desc": "外观、隐私、清理保留与实验项。所有开关即时保存到本机配置，不会上传任何数据；遥测默认关闭。",
    "settings.tab.appearance": "外观与语言",
    "settings.tab.privacy": "隐私",
    "settings.tab.cleanup": "清理与保留",
    "settings.tab.experimental": "实验功能",
    "settings.theme": "主题",
    "settings.theme.note": "深色主题需要主控重建窗口；「跟随系统」依赖主题模块。",
    "settings.language": "界面语言",
    "settings.language.note": "切换后部分旧页面仍为中文，重启后完全生效。",
    "settings.telemetry": "匿名使用统计",
    "settings.telemetry.note": "默认关闭；开启后仅上报功能使用次数，不含文件路径与内容。",
    "settings.undo_days": "撤销保留天数",
    "settings.undo_days.note": "隔离区文件超过该天数会被自动清理。",
    "settings.tray": "启用托盘图标",
    "settings.tray.note": "关闭后主窗口关闭即退出程序。",
    "settings.hotkey": "全局热键",
    "settings.export_log": "📤 导出日志",
    "settings.export_audit": "🧾 导出审计",
    "settings.version": "当前版本：{version}",

    # ---- 主题 / 语言选项 ----
    "theme.light": "浅色",
    "theme.dark": "深色",
    "theme.system": "跟随系统",
    "lang.zh": "简体中文",
    "lang.en": "English",

    # ---- 撤销页 ----
    "page.undo.title": "撤销与时间线",
    "page.undo.desc": "列出每次清理的批次与可恢复条目。只有进入过隔离区的文件才能恢复。",
    "page.undo.refresh": "🔄 刷新",
    "page.undo.restore": "↩ 恢复选中",
    "page.undo.prune": "🧹 清理过期",
    "page.undo.export": "📤 导出报告",
    "page.undo.empty": "暂无可恢复的清理记录",
    "page.undo.done": "已恢复 {count} 个文件",

    # ---- 设备信任页 ----
    "page.devices.title": "设备信任",
    "page.devices.desc": "这里列出所有配对过这台电脑的手机。设备 ID 只保存 SHA-256 摘要。",
    "page.devices.refresh": "🔄 刷新",
    "page.devices.revoke": "⛔ 吊销选中",
    "page.devices.permissions": "🔐 编辑权限",
    "page.devices.revoke_all": "全部吊销",
    "page.devices.pair": "➕ 配对新设备",
    "page.devices.empty": "还没有配对过的手机",
    "page.devices.revoked": "已吊销 {count} 台设备",

    # ---- 连续体验页 ----
    "page.continuity.title": "连续体验",
    "page.continuity.desc": "手机复制过的内容、收到的通知，以及这台手机被授予的能力，都在这里。",
    "page.continuity.refresh": "🔄 刷新",
    "page.continuity.pin": "📌 置顶/取消",
    "page.continuity.copy": "📋 复制",
    "page.continuity.sync": "📲 同步到手机",
    "page.continuity.clear": "🧹 清空历史",
    "page.continuity.search": "🔍 搜索",
    "page.continuity.clear_filter": "✖ 清除条件",
    "page.continuity.all_read": "✅ 全部已读",
    "page.continuity.mark_read": "☑ 标记选中已读",
    "page.continuity.clear_notifications": "🧹 清空通知",
    "page.continuity.clipboard_tab": "剪贴板",
    "page.continuity.notification_tab": "通知",
    "page.continuity.empty": "暂无记录",

    # ---- 规则页 ----
    "page.rules.title": "规则市场",
    "page.rules.desc": "导入、校验与启用第三方清理规则；所有规则先校验签名再加载。",
    "page.rules.refresh": "🔄 刷新",
    "page.rules.import": "📥 导入规则",
    "page.rules.enable": "✅ 启用",
    "page.rules.disable": "⏸ 停用",
    "page.rules.verify": "🔐 校验签名",
    "page.rules.remove": "🗑 删除",
    "page.rules.empty": "还没有导入任何规则包",

    # ---- 洞察页 ----
    "page.insight.title": "清理洞察",
    "page.insight.desc": "预测可释放空间、评估清理影响，并给出可执行的清理剧本。",
    "page.insight.simulate": "🔮 模拟清理",
    "page.insight.apply": "✅ 执行选中",
    "page.insight.undo": "↩ 撤销本次",
    "page.insight.refresh": "🔄 刷新",
    "page.insight.forecast": "预计可释放 {size}",
    "page.insight.risk_low": "风险较低，可放心清理",
    "page.insight.risk_high": "含系统关键项，建议逐项确认",

    # ---- 托盘 ----
    "tray.tooltip": "合枢 HS - 清理与设备互联",
    "tray.open": "打开主窗口",
    "tray.scan": "一键扫描",
    "tray.exit": "退出",
    "tray.failed": "托盘图标创建失败，已降级为无托盘模式",
    "tray.disabled": "托盘已在设置中关闭",

    # ---- 热键 ----
    "hotkey.label": "全局热键",
    "hotkey.hint": "按下 {seq} 可随时唤出主窗口并开始一键扫描",
    "hotkey.registered": "热键已注册：{seq}",
    "hotkey.failed": "热键注册失败（可能被其他程序占用）：{seq}",
    "hotkey.invalid": "无法识别的热键组合：{seq}",
    "hotkey.unregistered": "热键已注销",

    # ---- 右键菜单 ----
    "shellmenu.title": "发送到合枢 HS 手机",
    "shellmenu.installed": "已添加右键菜单「发送到合枢 HS 手机」",
    "shellmenu.removed": "已移除右键菜单",
    "shellmenu.failed": "写入右键菜单失败",

    # ---- 引导 ----
    "onboarding.title": "欢迎使用合枢 HS",
    "onboarding.step": "第 {current} / {total} 步",
    "onboarding.next": "下一步",
    "onboarding.prev": "上一步",
    "onboarding.finish": "开始使用",
    "onboarding.skip": "跳过",
    "onboarding.safety.title": "安全承诺",
    "onboarding.safety.body": "删除的文件先进入隔离区，可随时恢复；所有清理均可撤销。",
    "onboarding.privacy.title": "隐私选择",
    "onboarding.privacy.body": "遥测默认关闭；剪贴板与通知同步只在本机局域网内传输。",
    "onboarding.done.title": "准备就绪",
    "onboarding.done.body": "可以开始扫描了。设置页可随时调整主题、语言与保留天数。",

    # ---- 常见错误 ----
    "error.generic": "操作失败：{detail}",
    "error.permission": "权限不足，请以管理员身份运行",
    "error.network": "网络不可用，请检查连接",
    "error.config": "配置读取失败，已使用默认值",
    "error.module_missing": "模块缺失：{name}",
    "error.cancelled": "操作已取消",
    "error.io": "文件读写失败：{detail}",
    "error.unsupported": "当前系统不支持该功能",
}

_EN = {
    "app.title": "HeShu HS - Cleanup & Device Link",
    "app.slogan": "Clean the system drive - free space - link your phone",
    "app.ready": "Ready",

    "nav.group.cleanup": "Cleanup",
    "nav.group.space": "Space",
    "nav.group.software": "Software & System",
    "nav.group.disk": "Disk Maintenance",
    "nav.group.privacy": "Privacy & Security",
    "nav.group.system": "System",
    "nav.group.tools": "Tools",

    "settings.title": "Settings",
    "settings.desc": "Appearance, privacy, cleanup retention and experiments. Changes are saved locally and never uploaded; telemetry is off by default.",
    "settings.tab.appearance": "Appearance & Language",
    "settings.tab.privacy": "Privacy",
    "settings.tab.cleanup": "Cleanup & Retention",
    "settings.tab.experimental": "Experimental",
    "settings.theme": "Theme",
    "settings.theme.note": "Dark mode needs the host to rebuild the window; Follow system depends on the theme module.",
    "settings.language": "Language",
    "settings.language.note": "Legacy pages stay in Chinese until restart.",
    "settings.telemetry": "Anonymous usage stats",
    "settings.telemetry.note": "Off by default; only feature counters are sent, never paths or file contents.",
    "settings.undo_days": "Undo retention (days)",
    "settings.undo_days.note": "Quarantined files older than this are purged automatically.",
    "settings.tray": "Enable tray icon",
    "settings.tray.note": "When disabled, closing the main window exits the app.",
    "settings.hotkey": "Global hotkey",
    "settings.export_log": "📤 Export log",
    "settings.export_audit": "🧾 Export audit",
    "settings.version": "Version: {version}",

    "theme.light": "Light",
    "theme.dark": "Dark",
    "theme.system": "Follow system",
    "lang.zh": "简体中文",
    "lang.en": "English",

    "page.undo.title": "Undo & Timeline",
    "page.undo.desc": "Every cleanup batch with restorable entries. Only quarantined files can be restored.",
    "page.undo.refresh": "🔄 Refresh",
    "page.undo.restore": "↩ Restore selected",
    "page.undo.prune": "🧹 Purge expired",
    "page.undo.export": "📤 Export report",
    "page.undo.empty": "No restorable cleanup records",
    "page.undo.done": "Restored {count} files",

    "page.devices.title": "Device Trust",
    "page.devices.desc": "Phones paired with this PC. Device IDs are stored as SHA-256 digests only.",
    "page.devices.refresh": "🔄 Refresh",
    "page.devices.revoke": "⛔ Revoke selected",
    "page.devices.permissions": "🔐 Edit permissions",
    "page.devices.revoke_all": "Revoke all",
    "page.devices.pair": "➕ Pair new device",
    "page.devices.empty": "No paired phones yet",
    "page.devices.revoked": "Revoked {count} devices",

    "page.continuity.title": "Continuity",
    "page.continuity.desc": "Clipboard items, notifications and the capabilities granted to your phone.",
    "page.continuity.refresh": "🔄 Refresh",
    "page.continuity.pin": "📌 Pin/Unpin",
    "page.continuity.copy": "📋 Copy",
    "page.continuity.sync": "📲 Send to phone",
    "page.continuity.clear": "🧹 Clear history",
    "page.continuity.search": "🔍 Search",
    "page.continuity.clear_filter": "✖ Clear filter",
    "page.continuity.all_read": "✅ Mark all read",
    "page.continuity.mark_read": "☑ Mark selected read",
    "page.continuity.clear_notifications": "🧹 Clear notifications",
    "page.continuity.clipboard_tab": "Clipboard",
    "page.continuity.notification_tab": "Notifications",
    "page.continuity.empty": "Nothing here yet",

    "page.rules.title": "Rule Market",
    "page.rules.desc": "Import, verify and enable third-party cleanup rules. Signatures are checked before loading.",
    "page.rules.refresh": "🔄 Refresh",
    "page.rules.import": "📥 Import rules",
    "page.rules.enable": "✅ Enable",
    "page.rules.disable": "⏸ Disable",
    "page.rules.verify": "🔐 Verify signature",
    "page.rules.remove": "🗑 Remove",
    "page.rules.empty": "No rule packs imported",

    "page.insight.title": "Cleanup Insights",
    "page.insight.desc": "Forecast reclaimable space, assess impact and run suggested recipes.",
    "page.insight.simulate": "🔮 Simulate",
    "page.insight.apply": "✅ Run selected",
    "page.insight.undo": "↩ Undo this run",
    "page.insight.refresh": "🔄 Refresh",
    "page.insight.forecast": "About {size} reclaimable",
    "page.insight.risk_low": "Low risk, safe to clean",
    "page.insight.risk_high": "Contains critical items, review each one",

    "tray.tooltip": "HeShu HS - Cleanup & Device Link",
    "tray.open": "Open main window",
    "tray.scan": "Quick scan",
    "tray.exit": "Exit",
    "tray.failed": "Tray icon unavailable, running without a tray",
    "tray.disabled": "Tray disabled in settings",

    "hotkey.label": "Global hotkey",
    "hotkey.hint": "Press {seq} to summon the window and start a quick scan",
    "hotkey.registered": "Hotkey registered: {seq}",
    "hotkey.failed": "Hotkey registration failed (maybe taken): {seq}",
    "hotkey.invalid": "Unsupported hotkey combination: {seq}",
    "hotkey.unregistered": "Hotkey unregistered",

    "shellmenu.title": "Send to HeShu HS Phone",
    "shellmenu.installed": "Context menu entry installed",
    "shellmenu.removed": "Context menu entry removed",
    "shellmenu.failed": "Failed to write context menu entry",

    "onboarding.title": "Welcome to HeShu HS",
    "onboarding.step": "Step {current} of {total}",
    "onboarding.next": "Next",
    "onboarding.prev": "Back",
    "onboarding.finish": "Get started",
    "onboarding.skip": "Skip",
    "onboarding.safety.title": "Safety promise",
    "onboarding.safety.body": "Deleted files go to quarantine first and can be restored; every cleanup is undoable.",
    "onboarding.privacy.title": "Privacy choices",
    "onboarding.privacy.body": "Telemetry is off by default; clipboard and notifications stay on your LAN.",
    "onboarding.done.title": "All set",
    "onboarding.done.body": "You can start scanning now. Theme, language and retention can be changed in Settings.",

    "error.generic": "Operation failed: {detail}",
    "error.permission": "Permission denied, please run as administrator",
    "error.network": "Network unavailable, check your connection",
    "error.config": "Failed to read config, defaults applied",
    "error.module_missing": "Missing module: {name}",
    "error.cancelled": "Operation cancelled",
    "error.io": "File I/O failed: {detail}",
    "error.unsupported": "Not supported on this platform",
}

_STRINGS = {"zh": _ZH, "en": _EN}

for _group_key, _group_text in (
        ("cleanup", "清理"), ("space", "空间"), ("software", "软件与系统"),
        ("disk", "磁盘维护"), ("privacy", "隐私与安全"), ("system", "系统"),
        ("tools", "工具")):
    _ZH["nav.group." + _group_key] = _group_text
    _EN["nav.group." + _group_key] = NAV_GROUPS_TEXT[_group_text]["en"]

for _nav_key, _nav_text in NAV_LABELS.items():
    _ZH["nav." + _nav_key] = _nav_text["zh"]
    _EN["nav." + _nav_key] = _nav_text["en"]


# ----------------------------------------------------------------------
# 语言持久化（惰性使用 hs_config）
# ----------------------------------------------------------------------

def _config():
    """惰性获取配置对象；配置模块或磁盘不可用时返回 None。"""
    global _config_obj, _config_path
    try:
        import hs_config
        path = hs_config.default_path()
    except Exception:
        return None
    with LOCK:
        if _config_obj is None or _config_path != path:
            try:
                _config_obj = hs_config.Config(path=path, debounce=0)
                _config_path = path
            except Exception:
                _config_obj = None
                _config_path = None
    return _config_obj


def _forget_config():
    """丢弃缓存的配置对象（测试或切换 State 目录后调用）。"""
    global _config_obj, _config_path
    with LOCK:
        _config_obj = None
        _config_path = None


def normalize_language(value):
    """把 ``zh-CN`` / ``en_US`` / ``ZH`` 规范化成 ``zh`` / ``en``；非法返回 None。"""
    if not isinstance(value, str):
        return None
    head = value.replace("_", "-").split("-", 1)[0].strip().lower()
    return head if head in LANGUAGES else None


def _initial_language():
    cfg = _config()
    if cfg is not None:
        try:
            found = normalize_language(cfg.get("language", _DEFAULT_LANGUAGE))
            if found:
                return found
        except Exception:
            pass
    return _DEFAULT_LANGUAGE


def get_language():
    """返回当前语言代码（zh / en）。"""
    with LOCK:
        return _language


language = get_language


def set_language(lang):
    """切换语言并持久化；未知语言抛 ValueError。返回实际生效的语言。"""
    global _language
    norm = normalize_language(lang)
    if not norm:
        raise ValueError("不支持的语言: %r" % (lang,))
    with LOCK:
        _language = norm
    cfg = _config()
    if cfg is not None:
        try:
            cfg.set("language", norm)
        except Exception:
            pass
    return norm


# 导入期只读取一次配置，失败静默回退中文
try:
    _language = _initial_language()
except Exception:
    _language = _DEFAULT_LANGUAGE


# ----------------------------------------------------------------------
# 翻译
# ----------------------------------------------------------------------

def has_key(key, lang=None):
    table = _STRINGS.get(lang or get_language(), {})
    return key in table


def lookup(key, lang=None):
    """按 当前语言 -> zh -> key 顺序取原始字符串。"""
    code = lang or get_language()
    text = _STRINGS.get(code, {}).get(key)
    if text is None:
        text = _ZH.get(key)
    if text is None:
        return key if isinstance(key, str) else str(key)
    return text


def t(key, **kw):
    """翻译 + 占位符格式化；任何异常都退化为原文，绝不抛出。"""
    text = lookup(key)
    if not kw:
        return text
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError, AttributeError):
        return text


_ = t


def tr(key, **kw):
    """``t`` 的显式别名（避免与 gettext 风格混淆）。"""
    return t(key, **kw)


def nav_text(key, lang=None):
    """导航项标签；key 不在 NAV_LABELS 时返回 key。"""
    code = lang or get_language()
    item = NAV_LABELS.get(key)
    if not item:
        return key
    return item.get(code) or item.get("zh") or key


def group_text(name, lang=None):
    """导航分组名（中文原名或英文）。"""
    code = lang or get_language()
    item = NAV_GROUPS_TEXT.get(name)
    if not item:
        return name
    return item.get(code) or item.get("zh") or name


def nav_groups(groups, lang=None):
    """把 ``NAV_GROUPS`` 转换成当前语言的结构（不修改入参）。

    入参形如 ``[("清理", [("🏠  首页", "home"), ...]), ...]``，
    返回 ``[(分组名, [(标签, key), ...]), ...]``。
    """
    code = lang or get_language()
    out = []
    for name, items in groups:
        new_items = []
        for text, key in items:
            item = NAV_LABELS.get(key)
            new_items.append((item.get(code) if item else text, key))
        out.append((group_text(name, code), new_items))
    return out


def missing_keys(lang="en"):
    """返回该语言相对中文缺失的 key 集合（便于自检）。"""
    base = set(_ZH)
    return sorted(base - set(_STRINGS.get(lang, {})))


def extra_keys(lang="en"):
    """返回该语言相对中文多出的 key 集合。"""
    base = set(_ZH)
    return sorted(set(_STRINGS.get(lang, {})) - base)
