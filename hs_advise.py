# -*- coding: utf-8 -*-
"""P3：卸载建议（只读）。参考 Winutil/Sophia 的思路，但不自动卸载、不碰系统组件。"""
from scanner import ScanResult, format_size

_PREINSTALL_HINTS = ("mcafee", "norton", "candy crush", "bubble witch",
                     "march of empires", "hidden city", "disney dreamlight",
                     "spotify ab", "tiktok", "booking.com", "amazon promo")


def advise(software_list, startup_names=None):
    """输入 software_manager.list_installed_software() 的结果，输出建议 ScanResult。
    全部 cleanable=False，只提示，绝不进入自动清理。"""
    startup_names = {s.lower() for s in (startup_names or [])}
    out = []
    for s in software_list:
        name = s.get("name", "")
        low = name.lower()
        if s.get("is_system_component") or s.get("is_update"):
            continue
        reasons = []
        if any(h in low for h in _PREINSTALL_HINTS):
            reasons.append("疑似厂商预装推广软件")
        size = s.get("estimated_size", 0) or 0
        date = s.get("install_date", "")
        if size > 500 * 1024 * 1024 and date and len(date) == 8 and date[:4].isdigit():
            if int(date[:4]) <= 2023:
                reasons.append("体积大且安装于 %s 年，长期未更新" % date[:4])
        if any(low in n or n in low for n in startup_names) and size > 200 * 1024 * 1024:
            reasons.append("开机自启且体积较大")
        if not reasons:
            continue
        out.append(ScanResult(
            category="卸载建议", source=name, path=s.get("install_location", ""),
            size=size, cleanable=False,
            description="；".join(reasons) + "。占用约 %s。"
                        "如确认不再使用，请到「软件管理」页手动卸载，本工具不会自动卸载。"
                        % format_size(size)))
    return out