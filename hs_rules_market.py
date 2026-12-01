# -*- coding: utf-8 -*-
"""规则市场：签名校验 -> 静态分析 -> dry-run -> 落盘 -> 启用/回滚。

数据布局（全部在本机 ``%LOCALAPPDATA%\\HeShuHS\\rules``）::

    rules/
      state.json                 # {"schema":1,"packs":{id:{enabled,active,...}}}
      <pack_id>/<version>.json   # 每个版本一个文件，旧版本保留供回滚

规则包格式::

    {"schema":1,"id":"dev-space","name":"开发者空间回收","version":"1.0.0",
     "publisher":"hs-test","rules":[...],"signature":"<128 hex>",
     "remove_self":false}

``signature`` 覆盖"去掉 signature 后的 canonical JSON"：UTF-8、
``sort_keys=True``、分隔符无空格、``ensure_ascii=False``。签名算法 Ed25519
（见 ``hs_ed25519``）。

安装顺序固定为：结构校验 -> 签名校验 -> 静态分析 -> dry-run -> 原子写盘。
任何一步失败都不落盘、不改动已安装版本。

主控接入：``RuleMarket().active_rules()`` 返回已启用规则，可直接交给
``hs_rules.scan_rules`` / ``hs_rules.execute``。
"""

import hashlib
import json
import os
import re
import shutil
import time

try:
    import hs_atomic
except ImportError:            # 极端裁剪环境下回退到普通写
    hs_atomic = None

import hs_ed25519
import hs_rules

SCHEMA = 1
MAX_RULES = 500
MAX_RULE_MATCHES = 500
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_VER_RE = re.compile(r"^[0-9]+(\.[0-9]+){0,3}([-+][A-Za-z0-9.]+)?$")
_RESERVED_IDS = {"state", "state.json", "packs", "tmp"}


def _write_json(path, obj):
    """优先原子写；hs_atomic 缺失时退化为普通写（不产生半截 JSON 的保证会变弱）。"""
    if hs_atomic is not None:
        return hs_atomic.write_json(path, obj)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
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


def _ensure_dir(path):
    if hs_atomic is not None:
        return hs_atomic.ensure_dir(path)
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except OSError:
        return False


def default_root():
    """规则数据目录；每次调用重读环境，便于测试隔离。"""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        base = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        local = os.path.join(base, "AppData", "Local")
    return os.path.join(local, "HeShuHS", "rules")


def default_publishers_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "rules", "trusted_publishers.json")


def canonical_bytes(pack):
    """去 signature 的 canonical JSON 字节（签名/验签都用这一份）。"""
    body = {k: v for k, v in pack.items() if k != "signature"}
    text = json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return text.encode("utf-8")


def _version_key(version):
    """1.10.0 > 1.9.2；非数字版本排在后面。"""
    text = str(version or "")
    main, _, tail = text.partition("-")
    parts = []
    for chunk in main.split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    while len(parts) < 4:
        parts.append(0)
    return (tuple(parts[:4]), 0 if tail else 1, tail)


def _self_dirs():
    """产品自身目录：命中这些路径的规则视为 REMOVESELF。"""
    here = os.path.dirname(os.path.abspath(__file__))
    out = {os.path.normcase(os.path.abspath(here))}
    state = os.path.dirname(default_root())
    out.add(os.path.normcase(os.path.abspath(state)))
    return out


def _expand(pattern):
    """只展开环境变量，不解析通配符；用于静态分析。"""
    try:
        return os.path.expandvars(str(pattern))
    except Exception:
        return str(pattern)


def _first_segment(pattern):
    text = _expand(pattern).replace("/", "\\")
    drive, rest = os.path.splitdrive(text)
    rest = rest.lstrip("\\")
    if not rest:
        return "", True
    return rest.split("\\")[0], False


class RuleMarket(object):
    """规则包安装/启停/回滚；所有写盘走 hs_atomic。"""

    def __init__(self, root=None, publishers_path=None):
        self.root = os.path.abspath(os.fspath(root or default_root()))
        self.publishers_path = publishers_path or default_publishers_path()
        self._state_path = os.path.join(self.root, "state.json")

    # ------------------------------------------------------------------
    # 发布者公钥
    # ------------------------------------------------------------------

    def publishers(self):
        data = _read_json(self.publishers_path, {}) or {}
        out = {}
        items = data.get("publishers") if isinstance(data, dict) else None
        for item in items or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or "").strip()
            key = str(item.get("key") or "").strip().lower()
            if pid and re.match(r"^[0-9a-f]{64}$", key):
                out[pid] = key
        return out

    def publisher_key(self, publisher):
        return self.publishers().get(str(publisher or "").strip())

    # ------------------------------------------------------------------
    # 校验
    # ------------------------------------------------------------------

    def validate(self, pack):
        """静态分析，返回错误列表（空 = 通过）。"""
        errors = []
        if not isinstance(pack, dict):
            return ["规则包不是 JSON 对象"]
        unknown = set(pack) - {"schema", "id", "name", "version", "publisher",
                               "rules", "signature", "remove_self", "note",
                               "homepage", "created"}
        if unknown:
            errors.append("未知字段：" + "、".join(sorted(unknown)))
        if pack.get("schema") not in (1, None):
            errors.append("schema 只支持 1")
        pid = str(pack.get("id") or "")
        if not _ID_RE.match(pid):
            errors.append("id 必须是 1-64 位字母/数字/._-")
        if pid.lower() in _RESERVED_IDS:
            errors.append("id 使用了保留名：" + pid)
        if not str(pack.get("name") or "").strip():
            errors.append("缺少 name")
        version = str(pack.get("version") or "")
        if not _VER_RE.match(version):
            errors.append("version 必须是数字版本，如 1.0.0")
        if not str(pack.get("publisher") or "").strip():
            errors.append("缺少 publisher")

        rules = pack.get("rules")
        if not isinstance(rules, list) or not rules:
            errors.append("rules 必须是非空数组")
            return errors
        if len(rules) > MAX_RULES:
            errors.append("规则总数 %d 超过上限 %d" % (len(rules), MAX_RULES))

        self_dirs = _self_dirs()
        seen_ids = set()
        for index, rule in enumerate(rules):
            tag = "规则#%d" % index
            if not isinstance(rule, dict):
                errors.append(tag + " 不是对象")
                continue
            rid = str(rule.get("id") or "")
            if rid:
                tag = "规则 %s" % rid
                if rid in seen_ids:
                    errors.append(tag + " id 重复")
                seen_ids.add(rid)
            ok, why = hs_rules.validate_rule(rule)
            if not ok:
                errors.append(tag + "：" + why)
                continue
            cap = rule.get("max_matches")
            if cap is not None:
                try:
                    cap_int = int(cap)
                except (TypeError, ValueError):
                    cap_int = 0
                if cap_int > MAX_RULE_MATCHES:
                    errors.append(tag + "：max_matches=%s 超过上限 %d"
                                  % (cap, MAX_RULE_MATCHES))
            for field in ("include", "exclude", "detect"):
                for pattern in rule.get(field) or []:
                    errors.extend(self._check_pattern(tag, field, pattern, pack))
            for pattern in rule.get("include") or []:
                low = os.path.normcase(_expand(pattern))
                for base in self_dirs:
                    if low.startswith(base) and not pack.get("remove_self"):
                        errors.append(tag + "：命中产品自身目录但未声明 remove_self"
                                      f"（REMOVESELF: {pattern}）")
                        break
        return errors

    def _check_pattern(self, tag, field, pattern, pack):
        errors = []
        text = str(pattern or "")
        if not text.strip():
            errors.append(tag + "：" + field + " 含空路径")
            return errors
        norm = text.replace("/", "\\")
        if ".." in re.split(r"[\\/]+", norm):
            errors.append(tag + "：%s 含 .. 越级路径（%s）" % (field, text))
        drive, rest = os.path.splitdrive(_expand(norm))
        rest_body = rest.strip("\\")
        if drive and not rest_body:
            errors.append(tag + "：%s 指向盘符根（%s）" % (field, text))
        head, empty = _first_segment(text)
        if not empty and re.match(r"^[*?]+$", head):
            errors.append(tag + "：%s 根级通配（%s）" % (field, text))
        if re.match(r"^(\*\*|[*?])[\*\?]*$", norm.strip("\\")):
            errors.append(tag + "：%s 根级通配（%s）" % (field, text))
        return errors

    def signature_ok(self, pack, publisher_key=None):
        key_hex = publisher_key or self.publisher_key(pack.get("publisher"))
        if not key_hex:
            return False, "未找到发布者公钥：" + str(pack.get("publisher") or "")
        try:
            key = bytes.fromhex(str(key_hex))
        except ValueError:
            return False, "发布者公钥格式错误"
        sig_hex = str(pack.get("signature") or "")
        try:
            sig = bytes.fromhex(sig_hex)
        except ValueError:
            return False, "签名不是十六进制"
        if len(sig) != hs_ed25519.SIGNATURE_LEN:
            return False, "签名长度必须是 64 字节"
        if not hs_ed25519.verify(key, canonical_bytes(pack), sig):
            return False, "签名校验失败"
        return True, ""

    # ------------------------------------------------------------------
    # dry-run
    # ------------------------------------------------------------------

    def dry_run(self, pack, limit=200):
        """只读预演：用 hs_rules.scan_rules 统计命中/体积/unsafe，不删除。"""
        if isinstance(pack, (str, bytes, bytearray)):
            try:
                pack = self._load_pack(pack)
            except ValueError as exc:
                return {"ok": False, "errors": [str(exc)], "rules": 0,
                        "hits": 0, "bytes": 0, "unsafe": 0, "items": [],
                        "text": "dry-run 失败：" + str(exc)}
        rules = [r for r in (pack.get("rules") if isinstance(pack, dict) else [])
                 if isinstance(r, dict)]
        cap = max(1, int(limit or 200))
        start = time.time()
        try:
            results = hs_rules.scan_rules(rules, max_matches=cap)
        except Exception as exc:
            return {"ok": False, "errors": ["dry-run 异常：%s" % exc], "rules": len(rules),
                    "hits": 0, "bytes": 0, "unsafe": 0, "items": [],
                    "text": "dry-run 失败：%s" % exc}
        hits = sum(len(r.paths) for r in results)
        unsafe = sum(len(getattr(r, "unsafe", []) or []) for r in results)
        total = sum(int(getattr(r, "size", 0) or 0) for r in results)
        items = [{
            "rule_id": getattr(r, "rule_id", ""),
            "source": r.source,
            "category": r.category,
            "hits": len(r.paths),
            "unsafe": len(getattr(r, "unsafe", []) or []),
            "bytes": int(getattr(r, "size", 0) or 0),
            "risk": getattr(r, "risk", "low"),
        } for r in results][:cap]
        return {
            "ok": True,
            "errors": [],
            "rules": len(rules),
            "matched_rules": len(results),
            "hits": hits,
            "bytes": total,
            "unsafe": unsafe,
            "items": items,
            "seconds": round(time.time() - start, 2),
            "text": "预演：%d 条规则命中 %d 项（%s），%d 项越界被护栏拦截；未删除任何文件"
                    % (len(results), hits, _size_text(total), unsafe),
        }

    # ------------------------------------------------------------------
    # 安装 / 列表 / 启停 / 回滚 / 删除
    # ------------------------------------------------------------------

    def install_pack(self, path_or_bytes, publisher_key=None):
        """安装规则包。成功返回 ok=True 与落盘路径；失败不落盘。"""
        try:
            pack = self._load_pack(path_or_bytes)
        except ValueError as exc:
            return {"ok": False, "errors": [str(exc)]}

        errors = self.validate(pack)
        if errors:
            return {"ok": False, "errors": errors, "pack_id": pack.get("id")}

        good, why = self.signature_ok(pack, publisher_key)
        if not good:
            return {"ok": False, "errors": [why], "pack_id": pack.get("id")}

        preview = self.dry_run(pack)
        if not preview.get("ok"):
            return {"ok": False, "errors": preview.get("errors") or ["dry-run 失败"],
                    "pack_id": pack.get("id")}

        pid = pack["id"]
        version = pack["version"]
        target_dir = os.path.join(self.root, pid)
        if not _ensure_dir(target_dir):
            return {"ok": False, "errors": ["无法创建目录：" + target_dir],
                    "pack_id": pid}
        target = os.path.join(target_dir, version + ".json")
        body = dict(pack)
        body["installed_at"] = time.time()
        body["_source_hash"] = _sha256(canonical_bytes(pack))
        try:
            _write_json(target, body)
        except OSError as exc:
            return {"ok": False, "errors": ["写入失败：%s" % exc], "pack_id": pid}

        state = self._load_state()
        entry = state["packs"].get(pid) or {"enabled": True, "active": version,
                                            "installed": [], "publisher": pack.get("publisher")}
        installed = [v for v in entry.get("installed", []) if v != version]
        installed.append(version)
        entry.update({
            "enabled": True,
            "active": version,
            "installed": sorted(installed, key=_version_key),
            "publisher": pack.get("publisher"),
            "name": pack.get("name"),
            "updated_at": time.time(),
        })
        entry.setdefault("installed_at", time.time())
        state["packs"][pid] = entry
        try:
            _write_json(self._state_path, state)
        except OSError as exc:
            return {"ok": False, "errors": ["状态写入失败：%s" % exc], "pack_id": pid}

        return {"ok": True, "errors": [], "pack_id": pid, "version": version,
                "path": target, "rules": len(pack["rules"]),
                "enabled": True, "dry_run": preview,
                "replaced": len(entry["installed"]) > 1}

    def list_packs(self):
        """列出全部已安装规则包（按名称排序）。"""
        state = self._load_state()
        out = []
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return out
        for name in names:
            if name in ("state.json", "tmp") or name.startswith("."):
                continue
            pack_dir = os.path.join(self.root, name)
            if not os.path.isdir(pack_dir):
                continue
            versions = []
            for fn in os.listdir(pack_dir):
                if fn.endswith(".json"):
                    versions.append(fn[:-5])
            if not versions:
                continue
            versions.sort(key=_version_key)
            entry = state["packs"].get(name) or {}
            active = entry.get("active")
            if active not in versions:
                active = versions[-1]
            pack = self._read_version(name, active) or {}
            out.append({
                "id": name,
                "name": pack.get("name") or entry.get("name") or name,
                "publisher": pack.get("publisher") or entry.get("publisher") or "",
                "version": active,
                "latest": versions[-1],
                "versions": versions,
                "enabled": bool(entry.get("enabled", True)),
                "rules": len(pack.get("rules") or []),
                "can_rollback": len(versions) > 1 and versions.index(active) > 0,
                "installed_at": entry.get("installed_at") or 0,
            })
        out.sort(key=lambda x: (x["name"] or x["id"]).lower())
        return out

    def enable(self, pack_id, enabled=True):
        state = self._load_state()
        entry = state["packs"].get(pack_id)
        if entry is None:
            return {"ok": False, "errors": ["未安装的规则包：" + str(pack_id)]}
        entry["enabled"] = bool(enabled)
        entry["updated_at"] = time.time()
        _write_json(self._state_path, state)
        return {"ok": True, "pack_id": pack_id, "enabled": bool(enabled)}

    def rollback(self, pack_id):
        """切换到上一个版本；没有上一版时返回失败。"""
        state = self._load_state()
        entry = state["packs"].get(pack_id) or {}
        versions = self._versions(pack_id)
        active = entry.get("active") if entry.get("active") in versions else (
            versions[-1] if versions else None)
        if not active or len(versions) < 2:
            return {"ok": False, "errors": ["没有可回滚的历史版本"]}
        index = versions.index(active)
        if index == 0:
            return {"ok": False, "errors": ["已是最早版本，无法回滚"]}
        target = versions[index - 1]
        entry.update({"active": target, "updated_at": time.time()})
        entry.setdefault("installed", versions)
        state["packs"].setdefault(pack_id, {}).update(entry)
        _write_json(self._state_path, state)
        return {"ok": True, "pack_id": pack_id, "version": target,
                "previous": active}

    def remove(self, pack_id):
        """删除规则包目录与状态（只动本产品数据目录）。"""
        if not _ID_RE.match(str(pack_id or "")):
            return {"ok": False, "errors": ["非法规则包 id"]}
        pack_dir = os.path.join(self.root, pack_id)
        if os.path.abspath(pack_dir) == os.path.abspath(self.root):
            return {"ok": False, "errors": ["拒绝删除规则根目录"]}
        removed = False
        if os.path.isdir(pack_dir):
            try:
                shutil.rmtree(pack_dir)
                removed = True
            except OSError as exc:
                return {"ok": False, "errors": ["删除失败：%s" % exc]}
        state = self._load_state()
        state["packs"].pop(pack_id, None)
        _write_json(self._state_path, state)
        return {"ok": removed, "pack_id": pack_id,
                "errors": [] if removed else ["规则包不存在"]}

    def get_pack(self, pack_id, version=None):
        """读取已安装版本内容（version 为空取当前启用版本）。"""
        versions = self._versions(pack_id)
        if not versions:
            return None
        state = self._load_state()
        active = (state["packs"].get(pack_id) or {}).get("active")
        target = version or (active if active in versions else versions[-1])
        return self._read_version(pack_id, target)

    def active_rules(self):
        """返回所有已启用规则包的规则（附带来源标注），供 hs_rules 使用。"""
        rules = []
        for pack in self.list_packs():
            if not pack.get("enabled"):
                continue
            data = self._read_version(pack["id"], pack["version"])
            for rule in (data or {}).get("rules") or []:
                if isinstance(rule, dict):
                    rules.append(dict(rule))
        return rules

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _load_pack(self, path_or_bytes):
        if isinstance(path_or_bytes, dict):
            return dict(path_or_bytes)
        if isinstance(path_or_bytes, (bytes, bytearray)):
            raw = bytes(path_or_bytes)
        else:
            path = os.fspath(path_or_bytes)
            if not os.path.isfile(path):
                raise ValueError("规则包文件不存在：" + str(path))
            if os.path.getsize(path) > 8 * 1024 * 1024:
                raise ValueError("规则包超过 8 MB，拒绝加载")
            with open(path, "rb") as handle:
                raw = handle.read()
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("规则包超过 8 MB，拒绝加载")
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("规则包不是合法 JSON：%s" % exc)
        if not isinstance(data, dict):
            raise ValueError("规则包根节点必须是对象")
        return data

    def _load_state(self):
        data = _read_json(self._state_path, {}) or {}
        packs = data.get("packs") if isinstance(data, dict) else None
        if not isinstance(packs, dict):
            packs = {}
        return {"schema": SCHEMA, "packs": packs}

    def _versions(self, pack_id):
        pack_dir = os.path.join(self.root, str(pack_id))
        out = []
        try:
            for fn in os.listdir(pack_dir):
                if fn.endswith(".json") and _VER_RE.match(fn[:-5]):
                    out.append(fn[:-5])
        except OSError:
            return []
        out.sort(key=_version_key)
        return out

    def _read_version(self, pack_id, version):
        path = os.path.join(self.root, pack_id, str(version) + ".json")
        data = _read_json(path, None)
        return data if isinstance(data, dict) else None


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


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


__all__ = ["RuleMarket", "canonical_bytes", "default_root",
           "default_publishers_path", "SCHEMA", "MAX_RULES", "MAX_RULE_MATCHES"]
