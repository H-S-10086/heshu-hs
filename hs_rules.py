# -*- coding: utf-8 -*-
"""P1 声明式规则引擎。规则只描述"删什么"，护栏决定"能不能删"。
所有匹配结果必须落在 SAFE_ROOTS 内、且不落在 PROTECTED 内，否则进 unsafe 桶。"""
import os
import re
import json
import glob
import fnmatch
import subprocess
import time
from scanner import ScanResult, get_size, format_size
import hs_cleancore
import hs_pathguard

ALLOWED_KEYS = {"id", "name", "category", "detect", "include", "exclude",
                "risk", "requires_close", "admin", "delete_mode", "note",
                "max_matches", "requires_confirm"}
_STR_KEYS = {"id", "name", "category", "risk", "delete_mode", "note"}
_LIST_KEYS = {"detect", "include", "exclude", "requires_close"}
_PROC_CACHE = {"ts": 0, "set": set()}


def _expand(s):
    s = re.sub(r"%([^%]+)%", lambda m: os.environ.get(m.group(1), m.group(0)), s)
    s = os.path.expandvars(s)
    return s


def _norm(p):
    return hs_pathguard.norm(p)


def _roots():
    return hs_pathguard.default_roots()


def _under(p, root):
    return hs_pathguard._under(p, root)


def path_guard(p):
    """(ok, reason)。目标必须严格位于安全根内，且不在保护目录内（白名单例外优先）。

    A1：改用 hs_pathguard 解析 junction / symlink 的最终路径，字符串归一化
    不再作为裁决依据；junction 自身及越界命中都进入 unsafe 桶。
    """
    return hs_pathguard.safe_guard(p, _roots())


def validate_rule(r):
    """P2：规则 JSON 全字段类型校验，返回 (是否合法, 原因)。"""
    if not isinstance(r, dict):
        return False, "规则不是对象"
    unknown = set(r) - ALLOWED_KEYS
    if unknown:
        return False, "未知字段：" + "、".join(sorted(unknown))
    for k in _STR_KEYS:
        if k in r and not isinstance(r[k], str):
            return False, "%s 必须是字符串" % k
    for k in _LIST_KEYS:
        if k in r and (not isinstance(r[k], list) or
                       any(not isinstance(x, str) for x in r[k])):
            return False, "%s 必须是字符串数组" % k
    if "admin" in r and not isinstance(r["admin"], bool):
        return False, "admin 必须是布尔值"
    if "requires_confirm" in r and not isinstance(r["requires_confirm"], bool):
        return False, "requires_confirm 必须是布尔值"
    if "max_matches" in r and (not isinstance(r["max_matches"], int)
                               or isinstance(r["max_matches"], bool)
                               or r["max_matches"] < 1):
        return False, "max_matches 必须是正整数"
    if not str(r.get("id") or "").strip():
        return False, "缺少 id"
    if not isinstance(r.get("include"), list) or not r["include"]:
        return False, "include 必须是非空数组"
    if any(not str(x).strip() for x in r["include"]):
        return False, "include 含空路径"
    if r.get("risk", "low") not in ("low", "medium", "high"):
        return False, "risk 必须是 low/medium/high"
    if r.get("delete_mode", "contents") not in ("contents", "self"):
        return False, "delete_mode 必须是 contents/self"
    return True, ""


def running_processes():
    """Windows 下返回小写进程名集合（5 秒缓存）；其它平台返回空集。"""
    if os.name != "nt":
        return set()
    now = time.time()
    if now - _PROC_CACHE["ts"] < 5:
        return _PROC_CACHE["set"]
    names = set()
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"],
                             capture_output=True, timeout=15).stdout
        text = out.decode("gbk", errors="ignore")
        for line in text.splitlines():
            if line.startswith('"'):
                names.add(line.split('"')[1].lower())
    except Exception:
        pass
    _PROC_CACHE.update(ts=now, set=names)
    return names


def load_rules_with_errors(path):
    """P2：读取规则 JSON，返回 (合法规则列表, [(序号, 原因), ...])。"""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    raw = data if isinstance(data, list) else (
        data.get("rules", []) if isinstance(data, dict) else [])
    rules, errors = [], []
    for i, r in enumerate(raw if isinstance(raw, list) else []):
        ok, why = validate_rule(r)
        if ok:
            rules.append(r)
        else:
            errors.append((i, why))
    return rules, errors


def load_rules(path):
    """保持旧签名：只返回合法规则；错误可用 load_rules_with_errors 查看。"""
    rules, _errors = load_rules_with_errors(path)
    return rules


def _prune_nested(paths):
    """去掉被其它命中目录包含的路径，避免重复统计/重复删除。"""
    norms = sorted({_norm(p): p for p in paths}.items())
    kept = []
    for n, p in norms:
        if not any(_under(n, k) and n != k for k, _ in kept):
            kept.append((n, p))
    return [p for _, p in kept]


def _excluded(path, excludes):
    n = _norm(path)
    for pat in excludes:
        e = _norm(_expand(pat))
        if fnmatch.fnmatch(n, e) or _under(n, e):
            return True
    return False


def scan_rules(rules, progress_cb=None, max_matches=20000):
    results = []
    hs_pathguard.clear_cache()
    for i, r in enumerate(rules):
        if progress_cb:
            progress_cb(int((i + 1) / max(1, len(rules)) * 100),
                        "正在匹配规则 " + r.get("name", r["id"]))
        detect = [_expand(d) for d in r.get("detect", [])]
        if detect and not any(os.path.exists(d) for d in detect):
            continue
        excludes = r.get("exclude", [])
        # A11：winapp2 等导入规则可自带更严格的最大命中数
        rule_cap = r.get("max_matches") or max_matches
        try:
            rule_cap = max(1, int(rule_cap))
        except (TypeError, ValueError):
            rule_cap = max_matches
        hits = []
        for pat in r.get("include", []):
            ep = _expand(pat)
            if "%" in ep:
                continue
            try:
                hits.extend(glob.glob(ep, recursive=True))
            except (OSError, ValueError):
                continue
            if len(hits) > rule_cap:
                break
        hits = hits[:rule_cap]
        hits = [p for p in _prune_nested(hits)
                if os.path.exists(p) and not _excluded(p, excludes)]
        # 双保险：规则只描述意图，path_guard 独立裁决；
        # 越界路径不丢弃，挂到 unsafe 桶，执行时如实进入报告。
        safe_hits, unsafe_hits = [], []
        for p in hits:
            ok, why = path_guard(p)
            if ok:
                safe_hits.append(p)
            else:
                unsafe_hits.append((p, why))
        if not safe_hits and not unsafe_hits:
            continue
        total = sum(get_size(p) for p in safe_hits)
        if total <= 0 and not unsafe_hits:
            continue
        risk = r.get("risk", "low")
        close = r.get("requires_close", [])
        desc = r.get("note", "")
        if risk != "low":
            desc = "【风险:%s】%s" % (risk, desc)
        if close:
            desc += " 清理前请关闭：" + "、".join(close) + "。"
        if r.get("admin"):
            desc += " 【需管理员】"
        if unsafe_hits:
            desc += "；另有 %d 项超出安全范围，已拦截" % len(unsafe_hits)
        if safe_hits:
            path_text = "；".join(safe_hits[:3]) + (
                " 等 %d 项" % len(safe_hits) if len(safe_hits) > 3 else "")
        else:
            path_text = "（%d 项越界，已进 unsafe 桶）" % len(unsafe_hits)
        res = ScanResult(category=r.get("category", "应用缓存"),
                         source=r.get("name", r["id"]),
                         path=path_text,
                         paths=safe_hits, size=total, description=desc.strip())
        res.delete_mode = r.get("delete_mode", "contents")   # 供 cleaner 分派
        res.requires_close = close
        res.rule_id = r["id"]
        res.risk = risk
        res.requires_confirm = bool(r.get("requires_confirm", False))
        res.unsafe = unsafe_hits
        results.append(res)
    return results


def execute(results, progress_cb=None, stop_flag=None):
    """执行规则清理，返回 CleanReport。requires_close 命中时整条规则进 locked 桶。"""
    rep = hs_cleancore.CleanReport()
    procs = running_processes()
    first = next((p for r in results for p in r.paths), None)
    if first:
        rep.disk_before = hs_cleancore.disk_snapshot(first)
    for r in results:
        for p, why in getattr(r, "unsafe", []):
            rep.add_skip("unsafe", p, why)
        close = [c.lower() for c in getattr(r, "requires_close", [])]
        if any(c in procs for c in close):
            for p in r.paths:
                rep.add_skip("locked", p, "需关闭应用：" + "、".join(close))
            continue
        for p in r.paths:
            hs_cleancore.delete_path(p, mode=getattr(r, "delete_mode", "contents"),
                                     report=rep, guard=path_guard, stop_flag=stop_flag)
    if first:
        rep.disk_after = hs_cleancore.disk_snapshot(first)
    return rep.finish()