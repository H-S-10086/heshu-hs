# -*- coding: utf-8 -*-
"""断点续传：分片上传会话。协议走现有 HTTP 服务（仍需 token/PIN）：
 POST /api/upload_begin {name,size,sha256?} -> {id,offset}
 POST /api/upload_chunk?id=&offset= body=raw -> {offset}
 POST /api/upload_finish {id,sha256?} -> {name,size,sha256,verified}
 GET  /api/upload_status?id= -> {offset,size,name}
分片落在 保存目录/.hs-partial/<id>.part；断线后重新 begin 同名同大小即续传。"""
import json, os, time, uuid
import hs_cleancore
MAX_PART = 4 * 1024 * 1024 * 1024
GC_AGE = 24 * 3600


class ResumeStore:
    def __init__(self, save_dir):
        self.root = os.path.join(save_dir, ".hs-partial")
        os.makedirs(self.root, exist_ok=True)

    def _meta(self, sid):
        return os.path.join(self.root, "%s.json" % sid)

    def _part(self, sid):
        return os.path.join(self.root, "%s.part" % sid)

    def _read(self, sid):
        if not sid or not all(c in "0123456789abcdef" for c in str(sid)):
            return None
        try:
            with open(self._meta(sid), "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def _write(self, sid, m):
        with open(self._meta(sid), "w", encoding="utf-8") as f:
            json.dump(m, f)

    def begin(self, name, size, sha256=""):
        from hs_netguard import safe_filename_v2, disk_ok
        size = int(size or 0)
        if size <= 0 or size > MAX_PART:
            return None, "文件大小不合法"
        if not disk_ok(os.path.dirname(self.root), need_bytes=size):
            return None, "磁盘剩余空间不足"
        safe = safe_filename_v2(name)
        for n in os.listdir(self.root):
            if n.endswith(".json"):
                m = self._read(n[:-5])
                if m and m.get("name") == safe and int(m.get("size") or 0) == size:
                    p = self._part(m["id"])
                    return {"id": m["id"], "offset": os.path.getsize(p) if os.path.exists(p) else 0}, ""
        sid = uuid.uuid4().hex
        self._write(sid, {"id": sid, "name": safe, "size": size,
                          "sha256": (sha256 or "").lower(), "ts": time.time()})
        open(self._part(sid), "wb").close()
        return {"id": sid, "offset": 0}, ""

    def status(self, sid):
        m = self._read(sid)
        if not m:
            return None
        p = self._part(sid)
        m["offset"] = os.path.getsize(p) if os.path.exists(p) else 0
        return m

    def exists(self, sid):
        """分片会话是否仍存在（供上传配额 GC 使用）"""
        return self._read(sid) is not None

    def append(self, sid, offset, data):
        m = self._read(sid)
        if not m:
            return None, "会话不存在或已过期"
        p = self._part(sid)
        cur = os.path.getsize(p) if os.path.exists(p) else 0
        if int(offset) != cur:
            return {"offset": cur}, "偏移不匹配，请从 %d 继续" % cur
        if cur + len(data) > int(m["size"]):
            return None, "超出声明的文件大小"
        with open(p, "ab") as f:
            f.write(data)
        return {"offset": cur + len(data)}, ""

    def finish(self, sid, sha256=""):
        from hs_netguard import unique_target
        m = self._read(sid)
        if not m:
            return None, "会话不存在或已过期"
        p = self._part(sid)
        size = os.path.getsize(p) if os.path.exists(p) else 0
        if size != int(m["size"]):
            return None, "字节数不完整（%d/%d），请继续上传" % (size, m["size"])
        digest = hs_cleancore.file_sha256(p)
        expect = (sha256 or m.get("sha256") or "").lower()
        if expect and expect != digest.lower():
            for x in (p, self._meta(sid)):
                try:
                    os.remove(x)
                except Exception:
                    pass
            return None, "SHA-256 校验不一致，已丢弃本次上传"
        target = unique_target(os.path.dirname(self.root), m["name"])
        os.replace(p, target)
        try:
            os.remove(self._meta(sid))
        except Exception:
            pass
        return {"name": os.path.basename(target), "path": target, "size": size,
                "sha256": digest, "verified": bool(expect)}, ""

    def gc(self, max_age=GC_AGE):
        now = time.time()
        for n in os.listdir(self.root):
            if n.endswith(".json"):
                sid = n[:-5]
                m = self._read(sid)
                if m and now - float(m.get("ts") or 0) > max_age:
                    for p in (self._part(sid), self._meta(sid)):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
