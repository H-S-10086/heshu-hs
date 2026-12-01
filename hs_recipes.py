# -*- coding: utf-8 -*-
"""清理剧本（recipe）：把多步维护动作串成可预览、可回放的一条命令。

recipe JSON::

    {"id":"dev-space","name":"开发者空间回收","description":"...","risk":"medium",
     "steps":[{"action":"scan","params":{"scope":"developer"}},
              {"action":"clean_category","params":{"category":"开发者清理"}}]}

动作白名单（缺一不可，未知动作一律拒绝执行）::

    scan            只扫描（scanner.ScanEngine / hs_devclean）
    clean_category  按分类清理（cleaner.CleanEngine.clean_results）
    empty_recycle   回收站（cleaner.CleanEngine.empty_recycle_bin_if_older_than）
    registry_backup 注册表导出备份（registry_cleaner.RegistryEngine.backup_registry）
    trim            SSD 重修剪（defrag <d>: /L）
    defrag_check    碎片/介质检查（defrag <d>: /A，只读）

执行只调用上述既有引擎 API，本模块不直接删任何文件。
``run(recipe_id, dry_run=True)`` 默认只预览：不发删除动作、不导出备份、不执行 defrag。
"""

import json
import os
import subprocess

try:
    import hs_atomic
except ImportError:
    hs_atomic = None

ACTIONS = ("scan", "clean_category", "empty_recycle", "registry_backup",
           "trim", "defrag_check")

_ACTION_LABEL = {
    "scan": "扫描",
    "clean_category": "清理分类",
    "empty_recycle": "清空回收站",
    "registry_backup": "备份注册表",
    "trim": "SSD 重修剪",
    "defrag_check": "碎片检查",
}

BUILTIN_RECIPES = [
    {
        "id": "dev_space_reclaim",
        "name": "开发者空间回收",
        "description": "清理 node_modules / __pycache__ / 构建产物与包管理器缓存。"
                       "Docker 与 WSL 磁盘只提示，不动。",
        "risk": "medium",
        "builtin": True,
        "steps": [
            {"action": "scan", "params": {"scope": "developer"}},
            {"action": "clean_category", "params": {"category": "开发者清理"}},
        ],
    },
    {
        "id": "weekend_maintenance",
        "name": "周末系统保养",
        "description": "碎片检查 + 快速扫描 + 系统垃圾清理 + 两周以上回收站 + 注册表备份 + 重修剪。",
        "risk": "medium",
        "builtin": True,
        "steps": [
            {"action": "defrag_check", "params": {"drive": "C"}},
            {"action": "scan", "params": {"scope": "quick"}},
            {"action": "clean_category", "params": {"category": "系统垃圾"}},
            {"action": "empty_recycle", "params": {"min_age_days": 14}},
            {"action": "registry_backup", "params": {"strict": True}},
            {"action": "trim", "params": {"drive": "C"}},
        ],
    },
    {
        "id": "privacy_cleanup",
        "name": "隐私痕迹清理",
        "description": "清理最近文档、剪贴板历史、图标缓存等隐私痕迹，"
                       "并清空 7 天前的回收站。",
        "risk": "medium",
        "builtin": True,
        "steps": [
            {"action": "scan", "params": {"scope": "privacy"}},
            {"action": "clean_category", "params": {"category": "隐私清理"}},
            {"action": "empty_recycle", "params": {"min_age_days": 7}},
        ],
    },
]


def _write_json(path, obj):
    if hs_atomic is not None:
        return hs_atomic.write_json(path, obj)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(obj, ensure_ascii=False, indent=1))
    os.replace(tmp, path)
    return path


def _read_json(path, default=None):
    if hs_atomic is not None:
        return hs_atomic.read_json(path, default)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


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


def default_recipe_dir():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        base = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        local = os.path.join(base, "AppData", "Local")
    return os.path.join(local, "HeShuHS", "recipes")


def validate_recipe(recipe):
    """校验单个 recipe，返回错误列表（空 = 通过）。"""
    errors = []
    if not isinstance(recipe, dict):
        return ["recipe 不是对象"]
    rid = str(recipe.get("id") or "")
    if not rid or len(rid) > 64:
        errors.append("id 缺失或过长")
    if not str(recipe.get("name") or "").strip():
        errors.append("缺少 name")
    if recipe.get("risk", "medium") not in ("low", "medium", "high"):
        errors.append("risk 必须是 low/medium/high")
    steps = recipe.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append("steps 必须是非空数组")
        return errors
    if len(steps) > 32:
        errors.append("步骤数超过 32")
    for index, step in enumerate(steps):
        tag = "步骤#%d" % index
        if not isinstance(step, dict):
            errors.append(tag + " 不是对象")
            continue
        action = str(step.get("action") or "")
        if action not in ACTIONS:
            errors.append(tag + " 动作不在白名单：" + (action or "(空)"))
        params = step.get("params", {})
        if params is not None and not isinstance(params, dict):
            errors.append(tag + " params 必须是对象")
    return errors


def _scan_scope(scope, options):
    """按 scope 调用现有扫描引擎，返回 ScanResult 列表（只读）。"""
    scope = str(scope or "quick").lower()
    if scope in ("developer", "dev"):
        import hs_devclean
        roots = (options or {}).get("roots")
        scanner_obj = hs_devclean.DevCleanScanner(roots=roots)
        return scanner_obj.scan()
    from scanner import ScanEngine
    engine = ScanEngine()
    if scope == "all":
        engine.scan_all()
    elif scope == "deep":
        engine.scan_deep()
    elif scope == "privacy":
        engine.scan_privacy_traces()
    else:
        engine.scan_quick()
    return list(engine.results)


def _filter_category(results, category):
    wanted = str(category or "").strip()
    return [r for r in results if str(getattr(r, "category", "")).strip() == wanted]


class RecipeRunner(object):
    """剧本列表/预览/执行。options 用于测试注入（roots 等）。"""

    def __init__(self, root=None, options=None):
        self.root = os.path.abspath(os.fspath(root or default_recipe_dir()))
        self.options = dict(options or {})
        self._scan_cache = {}

    # ------------------------------------------------------------------
    # 列表
    # ------------------------------------------------------------------

    def list(self):
        out = []
        seen = set()
        for recipe in BUILTIN_RECIPES:
            item = dict(recipe)
            item["steps"] = [dict(s) for s in recipe["steps"]]
            item["source"] = "builtin"
            out.append(item)
            seen.add(item["id"])
        for recipe in self._user_recipes():
            item = dict(recipe)
            item["source"] = "user"
            item["builtin"] = False
            if item["id"] in seen:
                # 用户剧本覆盖同 id 内置剧本
                out = [x for x in out if x["id"] != item["id"]]
            out.append(item)
            seen.add(item["id"])
        return out

    def get(self, recipe_id):
        for recipe in self.list():
            if recipe.get("id") == recipe_id:
                return recipe
        return None

    def _user_recipes(self):
        out = []
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return out
        for name in names:
            if not name.endswith(".json"):
                continue
            data = _read_json(os.path.join(self.root, name))
            if isinstance(data, dict) and not validate_recipe(data):
                out.append(data)
        return out

    def save(self, recipe):
        """安装/覆盖一个用户剧本（仅写本产品数据目录）。"""
        errors = validate_recipe(recipe)
        if errors:
            return {"ok": False, "errors": errors}
        rid = str(recipe["id"])
        path = os.path.join(self.root, rid + ".json")
        _write_json(path, recipe)
        return {"ok": True, "path": path, "id": rid}

    # ------------------------------------------------------------------
    # 预览 / 执行
    # ------------------------------------------------------------------

    def preview(self, recipe_id):
        return self.run(recipe_id, dry_run=True)

    def run(self, recipe_id, dry_run=True):
        recipe = self.get(recipe_id)
        if recipe is None:
            return {"ok": False, "recipe_id": recipe_id, "dry_run": bool(dry_run),
                    "errors": ["未找到剧本：" + str(recipe_id)], "steps": [],
                    "estimated_bytes": 0, "freed_bytes": 0,
                    "text": "未找到剧本：" + str(recipe_id)}
        errors = validate_recipe(recipe)
        if errors:
            return {"ok": False, "recipe_id": recipe_id, "dry_run": bool(dry_run),
                    "errors": errors, "steps": [], "estimated_bytes": 0,
                    "freed_bytes": 0, "text": "剧本校验失败：" + "；".join(errors)}

        self._scan_cache = {}
        dry_run = bool(dry_run)
        steps_out, errors = [], []
        estimated = 0
        freed = 0
        for index, step in enumerate(recipe["steps"]):
            action = str(step.get("action") or "")
            params = dict(step.get("params") or {})
            try:
                result = self._run_step(action, params, dry_run)
            except Exception as exc:              # 单步失败不影响后续步骤
                result = {"action": action, "ok": False, "bytes": 0,
                          "message": "执行失败：%s" % exc}
            result["index"] = index + 1
            result["label"] = _ACTION_LABEL.get(action, action)
            steps_out.append(result)
            if not result.get("ok"):
                errors.append("步骤 %d（%s）：%s" % (index + 1, action,
                                                    result.get("message", "")))
            size = int(result.get("bytes") or 0)
            if action in ("scan", "clean_category", "empty_recycle"):
                estimated += size
            if not dry_run:
                freed += size

        ok = all(item.get("ok") for item in steps_out) if steps_out else False
        if dry_run:
            text = ("预览「%s」：共 %d 步，预计可释放 %s（未执行任何删除）。"
                    % (recipe.get("name"), len(steps_out), _size_text(estimated)))
        else:
            text = ("已执行「%s」：%d 步，实际释放 %s。"
                    % (recipe.get("name"), len(steps_out), _size_text(freed)))
        if errors:
            text += " 有 %d 个步骤未完成。" % len(errors)
        return {
            "ok": ok,
            "recipe_id": recipe.get("id"),
            "name": recipe.get("name"),
            "dry_run": dry_run,
            "steps": steps_out,
            "estimated_bytes": estimated,
            "freed_bytes": freed,
            "errors": errors,
            "text": text,
        }

    # ------------------------------------------------------------------
    # 动作实现
    # ------------------------------------------------------------------

    def _run_step(self, action, params, dry_run):
        if action not in ACTIONS:
            return {"action": action, "ok": False, "bytes": 0,
                    "message": "动作不在白名单，已拒绝"}
        handler = getattr(self, "_act_" + action)
        return handler(params, dry_run)

    def _scope_results(self, scope):
        key = str(scope)
        if key not in self._scan_cache:
            self._scan_cache[key] = _scan_scope(scope, self.options)
        return self._scan_cache[key]

    def _act_scan(self, params, dry_run):
        scope = params.get("scope", "quick")
        results = self._scope_results(scope)
        total = sum(int(getattr(r, "size", 0) or 0) for r in results)
        return {"action": "scan", "ok": True, "bytes": total,
                "items": len(results),
                "message": "扫描 %s：%d 项，%s" % (scope, len(results),
                                                 _size_text(total))}

    def _act_clean_category(self, params, dry_run):
        category = params.get("category")
        scope = params.get("scope")
        if not scope:
            scope = "developer" if str(category) == "开发者清理" else "quick"
        results = _filter_category(self._scope_results(scope), category)
        total = sum(int(getattr(r, "size", 0) or 0) for r in results)
        cleanable = [r for r in results if getattr(r, "cleanable", True)]
        if not results:
            return {"action": "clean_category", "ok": True, "bytes": 0,
                    "message": "分类「%s」没有可清理项" % category}
        if dry_run:
            return {"action": "clean_category", "ok": True, "bytes": total,
                    "items": len(results),
                    "message": "预览：将清理「%s」%d 项，约 %s"
                               % (category, len(cleanable), _size_text(total))}
        from cleaner import CleanEngine
        engine = CleanEngine()
        freed = engine.clean_results(cleanable)
        return {"action": "clean_category", "ok": True, "bytes": freed,
                "items": len(cleanable),
                "message": "已清理「%s」%d 项，释放 %s"
                           % (category, len(cleanable), _size_text(freed))}

    def _act_empty_recycle(self, params, dry_run):
        days = max(0, int(params.get("min_age_days", 7) or 0))
        from cleaner import CleanEngine
        ok, msg, count = CleanEngine().empty_recycle_bin_if_older_than(
            days, dry_run=dry_run)
        # 年龄不够/回收站为空属于安全跳过，不是失败
        return {"action": "empty_recycle", "ok": True, "skipped": not ok,
                "bytes": 0, "items": count, "message": msg}

    def _act_registry_backup(self, params, dry_run):
        strict = bool(params.get("strict", True))
        if dry_run:
            return {"action": "registry_backup", "ok": True, "bytes": 0,
                    "message": "预览：将导出 HKCU 与 HKLM\\SOFTWARE 备份（严格校验）"
                               if strict else "预览：将导出注册表备份"}
        from registry_cleaner import RegistryEngine
        ok, msg = RegistryEngine().backup_registry(strict=strict)
        return {"action": "registry_backup", "ok": bool(ok), "bytes": 0,
                "message": msg}

    def _act_trim(self, params, dry_run):
        drive = str(params.get("drive") or "C").rstrip(":\\").upper()[:1] or "C"
        if os.name != "nt":
            return {"action": "trim", "ok": True, "bytes": 0, "skipped": True,
                    "message": "非 Windows 平台，跳过重修剪"}
        if not os.path.isdir(drive + ":\\"):
            return {"action": "trim", "ok": True, "bytes": 0, "skipped": True,
                    "message": "%s 盘不存在，跳过" % drive}
        if dry_run:
            return {"action": "trim", "ok": True, "bytes": 0,
                    "message": "预览：将对 %s 盘执行重修剪（defrag /L，需管理员）" % drive}
        proc = subprocess.run(["defrag", drive + ":", "/L"],
                              capture_output=True, timeout=600)
        ok = proc.returncode == 0
        return {"action": "trim", "ok": ok, "bytes": 0,
                "message": ("%s 盘重修剪完成" % drive) if ok else
                           ("重修剪未成功（defrag 返回码 %d）" % proc.returncode)}

    def _act_defrag_check(self, params, dry_run):
        drive = str(params.get("drive") or "C").rstrip(":\\").upper()[:1] or "C"
        if os.name != "nt":
            return {"action": "defrag_check", "ok": True, "bytes": 0,
                    "skipped": True, "message": "非 Windows 平台，跳过"}
        if dry_run:
            return {"action": "defrag_check", "ok": True, "bytes": 0,
                    "message": "预览：将分析 %s 盘碎片（只读）" % drive}
        try:
            proc = subprocess.run(["defrag", drive + ":", "/A"],
                                  capture_output=True, timeout=120)
            text = (proc.stdout or b"").decode("gbk", errors="ignore").strip()
            tail = text.splitlines()[-1] if text else ""
            return {"action": "defrag_check", "ok": proc.returncode == 0,
                    "bytes": 0, "message": tail[:180] or "检查完成"}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"action": "defrag_check", "ok": False, "bytes": 0,
                    "message": "检查失败：%s" % exc}


__all__ = ["RecipeRunner", "BUILTIN_RECIPES", "ACTIONS", "validate_recipe",
           "default_recipe_dir"]
