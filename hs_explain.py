# -*- coding: utf-8 -*-
"""规则解释器：为什么是垃圾 / 删了会怎样 / 谁在用它(推断) / 能不能撤销。"""
import hs_cleancore
_OWNERS = [("wechat", (["WeChat.exe", "Weixin.exe"], "微信")),
           ("xwechat_files", (["Weixin.exe"], "微信4.x")),
           ("tencent files", (["QQ.exe"], "QQ")), ("nt_qq", (["QQ.exe"], "QQ NT")),
           ("chrome", (["chrome.exe"], "Chrome")), ("edge", (["msedge.exe"], "Edge")),
           ("firefox", (["firefox.exe"], "Firefox")), ("code", (["Code.exe"], "VS Code")),
           ("discord", (["Discord.exe"], "Discord")), ("slack", (["slack.exe"], "Slack")),
           ("steam", (["steam.exe"], "Steam")), ("spotify", (["Spotify.exe"], "Spotify")),
           ("explorer", (["explorer.exe"], "资源管理器")),
           ("softwaredistribution", (["svchost.exe"], "Windows Update")),
           ("deliveryoptimization", (["svchost.exe"], "传递优化 DoSvc")),
           ("diagnosis", (["svchost.exe"], "DiagTrack")), ("wer", (["WerFault.exe"], "错误报告"))]
_INFO = {
    "系统垃圾": ("系统/应用运行产生的临时缓存，会按需重建。", "首次打开网页/图片略慢，不影响数据。", "永久删除(默认不可恢复；开启隔离区后可撤销)"),
    "微信专清": ("微信缓存的图片/视频/临时文件，消息库不在范围。", "聊天记录不丢；缓存媒体需重新下载，过期文件可能取不回。", "永久删除(默认不可恢复；开启隔离区后可撤销)"),
    "QQ专清": ("QQ 图片/视频/缓存，nt_db 永不触碰。", "聊天记录不丢；缓存媒体需重新下载。", "永久删除(默认不可恢复；开启隔离区后可撤销)"),
    "隐私清理": ("最近文档、剪贴板历史、图标缓存等痕迹。", "最近打开列表清空；图标缓存重建。", "永久删除"),
    "深度清理": ("休眠/虚拟内存等系统级大文件。", "关闭休眠后失去快速启动；虚拟内存变更需重启。", "可重新开启恢复"),
    "深度回收": ("旧系统备份/组件存储/还原点。", "删 Windows.old 后无法回退；ResetBase 后无法卸载更新。", "不可撤销"),
    "注册表垃圾": ("指向已不存在文件的失效引用。", "不影响软件运行；清理前已自动备份。", "可用 .reg 还原"),
    "软件残留": ("已卸载软件遗留目录或失效记录。", "判断有误可能删掉仍在用的配置或存档。", "目录不可撤销；记录可还原"),
    "系统清理": ("空文件夹/失效快捷方式。", "无实际数据损失。", "不可撤销(本身无内容)"),
    "应用缓存": ("第三方应用的缓存/日志/可重建数据。", "首次使用需重建或重新下载，短暂变慢。", "永久删除(默认不可恢复；开启隔离区后可撤销)"),
}
_RISK = {"系统垃圾": "低", "隐私清理": "低", "系统清理": "低", "应用缓存": "低",
         "微信专清": "中", "QQ专清": "中", "注册表垃圾": "中",
         "软件残留": "高", "深度清理": "高", "深度回收": "高",
         "文件粉碎": "高", "磁盘空间": "低"}
# 主程序勾选逻辑用 low/medium/high；explain_text 仍展示中文。
_RISK_LEVEL = {"低": "low", "中": "medium", "高": "high",
               "low": "low", "medium": "medium", "high": "high",
               "1": "low", "2": "medium", "3": "high"}
_RISK_LABEL = {"low": "低", "medium": "中", "high": "高"}


def risk_level(value):
    """把 中文/英文/数字 风险值归一化为 low/medium/high。"""
    if isinstance(value, int):
        return {1: "low", 2: "medium", 3: "high"}.get(value, "medium")
    return _RISK_LEVEL.get(str(value or "").strip().lower(), "medium")


def risk_of(result):
    """A2：所有 ScanResult 统一风险分级。

    优先取扫描器显式设置的 .risk；没有时按 category 推断；未知类别一律
    按 medium 处理——绝不默认 low，避免深度扫描后"一键全选"误删不可逆项。
    """
    explicit = getattr(result, "risk", None)
    if explicit:
        return risk_level(explicit)
    cat = getattr(result, "category", "") or ""
    if cat in _RISK:
        return risk_level(_RISK[cat])
    return "medium"


def risk_label(result_or_level):
    """得到中文风险标签，参数可以是 ScanResult 或 low/medium/high。"""
    if not isinstance(result_or_level, str):
        result_or_level = risk_of(result_or_level)
    return _RISK_LABEL.get(risk_level(result_or_level), "中")


def annotate(results):
    """原地给每个结果补 .risk（low/medium/high），返回原列表。

    供主程序在扫描完成后调用一次；不需要修改各扫描器模块。
    """
    out = list(results or [])
    for r in out:
        try:
            setattr(r, "risk", risk_of(r))
        except Exception:
            pass
    return out


def owner_hint(result):
    blob = " ".join([str(getattr(result, "path", ""))] +
                    [str(p) for p in (getattr(result, "paths", []) or [])]).lower()
    procs, why = [], []
    for frag, (names, label) in _OWNERS:
        if frag in blob:
            procs.extend(names); why.append(label)
    procs = list(dict.fromkeys(procs))
    running = hs_cleancore.running_processes()
    return procs, "、".join(dict.fromkeys(why)), [p for p in procs if p.lower() in running]


def explain(result):
    cat = getattr(result, "category", "") or "其它"
    why, impact, rollback = _INFO.get(cat, ("由扫描规则判定为可清理。", "影响未明确，请先确认。", "未知"))
    procs, basis, active = owner_hint(result)
    paths = list(getattr(result, "paths", []) or []) or ([result.path] if getattr(result, "path", "") else [])
    return {"category": cat, "source": getattr(result, "source", ""),
            "risk": _RISK_LABEL[risk_of(result)], "risk_level": risk_of(result),
            "why": why, "impact": impact, "rollback": rollback,
            "cleanable": bool(getattr(result, "cleanable", True)),
            "social": bool(getattr(result, "social", False)), "paths": paths,
            "size": getattr(result, "size", 0), "description": getattr(result, "description", ""),
            "owner_candidates": procs, "owner_basis": basis, "owner_running": active,
            "owner_is_guess": True}


def explain_text(result, format_size=None):
    e = explain(result)
    fmt = format_size or (lambda n: "%d B" % n)
    lines = ["【%s】%s" % (e["category"], e["source"]),
             "体积：%s　风险：%s　%s" % (fmt(e["size"]), e["risk"],
                                       "可清理" if e["cleanable"] else "仅提示"),
             "", "▸ 为什么它是垃圾", "  " + e["why"],
             "", "▸ 删了会怎样", "  " + e["impact"],
             "", "▸ 能不能撤销", "  " + e["rollback"]]
    if e["owner_candidates"]:
        lines += ["", "▸ 谁可能在用它（按路径特征推断，非句柄级检测）",
                  "  依据：" + (e["owner_basis"] or "路径特征"),
                  "  候选进程：" + "、".join(e["owner_candidates"])]
        if e["owner_running"]:
            lines.append("  ⚠ 正在运行：" + "、".join(e["owner_running"]) + "，建议先关闭再清理。")
    lines += ["", "▸ 实际路径（共 %d 项）" % len(e["paths"])]
    lines += ["  " + p for p in e["paths"][:8]]
    if len(e["paths"]) > 8:
        lines.append("  … 其余 %d 项略" % (len(e["paths"]) - 8))
    return "\n".join(lines)
