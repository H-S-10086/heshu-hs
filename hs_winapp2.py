# -*- coding: utf-8 -*-
"""Winapp2.ini 可选导入器。
许可证提示：经典 winapp2.ini 为 CC BY-NC-SA，维护 fork 为 CC BY-SA。
本工具不随包分发任何 Winapp2 规则，由用户自行下载导入；导入结果仍受 hs_rules 护栏约束。
只支持 FileKey/ExcludeKey/Detect/DetectFile/RECURSE/REMOVESELF；
含 RegKey/未知旗标/无法解析变量的条目一律跳过（宁可漏清理）。"""
import os
import configparser
import hs_rules
import hs_pathguard

# A11：导入规则的命中上限，防止 %LOCALAPPDATA%\*|RECURSE 扫空整个子树
WINAPP2_MAX_MATCHES = 200

_VDIRS = {
    "appdata": "%APPDATA%", "localappdata": "%LOCALAPPDATA%",
    "locallowappdata": "%USERPROFILE%\\AppData\\LocalLow",
    "commonappdata": "%ProgramData%", "programdata": "%ProgramData%",
    "programfiles": "%ProgramFiles%", "programfilesx86": "%ProgramFiles(x86)%",
    "commonprogramfiles": "%CommonProgramFiles%", "windir": "%SystemRoot%",
    "systemdrive": "%SystemDrive%", "userprofile": "%USERPROFILE%",
    "documents": "%USERPROFILE%\\Documents", "pictures": "%USERPROFILE%\\Pictures",
    "music": "%USERPROFILE%\\Music", "video": "%USERPROFILE%\\Videos",
    "downloads": "%USERPROFILE%\\Downloads", "desktop": "%USERPROFILE%\\Desktop",
    "temp": "%TEMP%", "tmp": "%TEMP%",
}


def _map_vars(s):
    def rep(m):
        key = m.group(1).lower()
        return _VDIRS.get(key, "%" + m.group(1) + "%")
    import re
    return re.sub(r"%([^%]+)%", rep, s)


def _root_level_wildcard(path):
    """A11：拒绝根级通配（如 %LOCALAPPDATA%\\* 或 * 作为 FileKey 路径）。"""
    p = _map_vars(path or "").strip()
    if not p or any(ch in p for ch in "*?"):
        return True
    expanded = os.path.expandvars(p)
    if "%" in expanded:
        return True
    n = hs_pathguard.norm(expanded)
    safe, _prot, _exc = hs_pathguard.default_roots()
    return any(n == r for r in safe)


def confirm_removeself(rules, rule_id):
    """A11：REMOVESELF 二次确认 API。

    parse_text 默认把 REMOVESELF 规则降级为 contents 并标记 requires_confirm。
    用户在 UI 明确确认后调用本函数，才把 delete_mode 改为 self。
    返回新的规则列表（不修改传入列表）。
    """
    out = []
    for r in rules or []:
        r = dict(r)
        if r.get("id") == rule_id and r.get("requires_confirm"):
            r["delete_mode"] = "self"
            r["requires_confirm"] = False
            r["note"] = str(r.get("note", "")) + "（用户已确认 REMOVESELF）"
        out.append(r)
    return out


def removeself_rules(rules):
    """返回仍需二次确认的 REMOVESELF 规则 id 列表。"""
    return [r.get("id") for r in (rules or [])
            if r.get("requires_confirm")]


def parse_text(text):
    cp = configparser.RawConfigParser(strict=False)
    cp.optionxform = str
    cp.read_string(text)
    rules, stats = [], {"sections": 0, "imported": 0, "skipped_reg": 0,
                        "skipped_unsupported": 0}
    for sec in cp.sections():
        stats["sections"] += 1
        opts = dict(cp.items(sec))
        low = {k.lower(): v for k, v in opts.items()}
        if any(k.startswith("regkey") for k in low):
            stats["skipped_reg"] += 1
            continue
        detect = []
        ok = True
        for k, v in low.items():
            if k.startswith("detectfile"):
                detect.append(_map_vars(v))
            elif k.startswith("detect"):
                if v.upper().startswith(("HKLM", "HKEY", "HKCU")):
                    ok = False       # 注册表 Detect 无法安全求值 → 跳过
                else:
                    detect.append(_map_vars(v))
        if not ok:
            stats["skipped_reg"] += 1
            continue
        include, exclude, mode = [], [], "contents"
        requires_confirm = False
        bad = False
        for k, v in low.items():
            if k.startswith("filekey"):
                parts = v.split("|")
                path = _map_vars(parts[0].rstrip("\\/"))
                mask = parts[1] if len(parts) > 1 and parts[1] else "*"
                flags = [f.upper() for f in parts[2:]]
                if any(f not in ("RECURSE", "REMOVESELF") for f in flags):
                    bad = True
                    break
                if _root_level_wildcard(path):
                    stats["skipped_root_wildcard"] = (
                        stats.get("skipped_root_wildcard", 0) + 1)
                    bad = True
                    break
                include.append(os.path.join(path, mask))
                if "RECURSE" in flags:
                    include.append(os.path.join(path, "**", mask))
                # A11：REMOVESELF 不再直接删目录本身，降级为 contents 并等待确认
                if "REMOVESELF" in flags and mask in ("*", "*.*"):
                    requires_confirm = True
            elif k.startswith("excludekey"):
                parts = v.split("|")
                kind = parts[0].upper()
                if kind == "REG" or len(parts) < 2:
                    bad = True
                    break
                p = _map_vars(parts[1].rstrip("\\/"))
                m = parts[2] if len(parts) > 2 else "*"
                exclude.append(os.path.join(p, m))
                exclude.append(p)
        if bad or not include:
            stats["skipped_unsupported"] += 1
            continue
        rules.append({"id": "winapp2_" + sec.lower().replace(" ", "_"),
                      "name": "[导入] " + sec, "category": "应用缓存",
                      "detect": detect, "include": include, "exclude": exclude,
                      "risk": "medium", "delete_mode": mode,
                      "max_matches": WINAPP2_MAX_MATCHES,
                      "requires_confirm": requires_confirm,
                      "note": "来自用户导入的 Winapp2 规则，语义未完全验证，请先预览。"})
        stats["imported"] += 1
    return rules, stats


def import_file(path):
    with open(path, "r", encoding="utf-8-sig", errors="ignore") as f:
        return parse_text(f.read())