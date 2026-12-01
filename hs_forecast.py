# -*- coding: utf-8 -*-
"""空间预测：用 disktrend 的历史快照做线性回归，回答"还能撑多久"。

数据来源与写入口径完全一致：``<history_dir>/disk_history.json``
（``{盘符: [{"t": ISO时间, "total", "used", "free", "reason"}, ...]}``），
由 ``disktrend.DiskTrendEngine`` 每次启动/清理后写入。本模块只读。

输出（``forecast()`` 返回 dict）::

    status               ok / unknown
    drive                盘符
    samples              样本数
    span_days            样本跨度（天）
    current_gb           当前已用（GB）
    capacity_gb / free_gb
    slope_gb_per_day     回归斜率，>0 表示每天增长
    intercept_gb / r2
    days_to_full         预计写满天数；不在增长时为 None
    projected_free_gb    预测 horizon 后的剩余
    confidence           high / medium / low
    recommendation       中文建议
    text                 中文整段说明

样本 < 3 直接返回 status="unknown"（不做外推）。
"""

import json
import os

GB = 1024.0 ** 3


def default_history_dir():
    base = os.environ.get("USERPROFILE") or os.environ.get("TEMP", ".")
    return os.path.join(base, "CleanMasterBackup")


def load_history(history_dir=None):
    """读取原始历史 JSON；损坏/缺失返回 {}。"""
    path = os.path.join(history_dir or default_history_dir(), "disk_history.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _points(history, drive):
    letter = str(drive or "C").rstrip(":\\").upper()[:1] or "C"
    raw = history.get(letter) or []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            from datetime import datetime
            when = datetime.fromisoformat(str(item.get("t")))
        except (TypeError, ValueError):
            continue
        try:
            used = float(item.get("used") or 0)
            total = float(item.get("total") or 0)
            free = float(item.get("free") or 0)
        except (TypeError, ValueError):
            continue
        out.append({"dt": when, "used": used, "total": total, "free": free})
    out.sort(key=lambda p: p["dt"])
    return out


def points(history, drive):
    """公开的样本读取入口（供顾问/页面复用）。"""
    return _points(history, drive)


def _regress(points):
    """最小二乘回归，x 单位为天，y 单位为 GB。返回 (slope, intercept, r2)。"""
    x0 = points[0]["dt"]
    xs = [(p["dt"] - x0).total_seconds() / 86400.0 for p in points]
    ys = [p["used"] / GB for p in points]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx <= 1e-12:
        return 0.0, mean_y, 0.0
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    if ss_tot <= 1e-12:
        r2 = 1.0 if ss_res <= 1e-12 else 0.0
    else:
        r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
    return slope, intercept, r2


def _confidence(samples, span_days, r2):
    if samples >= 6 and span_days >= 5 and r2 >= 0.8:
        return "high"
    if samples >= 4 and span_days >= 1 and r2 >= 0.4:
        return "medium"
    if samples >= 3:
        return "low"
    return "low"


def _recommendation(days_to_full, slope, confidence, free_gb):
    if slope <= 0.01:
        return "已用空间基本不增长，无需处理；建议每月复查一次趋势即可。"
    if days_to_full is None:
        return "按当前速度看不到写满风险，保持定期清理即可。"
    if days_to_full <= 3:
        return ("预计 %.1f 天后磁盘写满，请立即清理：先清开发者缓存/浏览器缓存，"
                "再考虑搬移大文件。" % days_to_full)
    if days_to_full <= 14:
        return ("预计 %.1f 天后写满，建议本周做一次清理（回收站、下载目录、"
                "包管理器缓存优先）。" % days_to_full)
    if days_to_full <= 60:
        return "预计 %.1f 天后写满，可安排一次例行清理，暂不紧急。" % days_to_full
    if confidence == "low":
        return ("按当前斜率约 %.1f 天后写满，但样本少、拟合度低，"
                "建议再积累几天数据后复看。" % days_to_full)
    return "空间充足（预计 %.1f 天后才写满），保持现状即可。" % days_to_full


def _unknown(drive, points, reason):
    text = "%s 盘：%s 历史快照不足（当前 %d 个），无法做趋势预测。%s" % (
        drive, reason, len(points),
        "本工具会在每次启动和清理后自动记录快照，积累 3 个以上样本即可预测。")
    return {
        "status": "unknown",
        "drive": drive,
        "samples": len(points),
        "span_days": 0.0,
        "current_gb": round(points[-1]["used"] / GB, 2) if points else 0.0,
        "capacity_gb": round(points[-1]["total"] / GB, 2) if points else 0.0,
        "free_gb": round(points[-1]["free"] / GB, 2) if points else 0.0,
        "slope_gb_per_day": 0.0,
        "intercept_gb": 0.0,
        "r2": 0.0,
        "days_to_full": None,
        "projected_free_gb": None,
        "confidence": "unknown",
        "recommendation": text,
        "text": text,
    }


def forecast(drive="C", days=30, history_dir=None, history=None):
    """单盘预测。history 可直接传 dict（便于测试/离线计算）。"""
    letter = str(drive or "C").rstrip(":\\").upper()[:1] or "C"
    data = history if isinstance(history, dict) else load_history(history_dir)
    points = _points(data, letter)
    if len(points) < 3:
        return _unknown(letter, points, "至少需要 3 个")
    slope, intercept, r2 = _regress(points)

    last = points[-1]
    span_days = (last["dt"] - points[0]["dt"]).total_seconds() / 86400.0
    free_gb = last["free"] / GB
    capacity_gb = last["total"] / GB
    current_gb = last["used"] / GB
    horizon = max(1, int(days or 30))

    if slope > 1e-6:
        days_to_full = max(0.0, free_gb / slope)
    elif slope < -1e-6:
        days_to_full = None            # 正在释放，不会写满
    else:
        days_to_full = None

    projected_free = free_gb - slope * horizon
    confidence = _confidence(len(points), span_days, r2)
    recommendation = _recommendation(days_to_full, slope, confidence, free_gb)

    if days_to_full is None:
        trend = ("已用空间每天减少 %.2f GB（正在释放）" % abs(slope)
                 if slope < -1e-6 else "已用空间基本持平")
        tail = "按当前趋势不会写满。"
    else:
        trend = "已用空间每天增长 %.2f GB" % slope
        tail = "按此速度约 %.1f 天后写满。" % days_to_full
    text = ("%s 盘：当前已用 %.1f GB / 共 %.1f GB，剩余 %.1f GB；%s，"
            "拟合度 R2=%.2f（%d 个样本 / %.1f 天，置信度 %s）。%s %s"
            % (letter, current_gb, capacity_gb, free_gb, trend, r2,
               len(points), span_days, confidence, tail, recommendation))

    return {
        "status": "ok",
        "drive": letter,
        "samples": len(points),
        "span_days": round(span_days, 2),
        "current_gb": round(current_gb, 2),
        "capacity_gb": round(capacity_gb, 2),
        "free_gb": round(free_gb, 2),
        "slope_gb_per_day": round(slope, 4),
        "intercept_gb": round(intercept, 2),
        "r2": round(r2, 3),
        "days_to_full": None if days_to_full is None else round(days_to_full, 1),
        "projected_free_gb": round(projected_free, 2),
        "horizon_days": horizon,
        "confidence": confidence,
        "recommendation": recommendation,
        "text": text,
    }


def list_drives(history=None, history_dir=None):
    """历史里出现过的盘符（升序）。"""
    data = history if isinstance(history, dict) else load_history(history_dir)
    return sorted(str(k).upper()[:1] for k in data if str(k).strip())


def forecast_all(days=30, history_dir=None, history=None):
    """多盘预测，返回 list[dict]；没有任何历史时返回空列表。"""
    data = history if isinstance(history, dict) else load_history(history_dir)
    out = []
    for drive in list_drives(history=data):
        item = forecast(drive=drive, days=days, history=data)
        if item.get("capacity_gb"):
            out.append(item)
    return out


def summary_text(items):
    """把多盘结果压成一段中文摘要。"""
    if not items:
        return "还没有磁盘历史快照，无法预测。请让程序运行几次或执行一次清理后再查看。"
    lines = []
    for item in items:
        if item.get("status") != "ok":
            lines.append("%s 盘：样本不足（%d 个），暂不预测。"
                         % (item.get("drive", "?"), item.get("samples", 0)))
            continue
        if item.get("days_to_full") is None:
            lines.append("%s 盘：剩余 %.1f GB，趋势平稳或正在释放。"
                         % (item["drive"], item["free_gb"]))
        else:
            lines.append("%s 盘：每天 %+.2f GB，约 %.0f 天后写满（%s）。"
                         % (item["drive"], item["slope_gb_per_day"],
                            item["days_to_full"], item["confidence"]))
    return "\n".join(lines)


__all__ = ["forecast", "forecast_all", "list_drives", "load_history",
           "summary_text", "default_history_dir", "points", "GB"]
