# -*- coding: utf-8 -*-
"""本地顾问：周报 / 单项解释 / 问答。

默认完全本地（规则匹配 + 本机统计），只有用户在 ``hs_config`` 里显式把
``llm_url`` 指向本机（``127.0.0.1`` / ``localhost`` / ``::1``）时，才用 urllib
调用 Ollama 的 ``/api/generate``（超时 8 秒），失败自动回退规则答案。

隐私边界：发给本地模型的只有聚合数字与问题本身（路径统计、规则命中），
绝不发送文件名列表、文件内容或聊天记录。公网地址一律拒绝，不做任何降级尝试。
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import hs_explain
import hs_forecast
import hs_safety

_LLM_TIMEOUT = 8.0
_NO_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s，。；]*")


# ======================================================================
# 小工具
# ======================================================================

def _size_text(num):
    try:
        from scanner import format_size
        return format_size(int(num or 0))
    except Exception:
        value = float(num or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                return ("%d %s" % (value, unit)) if unit == "B" else (
                    "%.1f %s" % (value, unit))
            value /= 1024.0
        return "0 B"


def _gb(num_bytes):
    return round(float(num_bytes or 0) / (1024.0 ** 3), 2)


def _now_text():
    return time.strftime("%Y-%m-%d %H:%M", time.localtime())


def _state_dir():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        base = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        local = os.path.join(base, "AppData", "Local")
    return os.path.join(local, "HeShuHS")


def _config(config=None):
    if config is not None:
        return config
    try:
        import hs_config
        return hs_config.Config(debounce=0)
    except Exception:
        return None


def _cfg_get(config, key, default=None):
    try:
        if config is None:
            return default
        return config.get(key, default)
    except Exception:
        return default


# ======================================================================
# 周报
# ======================================================================

def _space_section(days, history_dir=None):
    history = hs_forecast.load_history(history_dir)
    if not history:
        return {"available": False, "drives": [],
                "text": "还没有磁盘历史快照；程序每次启动与清理后会自动记录。"}
    drives = []
    for drive in hs_forecast.list_drives(history=history):
        points = hs_forecast.points(history, drive)
        if not points:
            continue
        last = points[-1]
        cutoff = last["dt"].timestamp() - days * 86400
        window = [p for p in points if p["dt"].timestamp() >= cutoff] or points[-2:]
        first = window[0]
        change = _gb(last["free"] - first["free"])
        item = {
            "drive": drive,
            "start_gb": _gb(first["free"]),
            "end_gb": _gb(last["free"]),
            "change_gb": change,
            "capacity_gb": _gb(last["total"]),
            "samples": len(points),
        }
        guess = hs_forecast.forecast(drive=drive, days=days, history=history)
        item["days_to_full"] = guess.get("days_to_full")
        item["confidence"] = guess.get("confidence")
        drives.append(item)
    if not drives:
        return {"available": False, "drives": [], "text": "历史快照里没有可用盘符。"}
    parts = []
    for item in drives:
        if item["change_gb"] > 0.05:
            parts.append("%s 盘近 %d 天释放了 %.1f GB" % (item["drive"], days,
                                                          item["change_gb"]))
        elif item["change_gb"] < -0.05:
            parts.append("%s 盘近 %d 天净减少 %.1f GB" % (item["drive"], days,
                                                          abs(item["change_gb"])))
        else:
            parts.append("%s 盘近 %d 天基本持平" % (item["drive"], days))
    return {"available": True, "drives": drives,
            "text": "；".join(parts) + "。"}


def _batches_section(days):
    cutoff = time.time() - days * 86400
    items = []
    freed = 0
    files = 0
    try:
        for data in hs_safety.Manifest.list_all(limit=200):
            started = float(data.get("started") or 0)
            if started < cutoff:
                continue
            freed += int(data.get("freed") or 0)
            files += len(data.get("deleted") or [])
            items.append({
                "id": data.get("id"),
                "started": started,
                "time": time.strftime("%m-%d %H:%M", time.localtime(started)),
                "freed": int(data.get("freed") or 0),
                "files": len(data.get("deleted") or []),
                "restored": bool(data.get("restored")),
            })
    except Exception:
        items = []
    items.sort(key=lambda x: x["started"], reverse=True)
    text = ("近 %d 天共 %d 个清理批次，释放 %s，涉及 %d 个条目。"
            % (days, len(items), _size_text(freed), files)) if items else (
        "近 %d 天没有清理记录。" % days)
    return {"count": len(items), "freed_bytes": freed, "files": files,
            "items": items[:20], "text": text}


def _duplicates_section(include=False, roots=None):
    cache = os.path.join(_state_dir(), "insights", "duplicates.json")
    data = None
    try:
        with open(cache, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) and include and roots:
        data = _scan_duplicates(roots)
        if data:
            try:
                dirname = os.path.dirname(cache)
                if dirname:
                    os.makedirs(dirname, exist_ok=True)
                tmp = cache + ".tmp"
                with open(tmp, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False)
                os.replace(tmp, cache)
            except OSError:
                pass
    if not isinstance(data, dict):
        return {"status": "not_scanned", "groups": 0, "wasted_bytes": 0,
                "text": "还没有重复文件扫描结果；到「重复文件」页扫描一次后这里会显示。"}
    groups = int(data.get("total_groups") or 0)
    wasted = int(data.get("total_wasted") or 0)
    return {"status": "ok", "groups": groups, "wasted_bytes": wasted,
            "scanned": int(data.get("scanned") or 0),
            "text": "上次重复文件扫描发现 %d 组、可省 %s。"
                    % (groups, _size_text(wasted))}


def _scan_duplicates(roots):
    try:
        from diskmap import DiskMapEngine
        engine = DiskMapEngine()
        data = engine.find_duplicates(list(roots), min_size=1024 * 1024,
                                      max_files=20000)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _startup_section():
    names = []
    try:
        if os.name == "nt":
            import winreg
            targets = [
                (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"),
                (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\RunOnce"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"),
            ]
            for hive, sub in targets:
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        index = 0
                        while True:
                            try:
                                name, value, _kind = winreg.EnumValue(key, index)
                            except OSError:
                                break
                            names.append(str(name))
                            index += 1
                except OSError:
                    continue
    except Exception:
        return {"status": "unavailable", "count": 0, "items": [],
                "text": "当前系统无法读取启动项。"}
    names = sorted(set(names), key=str.lower)
    text = ("注册表 Run 启动项 %d 个：%s" % (len(names), "、".join(names[:8]))
            + (" 等" if len(names) > 8 else "")) if names else "没有注册表 Run 启动项。"
    return {"status": "ok", "count": len(names), "items": names[:40],
            "note": "仅统计注册表 Run/RunOnce，不含服务与计划任务",
            "text": text}


def _suggestions(space, batches, duplicates, startup):
    out = []
    worst = None
    for item in space.get("drives") or []:
        if item.get("change_gb", 0) < 0:
            if worst is None or item["change_gb"] < worst["change_gb"]:
                worst = item
    if worst:
        out.append("%s 盘近周期净减少 %.1f GB，建议先跑「开发者空间回收」剧本，"
                   "再复查趋势。" % (worst["drive"], abs(worst["change_gb"])))
    elif space.get("available"):
        out.append("各盘空间近期平稳，保持每周一次快速扫描即可。")
    else:
        out.append("先让程序运行几天积累磁盘快照，预测与趋势才有依据。")

    if batches.get("count"):
        out.append("近周期已执行 %d 次清理、释放 %s；建议把高频动作固化为"
                   "「周末系统保养」剧本。" % (batches["count"],
                                              _size_text(batches.get("freed_bytes"))))
    else:
        out.append("近周期没有清理记录，建议先做一次快速扫描确认可回收空间。")

    if startup.get("count", 0) >= 8:
        out.append("注册表启动项有 %d 个，建议在「启动项管理」里禁用不常用的，"
                   "缩短开机时间。" % startup["count"])
    elif duplicates.get("status") == "ok" and duplicates.get("wasted_bytes", 0) > 0:
        out.append("重复文件可省 %s，建议到「重复文件」页按大小排序处理。"
                   % _size_text(duplicates["wasted_bytes"]))
    elif duplicates.get("status") != "ok":
        out.append("还没做过重复文件扫描，建议扫描一次用户目录，通常能找回数 GB。")
    else:
        out.append("启动项与重复文件都正常，保持现状即可。")
    return out[:3]


def weekly_report(days=7, config=None, history_dir=None, include_duplicates=False,
                  dup_roots=None):
    """近 N 天周报：空间变化 / 清理批次 / 重复文件 / 启动项 / 3 条建议。"""
    days = max(1, int(days or 7))
    space = _space_section(days, history_dir)
    batches = _batches_section(days)
    duplicates = _duplicates_section(include=include_duplicates, roots=dup_roots)
    startup = _startup_section()
    suggestions = _suggestions(space, batches, duplicates, startup)
    lines = ["近 %d 天空间与维护周报（生成于 %s）" % (days, _now_text()), "",
             "▸ 空间变化", "  " + space["text"], "",
             "▸ 清理批次", "  " + batches["text"], "",
             "▸ 重复文件", "  " + duplicates["text"], "",
             "▸ 启动项", "  " + startup["text"], "",
             "▸ 建议"]
    lines += ["  %d. %s" % (i + 1, text) for i, text in enumerate(suggestions)]
    return {
        "days": days,
        "generated_at": time.time(),
        "generated_text": _now_text(),
        "space": space,
        "batches": batches,
        "duplicates": duplicates,
        "startup": startup,
        "suggestions": suggestions,
        "text": "\n".join(lines),
    }


# ======================================================================
# 单项解释
# ======================================================================

_CATEGORY_HINTS = [
    ("node_modules", "应用缓存"), ("__pycache__", "应用缓存"),
    ("\\temp\\", "系统垃圾"), ("\\tmp\\", "系统垃圾"),
    ("cache", "应用缓存"), ("\\logs\\", "系统垃圾"),
    ("wechat", "微信专清"), ("weixin", "微信专清"), ("\\qq\\", "QQ专清"),
    ("recycle", "系统垃圾"), ("windows.old", "深度回收"),
    ("downloads", "大文件"), ("desktop", "大文件"),
]


def _guess_category(path):
    low = str(path).lower()
    for token, category in _CATEGORY_HINTS:
        if token in low:
            return category
    return "其它"


def _bounded_size(path, max_files=8000):
    """目录体积上限采样，避免对超大目录做全量遍历。"""
    try:
        if os.path.isfile(path):
            return os.path.getsize(path), 1, False
    except OSError:
        return 0, 0, False
    total, count, truncated = 0, 0, False
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                            count += 1
                    except OSError:
                        continue
        except OSError:
            continue
        if count >= max_files:
            truncated = True
            break
    return total, count, truncated


def explain(path):
    """解释某个路径：复用 hs_explain + 真实文件元数据。"""
    raw = str(path or "").strip().strip('"')
    if not raw:
        return {"ok": False, "error": "路径为空", "text": "路径为空。"}
    target = os.path.abspath(os.path.expanduser(raw))
    exists = os.path.exists(target)
    meta = {"path": target, "exists": exists, "is_dir": False,
            "size": 0, "files": 0, "truncated": False,
            "mtime": "", "readonly": False}
    if exists:
        try:
            st = os.stat(target)
            meta["is_dir"] = os.path.isdir(target)
            meta["mtime"] = time.strftime("%Y-%m-%d %H:%M",
                                          time.localtime(st.st_mtime))
            meta["readonly"] = not os.access(target, os.W_OK)
        except OSError:
            pass
        size, files, truncated = _bounded_size(target)
        meta.update({"size": size, "files": files, "truncated": truncated})
    category = _guess_category(target)
    from scanner import ScanResult
    result = ScanResult(category=category,
                        source=os.path.basename(target.rstrip("\\/")) or target,
                        path=target, size=meta["size"],
                        description="按路径特征推断的分类，供解释参考。",
                        paths=[target] if exists else [],
                        cleanable=exists)
    detail = hs_explain.explain(result)
    lines = [detail.get("why", ""), detail.get("impact", ""),
             "风险：%s；%s" % (detail.get("risk"), detail.get("rollback", ""))]
    if not exists:
        lines.insert(0, "路径不存在，可能已被删除或移动。")
    if meta["truncated"]:
        lines.append("体积为采样值（超过 8000 个文件后停止统计）。")
    data = dict(detail)
    data.update(meta)
    data["category_guess"] = category
    data["ok"] = True
    data["text"] = ("%s\n\n体积：%s%s　文件数：%d　修改时间：%s\n%s"
                    % ("；".join(lines), _size_text(meta["size"]),
                       "（采样）" if meta["truncated"] else "",
                       meta["files"], meta["mtime"] or "未知",
                       hs_explain.explain_text(result, _size_text)))
    return data


# ======================================================================
# 问答（规则优先，可选本地 Ollama）
# ======================================================================

_INTENTS = [
    ("forecast", ("还能撑", "撑多久", "写满", "预测", "趋势", "forecast")),
    ("space", ("空间", "磁盘", "c盘", "占用", "剩余", "满了")),
    ("clean", ("清理", "垃圾", "释放", "回收")),
    ("startup", ("启动", "开机", "自启")),
    ("duplicate", ("重复", "duplicate")),
    ("rules", ("规则", "规则包", "市场", "签名")),
    ("privacy", ("隐私", "痕迹", "剪贴板")),
    ("report", ("周报", "报告", "总结")),
]


def _match_intent(question):
    low = str(question or "").lower()
    for intent, words in _INTENTS:
        for word in words:
            if word in low:
                return intent
    return "help"


def _local_stats(history_dir=None):
    """只产出数字统计，不含路径/文件名，供规则答案与 LLM 共用。"""
    report = weekly_report(days=7, history_dir=history_dir)
    stats = {
        "space": {d["drive"]: d for d in report["space"].get("drives") or []},
        "batches": {"count": report["batches"]["count"],
                    "freed_mb": round(report["batches"]["freed_bytes"] / 1048576.0, 1)},
        "duplicates": {"status": report["duplicates"]["status"],
                       "groups": report["duplicates"]["groups"],
                       "wasted_mb": round(report["duplicates"]["wasted_bytes"] / 1048576.0, 1)},
        "startup": {"count": report["startup"]["count"]},
    }
    return report, stats


def _rule_answer(intent, question, report, stats):
    space_text = report["space"]["text"]
    if intent == "forecast":
        items = []
        for drive, item in stats["space"].items():
            if item.get("days_to_full") is None:
                items.append("%s 盘趋势平稳或正在释放（剩余 %.1f GB）"
                             % (drive, item["end_gb"]))
            else:
                items.append("%s 盘约 %.0f 天后写满（每天 %+.2f GB，置信度 %s）"
                             % (drive, item["days_to_full"],
                                item.get("change_gb", 0) / 7.0,
                                item.get("confidence", "low")))
        answer = ("按本机历史快照：" + ("；".join(items) if items else
                                        "样本不足，先积累几天数据。"))
    elif intent == "space":
        answer = space_text + " 想更精确的写满时间，可看「空间洞察」里的预测卡片。"
    elif intent == "clean":
        answer = ("近 7 天已清理 %d 个批次、释放 %d MB。可回收项集中在系统/应用缓存、"
                  "开发者目录与回收站；建议先跑「快速扫描」预览，再决定执行。"
                  % (stats["batches"]["count"], stats["batches"]["freed_mb"]))
    elif intent == "startup":
        answer = ("注册表 Run 启动项 %d 个。关闭不常用项能缩短开机时间，"
                  "操作前建议先备份。" % stats["startup"]["count"])
    elif intent == "duplicate":
        if stats["duplicates"]["status"] == "ok":
            answer = ("上次扫描发现 %d 组重复文件，可省 %d MB。"
                      % (stats["duplicates"]["groups"],
                         stats["duplicates"]["wasted_mb"]))
        else:
            answer = "还没做过重复文件扫描；到「重复文件」页扫描一次，通常能找回数 GB。"
    elif intent == "rules":
        answer = ("规则市场支持导入带 Ed25519 签名的规则包：安装前会做静态分析"
                  "（拒绝根级通配、盘符根、.. 越级、REMOVESELF 等）和只读 dry-run，"
                  "并保留上一版供回滚。")
    elif intent == "privacy":
        answer = ("隐私痕迹包括最近文档、剪贴板历史与图标缓存；可用「隐私痕迹清理」"
                  "剧本预览后执行，清理前会显示每一步的影响。")
    elif intent == "report":
        answer = report["text"]
    else:
        answer = ("我可以回答空间趋势、清理记录、重复文件、启动项、规则市场等问题。"
                  "例如：\"C 盘还能撑多久\"、\"最近清理释放了多少\"。")
    return answer


def _is_local_url(url):
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _sanitize(text, limit=600):
    text = str(text or "")
    text = _NO_PATH_RE.sub("<path>", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", text)
    return text[:limit]


def _ask_ollama(base_url, question, stats, model="llama3"):
    """只把聚合统计与问题发给本机模型；失败返回 (None, 错误)。"""
    prompt = ("你是本机磁盘清理工具的顾问。只能基于下面的统计数据回答，"
              "不要编造不存在的文件或路径。回答用简体中文，三句话以内。\n"
              "统计：%s\n问题：%s\n" % (_sanitize(json.dumps(stats, ensure_ascii=False), 400),
                                        _sanitize(question, 300)))
    url = base_url.rstrip("/") + "/api/generate"
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False},
                         ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=payload,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_LLM_TIMEOUT) as response:
            raw = response.read(65536)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        answer = str(data.get("response") or "").strip()
        if not answer:
            return None, "本地模型返回空内容"
        return answer, ""
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError,
            TimeoutError) as exc:
        return None, "本地模型不可用：%s" % exc


def ask(question, context=None, config=None):
    """问答入口；默认规则匹配，配置了本机 llm_url 时才尝试 Ollama。"""
    question = str(question or "").strip()
    if not question:
        return {"ok": False, "answer": "请先输入问题。", "source": "rules",
                "intent": "help", "text": "请先输入问题。", "llm": {"used": False}}
    ctx = dict(context or {})
    history_dir = ctx.get("history_dir")
    report, stats = _local_stats(history_dir=history_dir)
    intent = _match_intent(question)
    answer = _rule_answer(intent, question, report, stats)

    llm = {"used": False, "error": "", "url": ""}
    cfg = _config(config)
    url = str(_cfg_get(cfg, "llm_url", "") or "").strip()
    if url:
        if not _is_local_url(url):
            llm["error"] = "llm_url 不是本机地址，已拒绝外发"
        else:
            text, error = _ask_ollama(url, question, stats,
                                      model=str(ctx.get("model") or "llama3"))
            if text:
                answer = text
                llm.update({"used": True, "error": "", "url": url})
            else:
                llm["error"] = error
    return {
        "ok": True,
        "question": question,
        "intent": intent,
        "answer": answer,
        "source": "ollama" if llm["used"] else "rules",
        "llm": llm,
        "stats": stats,
        "text": answer,
    }


__all__ = ["weekly_report", "explain", "ask"]
