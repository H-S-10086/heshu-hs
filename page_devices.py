# -*- coding: utf-8 -*-
"""设备信任页（page_devices）：已配对手机的一览、权限编辑与吊销。

页面只通过 ``hs_trust.TrustStore`` 读写 trust.json，不碰协议层：
* 新设备绑定由 ``on_new_device`` 回调触发，页面在原回调之后追加提示，
  不会覆盖主控已装好的通知逻辑。
* 吊销是不可逆的（重新配对才能恢复），因此二次确认。
* 无设备时显示空态说明，而不是一张空表。

主控接入（main.py / app_constants.py）
-------------------------------------
    NAV_GROUPS 增加 ("📱  设备信任", "page:page_devices")
    可选：启动时 app.trust_store = hs_trust.TrustStore(on_new_device=...)
          页面会复用同一条 store，并把提示串在已有回调之后。
"""

import tkinter as tk

import hs_trust
from page_base import PageBase

_COLUMNS = ("name", "device", "ip", "last_seen", "permissions", "status")
_HEADINGS = ("设备名称", "设备 ID", "IP 地址", "最后在线", "权限", "状态")
_WIDTHS = (170, 130, 140, 165, 250, 80)

_PERMISSION_LABELS = (("files", "文件传输"), ("clipboard", "剪贴板"),
                      ("notifications", "通知同步"), ("mic", "麦克风"),
                      ("remote", "远程控制"))


def _perm_text(permissions):
    permissions = permissions or {}
    labels = [label for key, label in _PERMISSION_LABELS if permissions.get(key)]
    return " ".join(labels) if labels else "无"


class DevicesPage(PageBase):
    """设备信任页控制器。"""

    def __init__(self, app, parent, store=None):
        PageBase.__init__(self, app, parent)
        if store is not None:
            self.store = store
            self._hook_store(store)
        else:
            self.store = self._resolve_store()
        self.devices = []
        self._busy = False
        self._store_prev_cb = None
        self._store_relay = None

    # ==================== store 复用与事件 ====================

    def _resolve_store(self):
        store = getattr(self.app, "trust_store", None)
        if store is None:
            try:
                store = hs_trust.TrustStore()
            except Exception:
                return None
            try:
                if not hasattr(self.app, "trust_store"):
                    self.app.trust_store = store
            except Exception:
                pass
        self._hook_store(store)
        return store

    def _hook_store(self, store):
        """把新设备提示串到已有回调之后；同一 store 只挂一次。"""
        if store is None or not hasattr(store, "on_new_device"):
            return
        prev = getattr(store, "on_new_device", None)
        if getattr(prev, "_hs_devices_page", None) is self:
            return
        self._store_prev_cb = prev
        page = self

        def relay(record):
            if prev is not None:
                try:
                    prev(record)
                except Exception:
                    pass
            page._on_new_device(record)

        relay._hs_devices_page = self
        self._store_relay = relay
        try:
            store.on_new_device = relay
        except Exception:
            pass

    def _detach_store(self):
        store = self.store
        relay = self._store_relay
        if store is not None and relay is not None:
            if getattr(store, "on_new_device", None) is relay:
                try:
                    store.on_new_device = self._store_prev_cb
                except Exception:
                    pass
        self._store_relay = None
        self._store_prev_cb = None

    def _on_new_device(self, record):
        if not self.is_alive():
            return
        try:
            self.after(0, lambda: self._notify_new_device(record))
        except Exception:
            pass

    def _notify_new_device(self, record):
        if not self.is_alive():
            return
        record = record or {}
        name = record.get("name") or "新设备"
        self._set_status("新设备已加入信任列表：%s" % name)
        self._info("发现新设备",
                   "「%s」首次通过配对，已按默认权限加入信任列表。\n"
                   "设备 ID：%s\n"
                   "如非本人操作，请立即在设备列表中吊销它。"
                   % (name, str(record.get("device_id") or "")[:12]))
        self.refresh()

    # ==================== 界面 ====================

    def build(self):
        app, parent, th = self.app, self.parent, self.TH
        app.section_title(
            parent, "设备信任",
            "这里列出所有配对过这台电脑的手机。设备 ID 只保存 SHA-256 摘要，"
            "令牌只保存前缀；首次配对按默认权限放行，之后可逐项收紧。")

        bar_card = app.card(parent, pady=(0, 8))
        bar = tk.Frame(bar_card, bg=th.CARD_BG)
        bar.pack(fill=tk.X, padx=16, pady=10)

        self.btn_refresh = app.button(bar, "🔄 刷新", self.refresh, kind="ghost")
        self.btn_refresh.pack(side=tk.LEFT)
        self.btn_revoke = app.button(bar, "⛔ 吊销选中", self.revoke_selected,
                                     kind="danger")
        self.btn_revoke.pack(side=tk.LEFT, padx=6)
        self.btn_permissions = app.button(bar, "🔐 编辑权限", self.edit_permissions,
                                          kind="primary")
        self.btn_permissions.pack(side=tk.LEFT)
        self.btn_revoke_all = app.button(bar, "全部吊销", self.revoke_all_devices,
                                         kind="warning")
        self.btn_revoke_all.pack(side=tk.LEFT, padx=6)
        app.button(bar, "➕ 配对新设备", self.show_pairing_hint,
                   kind="ghost").pack(side=tk.LEFT)

        self.summary = tk.Label(bar_card, text="正在读取设备列表...",
                                bg=th.CARD_BG, fg=th.TEXT,
                                font=("Microsoft YaHei", 10), anchor=tk.W,
                                justify=tk.LEFT, wraplength=900)
        self.summary.pack(fill=tk.X, padx=16, pady=(0, 12))

        holder = tk.Frame(parent, bg=th.BG)
        holder.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 10))
        self.tree, self.table_holder = app.make_table(
            holder, _COLUMNS, _WIDTHS, headings=_HEADINGS, height=12)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: None, add="+")

        self.empty_label = tk.Label(
            holder,
            text="还没有配对过的设备。\n"
                 "在「手机互传」或「设备协同」页显示配对码，手机扫码/输入后 "
                 "会出现在这里；首次配对会弹窗提醒。",
            bg=th.BG, fg=th.TEXT_LIGHT, font=("Microsoft YaHei", 10),
            justify=tk.LEFT, anchor=tk.W, wraplength=820)
        self.empty_label.pack(fill=tk.X, pady=(8, 0))

        app.hint(parent,
                 "信任数据保存在 %LOCALAPPDATA%\\HeShuHS\\trust.json；"
                 "吊销后需重新配对才能恢复访问。")

        self.bind_page_destroy([bar_card, holder])
        self.refresh()
        return self

    # ==================== 数据 ====================

    def refresh(self):
        if self._busy:
            return False
        if self.store is None:
            self._render([])
            self.summary.config(text="信任库不可用：无法创建 trust.json。")
            return False
        self._busy = True
        self._set_status("正在读取设备列表...")

        def work(_progress):
            return self.store.list_devices()

        self._run_async(work, self.guard(self._render))
        return True

    def _render(self, devices):
        self._busy = False
        self.devices = list(devices or [])
        if not self.is_alive():
            return
        self._fill_table()
        self._fill_summary()

    def _fill_table(self):
        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
            for device in self.devices:
                device_id = str(device.get("device_id") or "")
                self.tree.insert(
                    "", "end", iid=device_id,
                    values=(device.get("name") or "未命名设备",
                            device_id[:12],
                            device.get("ip") or "-",
                            device.get("last_seen_text") or "-",
                            _perm_text(device.get("permissions")),
                            device.get("status") or "已信任"))
            if self.devices:
                self.empty_label.pack_forget()
            else:
                self.empty_label.pack(fill=tk.X, pady=(8, 0))
        except tk.TclError:
            pass

    def _fill_summary(self):
        total = len(self.devices)
        revoked = len([d for d in self.devices if d.get("revoked")])
        active = total - revoked
        path = getattr(self.store, "path", "") if self.store is not None else ""
        if total:
            text = "共 %d 台设备：%d 台已信任，%d 台已吊销。" % (total, active, revoked)
        else:
            text = "共 0 台设备：还没有手机配对过这台电脑。"
        if path:
            text += "\n信任库：%s" % path
        try:
            self.summary.config(text=text)
        except tk.TclError:
            pass
        self._set_status("设备 %d 台（已吊销 %d 台）" % (total, revoked))

    # ==================== 操作 ====================

    def selected_id(self):
        try:
            selection = self.tree.selection()
        except tk.TclError:
            return ""
        return str(selection[0]) if selection else ""

    def revoke_selected(self):
        device_id = self.selected_id()
        if not device_id:
            self._info("未选择设备", "请先在表格中选择一台设备。")
            return False
        record = next((d for d in self.devices if d.get("device_id") == device_id), None)
        name = (record or {}).get("name") or device_id[:12]
        if record is not None and record.get("revoked"):
            self._info("已吊销", "该设备当前就是吊销状态。")
            return False
        if not self._confirm(
                "吊销设备",
                "吊销「%s」后，它将立刻失去文件、剪贴板、通知与远控权限，\n"
                "需要重新配对才能恢复。是否继续？" % name):
            return False
        return self._do_revoke(device_id)

    def _do_revoke(self, device_id):
        if self.store is None:
            return False
        try:
            ok = bool(self.store.revoke(device_id))
        except Exception:
            ok = False
        if ok:
            self._set_status("已吊销设备 %s" % device_id[:12])
            self._info("已吊销", "该设备已被移出信任范围，令牌下次连接即失效。")
            self.refresh()
        else:
            self._warn("吊销失败", "未找到该设备记录，请刷新后重试。")
        return ok

    def revoke_all_devices(self):
        if not self.devices:
            self._info("没有设备", "当前没有可吊销的设备。")
            return False
        if not self._confirm(
                "全部吊销",
                "将吊销全部 %d 台设备，所有手机都需要重新配对。\n是否继续？"
                % len(self.devices)):
            return False
        if not self._confirm("再次确认", "确认吊销全部设备吗？此操作不可撤销。"):
            return False
        if self.store is None:
            return False
        try:
            count = int(self.store.revoke_all())
        except Exception:
            count = 0
        self._info("已全部吊销", "共吊销 %d 台设备。" % count)
        self.refresh()
        return bool(count)

    def edit_permissions(self):
        device_id = self.selected_id()
        if not device_id:
            self._info("未选择设备", "请先在表格中选择一台设备。")
            return False
        record = None
        if self.store is not None:
            try:
                record = self.store.get(device_id)
            except Exception:
                record = None
        if record is None:
            self._warn("设备不存在", "记录可能已被删除，请刷新后重试。")
            return False
        if record.get("revoked"):
            self._info("设备已吊销",
                       "已吊销设备的权限不可修改。\n"
                       "重新配对并在电脑上确认后，主控会重新启用该设备。")
            return False
        return self._permission_dialog(record)

    def _apply_permissions(self, device_id, permissions):
        """供对话框与测试复用：写入权限并刷新。"""
        if self.store is None:
            return False
        try:
            ok = bool(self.store.set_permissions(device_id, permissions))
        except Exception:
            ok = False
        if ok:
            self._set_status("设备 %s 权限已更新" % str(device_id)[:12])
            self.refresh()
        else:
            self._warn("保存失败", "权限未能写入 trust.json，请检查文件权限。")
        return ok

    def _permission_dialog(self, record):
        try:
            root = self.app.root
            dialog = tk.Toplevel(root)
        except Exception:
            return False
        th = self.TH
        bg = getattr(th, "CARD_BG", "#ffffff")
        fg = getattr(th, "TEXT", "#262626")
        muted = getattr(th, "TEXT_LIGHT", "#8c8c8c")
        primary = getattr(th, "PRIMARY", "#1890ff")
        try:
            dialog.title("编辑设备权限")
            dialog.configure(bg=bg)
            dialog.resizable(False, False)
            dialog.transient(root)
        except tk.TclError:
            return False

        tk.Label(dialog, text="设备：%s" % (record.get("name") or "未命名设备"),
                 bg=bg, fg=fg, font=("Microsoft YaHei", 11, "bold"),
                 anchor="w").pack(fill=tk.X, padx=16, pady=(14, 2))
        tk.Label(dialog, text="设备 ID：%s" % str(record.get("device_id") or "")[:12],
                 bg=bg, fg=muted, font=("Microsoft YaHei", 9),
                 anchor="w").pack(fill=tk.X, padx=16, pady=(0, 8))

        current = record.get("permissions") or {}
        variables = {}
        for key, label in _PERMISSION_LABELS:
            var = tk.BooleanVar(value=bool(current.get(key)))
            variables[key] = var
            tk.Checkbutton(dialog, text=label, variable=var, bg=bg, fg=fg,
                           activebackground=bg, selectcolor=bg,
                           font=("Microsoft YaHei", 9),
                           anchor="w").pack(fill=tk.X, padx=16)

        tk.Label(dialog,
                 text="麦克风权限默认关闭；开启后对方仍需在连接时二次确认。",
                 bg=bg, fg=muted, font=("Microsoft YaHei", 8),
                 anchor="w", wraplength=320, justify=tk.LEFT).pack(
            fill=tk.X, padx=16, pady=(8, 10))

        row = tk.Frame(dialog, bg=bg)
        row.pack(fill=tk.X, padx=16, pady=(0, 14))

        def on_ok():
            values = dict((key, bool(var.get())) for key, var in variables.items())
            device_id = record.get("device_id")
            try:
                dialog.destroy()
            except tk.TclError:
                pass
            self._apply_permissions(device_id, values)

        def on_cancel():
            try:
                dialog.destroy()
            except tk.TclError:
                pass

        tk.Button(row, text="保存", command=on_ok, bg=primary, fg="white",
                  relief=tk.FLAT, font=("Microsoft YaHei", 9), padx=14,
                  pady=5, cursor="hand2").pack(side=tk.RIGHT)
        tk.Button(row, text="取消", command=on_cancel, bg=bg, fg=muted,
                  relief=tk.FLAT, font=("Microsoft YaHei", 9), padx=14,
                  pady=5, cursor="hand2").pack(side=tk.RIGHT, padx=6)
        return True

    def show_pairing_hint(self):
        self._info(
            "配对新设备",
            "1. 打开「手机互传」或「设备协同」页，界面会显示 6 位配对码或二维码。\n"
            "2. 手机输入配对码 / 扫码后，会带上设备 ID 与令牌。\n"
            "3. 首次配对会自动出现在本页；如需限制权限，请选中设备后点「编辑权限」。\n\n"
            "同一时间只会显示一个有效配对码，5 分钟未使用即失效。")
        return True

    # ==================== 生命周期 ====================

    def on_destroy(self):
        PageBase.on_destroy(self)
        self._detach_store()

    # ==================== 小工具 ====================

    def _run_async(self, work, on_done):
        runner = getattr(self.app, "run_async", None)
        if callable(runner):
            runner(work, on_done=on_done)
            return
        try:
            result = work(lambda *_a: None)
        except Exception as exc:
            if on_done is not None:
                on_done(exc)
            return
        if on_done is not None:
            on_done(result)


def build(app, parent):
    return DevicesPage(app, parent).build()


__all__ = ["DevicesPage", "build"]
