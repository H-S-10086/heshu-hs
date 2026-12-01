# -*- coding: utf-8 -*-
"""连续体验页（page_continuity）：剪贴板历史 / 通知中心 / 设备能力。

把"手机复制一下、电脑收到一条通知、这台手机能干什么"三件事收在一页，
所有数据来自 ``hs_clipboard`` / ``hs_notify`` / ``hs_trust``，页面本身
不直接读写协议层。

设计约定
--------
* 三个标签页各自有**空态说明**，而不是一张空表。
* 危险动作（清空历史、清空通知）二次确认；置顶/复制/已读是即时操作。
* 所有外部调用（剪贴板写入、推送手机、发回复）都 try/except：
  ``link`` 不可用时退化为"复制到本机剪贴板"，绝不让页面报错。

主控接入（main.py / app_constants.py）
-------------------------------------
    NAV_GROUPS 增加 ("🔁  连续体验", "page:page_continuity")
    可选注入：app.link / app.clipboard_history / app.notification_center /
              app.trust_store；缺省时页面自建（写入 %LOCALAPPDATA%\\HeShuHS）。
"""

import time
import tkinter as tk
from tkinter import ttk

import hs_clipboard
import hs_notify
from page_base import PageBase

_FONT = ("Microsoft YaHei", 9)
_FONT_BOLD = ("Microsoft YaHei", 9, "bold")

_PERMISSION_LABELS = (("files", "文件与文字"), ("clipboard", "剪贴板"),
                      ("notifications", "通知同步"), ("mic", "麦克风"),
                      ("remote", "远程控制"))

_PERMISSION_NOTES = {
    "files": "通过 /api/files、/api/upload、/api/text 收发文件与文字",
    "clipboard": "双向同步剪贴板，并写入历史列表",
    "notifications": "转发手机通知，并支持从电脑回复",
    "mic": "把手机麦克风音频投到电脑声卡",
    "remote": "允许电脑端发起连线请求",
}


def _time_text(ts):
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


class ContinuityPage(PageBase):
    """连续体验页控制器。"""

    def __init__(self, app, parent, history=None, notifications=None, link=None):
        PageBase.__init__(self, app, parent)
        self._history_injected = history
        self._notify_injected = notifications
        self.link = link if link is not None else getattr(app, "link", None)
        self.history = None
        self.notifications = None
        self.clip_rows = []
        self.notify_rows = []
        self.cap_rows = []
        self._device_id = ""

    # ==================== 服务解析 ====================

    def _resolve_history(self):
        if self.history is not None:
            return self.history
        if self._history_injected is not None:
            self.history = self._history_injected
            return self.history
        store = getattr(self.app, "clipboard_history", None)
        if store is not None:
            self.history = store
            return store
        try:
            import page_transfer
            link = page_transfer.peek_shared_link()
            if link is not None and getattr(link, "clipboard_history", None) is not None:
                self.history = link.clipboard_history
                return self.history
        except Exception:
            pass
        try:
            self.history = hs_clipboard.ClipboardHistory()
        except Exception:
            self.history = None
        return self.history

    def _resolve_notifications(self):
        if self.notifications is not None:
            return self.notifications
        if self._notify_injected is not None:
            self.notifications = self._notify_injected
            return self.notifications
        store = getattr(self.app, "notification_center", None)
        if store is not None:
            self.notifications = store
            return store
        try:
            import page_transfer
            link = page_transfer.peek_shared_link()
            if link is not None and getattr(link, "notification_center", None) is not None:
                self.notifications = link.notification_center
                return self.notifications
        except Exception:
            pass
        try:
            self.notifications = hs_notify.NotificationCenter()
        except Exception:
            self.notifications = None
        return self.notifications

    # ==================== 界面 ====================

    def build(self):
        app, parent, th = self.app, self.parent, self.TH
        app.section_title(
            parent, "连续体验",
            "手机复制过的内容、收到的通知，以及这台手机被授予的能力，都在这里。"
            "所有数据只保存在本机 %LOCALAPPDATA%\\HeShuHS；敏感内容入库前已打码。")

        self.notebook = ttk.Notebook(parent)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 8))
        self._tab_clipboard()
        self._tab_notifications()
        self._tab_capabilities()

        self.bind_page_destroy([self.notebook])
        self.refresh()
        return self

    def _tab(self, title):
        frame = tk.Frame(self.notebook, bg=self.TH.CARD_BG)
        self.notebook.add(frame, text=title)
        inner = tk.Frame(frame, bg=self.TH.CARD_BG)
        inner.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)
        return inner

    def _toolbar(self, parent):
        bar = tk.Frame(parent, bg=self.TH.CARD_BG)
        bar.pack(fill=tk.X, pady=(0, 8))
        return bar

    # ---------- 剪贴板历史 ----------

    def _tab_clipboard(self):
        app, th = self.app, self.TH
        inner = self._tab("剪贴板历史")
        bar = self._toolbar(inner)

        self.btn_cb_refresh = app.button(bar, "🔄 刷新", self.refresh_clipboard,
                                         kind="ghost")
        self.btn_cb_refresh.pack(side=tk.LEFT)
        self.btn_cb_pin = app.button(bar, "📌 置顶/取消", self.pin_selected,
                                     kind="ghost")
        self.btn_cb_pin.pack(side=tk.LEFT, padx=6)
        self.btn_cb_copy = app.button(bar, "📋 复制", self.copy_selected,
                                      kind="primary")
        self.btn_cb_copy.pack(side=tk.LEFT)
        self.btn_cb_sync = app.button(bar, "📲 同步到手机", self.sync_to_phone,
                                      kind="ghost")
        self.btn_cb_sync.pack(side=tk.LEFT, padx=6)
        self.btn_cb_clear = app.button(bar, "🧹 清空历史", self.clear_clipboard,
                                       kind="danger")
        self.btn_cb_clear.pack(side=tk.LEFT)

        search_row = tk.Frame(inner, bg=th.CARD_BG)
        search_row.pack(fill=tk.X, pady=(0, 8))
        tk.Label(search_row, text="搜索", bg=th.CARD_BG, fg=th.TEXT_LIGHT,
                 font=_FONT).pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_entry = tk.Entry(search_row, textvariable=self.search_var,
                                     font=_FONT, width=32)
        self.search_entry.pack(side=tk.LEFT, padx=6)
        self.search_entry.bind("<Return>", lambda _e: self.refresh_clipboard())
        app.button(search_row, "🔍 搜索", self.refresh_clipboard,
                   kind="ghost").pack(side=tk.LEFT)
        app.button(search_row, "✖ 清除条件", self._clear_search,
                   kind="ghost").pack(side=tk.LEFT, padx=6)
        self.cb_summary = tk.Label(
            search_row, text="", bg=th.CARD_BG, fg=th.TEXT_LIGHT, font=_FONT,
            anchor=tk.W, justify=tk.LEFT)
        self.cb_summary.pack(side=tk.LEFT, padx=10)

        holder = tk.Frame(inner, bg=th.CARD_BG)
        holder.pack(fill=tk.BOTH, expand=True)
        self.clipboard_tree, self.cb_table_holder = app.make_table(
            holder,
            ("time", "direction", "device", "preview", "pinned"),
            (130, 110, 130, 470, 70),
            headings=("时间", "方向", "设备", "内容预览", "置顶"),
            height=12)

        self.cb_empty = tk.Label(
            holder,
            text="还没有剪贴板记录。\n在手机上复制一段文字，或在这台电脑上复制后推送到手机，"
                 "记录就会出现在这里（默认保留 200 条 / 2 MB，敏感内容自动打码）。",
            bg=th.CARD_BG, fg=th.TEXT_LIGHT, font=("Microsoft YaHei", 10),
            justify=tk.LEFT, anchor=tk.W, wraplength=820)
        self.cb_empty.pack(fill=tk.X, pady=(8, 0))

        app.hint(inner,
                 "只保存脱敏后的文本：token / 密钥 / 验证码会显示为 ****；"
                 "置顶的记录不会被新内容挤掉。")

    # ---------- 通知中心 ----------

    def _tab_notifications(self):
        app, th = self.app, self.TH
        inner = self._tab("通知中心")
        bar = self._toolbar(inner)

        self.btn_nt_refresh = app.button(bar, "🔄 刷新", self.refresh_notifications,
                                         kind="ghost")
        self.btn_nt_refresh.pack(side=tk.LEFT)
        self.btn_nt_read = app.button(bar, "✅ 全部已读", self.mark_all_read,
                                      kind="ghost")
        self.btn_nt_read.pack(side=tk.LEFT, padx=6)
        self.btn_nt_read_one = app.button(bar, "☑ 标记选中已读", self.mark_selected_read,
                                          kind="ghost")
        self.btn_nt_read_one.pack(side=tk.LEFT)
        self.btn_nt_clear = app.button(bar, "🧹 清空通知", self.clear_notifications,
                                       kind="danger")
        self.btn_nt_clear.pack(side=tk.LEFT, padx=6)

        self.nt_summary = tk.Label(bar, text="", bg=th.CARD_BG, fg=th.TEXT_LIGHT,
                                   font=_FONT, anchor=tk.W)
        self.nt_summary.pack(side=tk.LEFT, padx=10)

        holder = tk.Frame(inner, bg=th.CARD_BG)
        holder.pack(fill=tk.BOTH, expand=True)
        self.notify_tree, self.nt_table_holder = app.make_table(
            holder,
            ("time", "app", "title", "preview", "state"),
            (130, 110, 170, 420, 90),
            headings=("时间", "应用", "标题", "内容预览", "状态"),
            height=10)

        self.nt_empty = tk.Label(
            holder,
            text="还没有收到手机通知。\n在手机上开启「通知同步」后，微信、短信等通知会汇总到这里，"
                 "并可从电脑直接回复（Android 用 RemoteInput 回填；失败时回退为复制文本）。",
            bg=th.CARD_BG, fg=th.TEXT_LIGHT, font=("Microsoft YaHei", 10),
            justify=tk.LEFT, anchor=tk.W, wraplength=820)
        self.nt_empty.pack(fill=tk.X, pady=(8, 0))

        reply_row = tk.Frame(inner, bg=th.CARD_BG)
        reply_row.pack(fill=tk.X, pady=(10, 0))
        tk.Label(reply_row, text="回复选中通知", bg=th.CARD_BG, fg=th.TEXT,
                 font=_FONT).pack(side=tk.LEFT)
        self.reply_var = tk.StringVar()
        self.reply_entry = tk.Entry(reply_row, textvariable=self.reply_var,
                                    font=_FONT)
        self.reply_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)
        self.reply_entry.bind("<Return>", lambda _e: self.send_reply())
        self.btn_nt_send = app.button(reply_row, "📨 发送回复", self.send_reply,
                                      kind="primary")
        self.btn_nt_send.pack(side=tk.LEFT)

        app.hint(inner,
                 "通知默认保留 7 天、最多 100 条；正文同样脱敏，回复内容只在本机留脱敏预览。")

    # ---------- 设备能力 ----------

    def _tab_capabilities(self):
        app, th = self.app, self.TH
        inner = self._tab("设备能力")
        bar = self._toolbar(inner)
        app.button(bar, "🔄 刷新", self.refresh_capabilities,
                   kind="ghost").pack(side=tk.LEFT)
        self.btn_cap_devices = app.button(bar, "📱 打开设备页", self.open_devices_page,
                                         kind="primary")
        self.btn_cap_devices.pack(side=tk.LEFT, padx=6)

        self.cap_summary = tk.Label(inner, text="", bg=th.CARD_BG, fg=th.TEXT,
                                    font=("Microsoft YaHei", 10), anchor=tk.W,
                                    justify=tk.LEFT, wraplength=900)
        self.cap_summary.pack(fill=tk.X, pady=(0, 8))

        holder = tk.Frame(inner, bg=th.CARD_BG)
        holder.pack(fill=tk.BOTH, expand=True)
        self.cap_tree, self.cap_table_holder = app.make_table(
            holder,
            ("capability", "state", "note"),
            (180, 110, 520),
            headings=("能力", "状态", "说明"),
            height=6)

        self.cap_empty = tk.Label(
            holder,
            text="还没有绑定设备。\n在手机上扫码配对后，这台设备被授予的能力会列在表格里；"
                 "修改权限请到「设备信任」页。",
            bg=th.CARD_BG, fg=th.TEXT_LIGHT, font=("Microsoft YaHei", 10),
            justify=tk.LEFT, anchor=tk.W, wraplength=820)
        self.cap_empty.pack(fill=tk.X, pady=(8, 0))

        app.hint(inner,
                 "本页只读：权限由「设备信任」页逐台决定。")

    # ==================== 刷新 ====================

    def refresh(self):
        self.refresh_clipboard()
        self.refresh_notifications()
        self.refresh_capabilities()
        return True

    def _clear_search(self):
        try:
            self.search_var.set("")
        except tk.TclError:
            pass
        self.refresh_clipboard()

    def refresh_clipboard(self):
        store = self._resolve_history()
        if store is None:
            self.clip_rows = []
            self._fill_clipboard()
            self._set_status("剪贴板历史模块不可用")
            return []
        query = ""
        try:
            query = self.search_var.get().strip()
        except tk.TclError:
            query = ""
        try:
            rows = store.search(query, 200) if query else store.list(200)
        except Exception:
            rows = []
        self.clip_rows = list(rows or [])
        self._fill_clipboard()
        return self.clip_rows

    def _fill_clipboard(self):
        th = self.TH
        try:
            for item in self.clipboard_tree.get_children():
                self.clipboard_tree.delete(item)
            for row in self.clip_rows:
                direction = row.get("direction") or "unknown"
                label = {"phone": "手机→电脑", "pc": "电脑→手机"}.get(direction,
                                                                     "未知")
                self.clipboard_tree.insert(
                    "", "end", iid=str(row.get("id") or ""),
                    values=(_time_text(row.get("time")), label,
                            row.get("device") or "-",
                            row.get("preview") or "",
                            "📌" if row.get("pinned") else ""))
            if self.clip_rows:
                self.cb_empty.pack_forget()
            else:
                self.cb_empty.pack(fill=tk.X, pady=(8, 0))
            stats = {}
            try:
                stats = self.history.stats() if self.history else {}
            except Exception:
                stats = {}
            pinned = len([r for r in self.clip_rows if r.get("pinned")])
            self.cb_summary.config(
                text="共 %d 条（置顶 %d，库内 %d 条 / 上限 %d）"
                     % (len(self.clip_rows), pinned,
                        int(stats.get("count") or len(self.clip_rows)),
                        int(stats.get("max_items") or 200)))
        except tk.TclError:
            pass
        except Exception:
            pass

    def refresh_notifications(self):
        store = self._resolve_notifications()
        if store is None:
            self.notify_rows = []
            self._fill_notifications()
            self._set_status("通知中心模块不可用")
            return []
        try:
            rows = store.list(100)
        except Exception:
            rows = []
        self.notify_rows = list(rows or [])
        self._fill_notifications()
        return self.notify_rows

    def _fill_notifications(self):
        try:
            for item in self.notify_tree.get_children():
                self.notify_tree.delete(item)
            for row in self.notify_rows:
                if row.get("replied"):
                    state = "已回复"
                elif row.get("read"):
                    state = "已读"
                else:
                    state = "未读"
                self.notify_tree.insert(
                    "", "end", iid=str(row.get("id") or ""),
                    values=(_time_text(row.get("time")), row.get("app") or "-",
                            row.get("title") or "", row.get("preview") or "",
                            state))
            if self.notify_rows:
                self.nt_empty.pack_forget()
            else:
                self.nt_empty.pack(fill=tk.X, pady=(8, 0))
            unread = len([r for r in self.notify_rows if not r.get("read")])
            self.nt_summary.config(
                text="共 %d 条，未读 %d 条" % (len(self.notify_rows), unread))
        except tk.TclError:
            pass
        except Exception:
            pass

    def current_device_id(self):
        """优先取当前在线会话的设备 ID，其次取信任库最近一台。"""
        if self._device_id:
            return self._device_id
        link = self.link
        clients = []
        try:
            clients = list(getattr(link, "connected_clients", []) or [])
        except Exception:
            clients = []
        for client in clients:
            did = str(client.get("device_id") or "")
            if did:
                self._device_id = did
                return did
        store = getattr(self.app, "trust_store", None)
        if store is None and link is not None:
            try:
                store = link._trust() if hasattr(link, "_trust") else None
            except Exception:
                store = None
        if store is not None:
            try:
                rows = store.list_devices()
                if rows:
                    self._device_id = str(rows[0].get("device_id") or "")
                    return self._device_id
            except Exception:
                pass
        return ""

    def refresh_capabilities(self):
        device_id = self.current_device_id()
        perms = {}
        if self.link is not None:
            try:
                perms = self.link.device_permissions(device_id) or {}
            except Exception:
                perms = {}
        if not perms:
            store = getattr(self.app, "trust_store", None)
            if store is not None and device_id:
                try:
                    perms = dict((store.get(device_id) or {}).get("permissions") or {})
                except Exception:
                    perms = {}
        rows = []
        for key, label in _PERMISSION_LABELS:
            allowed = bool(perms.get(key))
            note = _PERMISSION_NOTES.get(key, "")
            rows.append({"key": key, "capability": label,
                         "allowed": allowed and bool(perms),
                         "state": ("允许" if allowed and perms else "未授予"),
                         "note": note})
        self.cap_rows = rows
        self._fill_capabilities(device_id)
        return rows

    def _fill_capabilities(self, device_id=""):
        try:
            for item in self.cap_tree.get_children():
                self.cap_tree.delete(item)
            has_device = bool(device_id)
            for row in self.cap_rows:
                self.cap_tree.insert("", "end", iid=row["key"],
                                     values=(row["capability"], row["state"],
                                             row["note"]))
            if has_device:
                self.cap_empty.pack_forget()
                self.cap_summary.config(
                    text="当前设备：%s…（只读展示）" % device_id[:12])
            else:
                self.cap_empty.pack(fill=tk.X, pady=(8, 0))
                self.cap_summary.config(
                    text="当前还没有已连接或已信任的设备。")
        except tk.TclError:
            pass
        except Exception:
            pass

    # ==================== 剪贴板操作 ====================

    def _selected_clip_id(self):
        try:
            selection = self.clipboard_tree.selection()
        except tk.TclError:
            return ""
        return str(selection[0]) if selection else ""

    def _selected_clip_row(self):
        item_id = self._selected_clip_id()
        for row in self.clip_rows:
            if str(row.get("id")) == item_id:
                return row
        return None

    def pin_selected(self):
        row = self._selected_clip_row()
        if row is None:
            self._info("未选择记录", "请先在表格里选择一条剪贴板记录。")
            return False
        store = self._resolve_history()
        if store is None:
            return False
        target = not bool(row.get("pinned"))
        try:
            ok = store.pin(row.get("id"), target)
        except Exception:
            ok = False
        if ok:
            self._set_status("已%s：%s" % ("置顶" if target else "取消置顶",
                                          str(row.get("preview") or "")[:24]))
            self.refresh_clipboard()
        return bool(ok)

    def copy_selected(self):
        row = self._selected_clip_row()
        if row is None:
            self._info("未选择记录", "请先在表格里选择一条剪贴板记录。")
            return False
        text = str(row.get("text") or row.get("preview") or "")
        if not text:
            return False
        ok = False
        try:
            import link_service
            ok = bool(link_service.set_clipboard_text(text))
        except Exception:
            ok = False
        if not ok:
            # 非 Windows / 剪贴板被占用时回退到 Tk 剪贴板
            try:
                self.app.root.clipboard_clear()
                self.app.root.clipboard_append(text)
                ok = True
            except Exception:
                ok = False
        if ok:
            self._set_status("已复制到剪贴板")
        else:
            self._warn("复制失败", "剪贴板被其他程序占用，请稍后重试。")
        return ok

    def sync_to_phone(self):
        row = self._selected_clip_row()
        if row is None:
            self._info("未选择记录", "请先选择一条要同步到手机的记录。")
            return False
        text = str(row.get("text") or "")
        if not text:
            return False
        ok, message = False, ""
        if self.link is not None:
            try:
                ok, message = self._as_pair(
                    self.link.push_clipboard_to_phones(text))
            except Exception as exc:
                ok, message = False, str(exc)
        if ok:
            self._info("同步成功", message or "已推送到手机剪贴板。")
            return True
        # 回退：复制到本机剪贴板，让用户手动粘贴
        self.copy_selected()
        self._warn("未能推送到手机",
                   (message or "没有已连接的手机。") + "\n已复制到本机剪贴板，可手动粘贴。")
        return False

    def clear_clipboard(self):
        store = self._resolve_history()
        if store is None:
            return 0
        keep_pinned = self._confirm(
            "清空剪贴板历史",
            "将删除本机保存的剪贴板历史。\n"
            "是否保留已经置顶的记录？\n\n选「是」保留置顶，选「否」全部删除。")
        if not keep_pinned and not self._confirm(
                "再次确认", "包含置顶记录在内的全部历史都会被删除，且无法恢复。确定继续？"):
            return 0
        try:
            removed = int(store.clear(keep_pinned=keep_pinned) or 0)
        except Exception:
            removed = 0
        self._set_status("已删除 %d 条剪贴板记录" % removed)
        self.refresh_clipboard()
        return removed

    # ==================== 通知操作 ====================

    def _selected_notify_id(self):
        try:
            selection = self.notify_tree.selection()
        except tk.TclError:
            return ""
        return str(selection[0]) if selection else ""

    def mark_selected_read(self):
        item_id = self._selected_notify_id()
        store = self._resolve_notifications()
        if store is None or not item_id:
            self._info("未选择通知", "请先在通知列表里选择一条。")
            return 0
        try:
            changed = int(store.mark_read([item_id]) or 0)
        except Exception:
            changed = 0
        self.refresh_notifications()
        return changed

    def mark_all_read(self):
        store = self._resolve_notifications()
        if store is None:
            return 0
        try:
            changed = int(store.mark_all_read() or 0)
        except Exception:
            changed = 0
        self._set_status("已标记 %d 条通知为已读" % changed)
        self.refresh_notifications()
        return changed

    def clear_notifications(self):
        store = self._resolve_notifications()
        if store is None:
            return 0
        if not self._confirm("清空通知", "将删除本机保存的通知记录，无法恢复。是否继续？"):
            return 0
        try:
            removed = int(store.clear() or 0)
        except Exception:
            removed = 0
        self._set_status("已删除 %d 条通知" % removed)
        self.refresh_notifications()
        return removed

    def send_reply(self):
        item_id = self._selected_notify_id()
        if not item_id:
            self._info("未选择通知", "请先在通知列表里选择要回复的那一条。")
            return False
        try:
            text = self.reply_var.get().strip()
        except tk.TclError:
            text = ""
        if not text:
            self._info("回复内容为空", "请输入要发送的回复内容。")
            return False
        if self.link is None:
            self._fallback_copy(text, "协同服务未启动")
            return False
        try:
            ok, message = self._as_pair(
                self.link.send_notification_reply(item_id, text))
        except Exception as exc:
            ok, message = False, str(exc)
        if ok:
            try:
                self.reply_var.set("")
            except tk.TclError:
                pass
            self._info("回复已发送", message or "已通过通知回复通道发送到手机。")
            self.refresh_notifications()
            return True
        self._fallback_copy(text, message or "发送失败")
        return False

    def _fallback_copy(self, text, reason):
        copied = False
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(text)
            copied = True
        except Exception:
            copied = False
        self._warn("回复未能直接送达",
                   "%s\n%s" % (reason,
                               "内容已复制到剪贴板，可手动粘贴到手机对话窗口。"
                               if copied else "请手动复制内容后发送。"))

    # ==================== 导航 ====================

    def open_devices_page(self):
        """跳到设备信任页；主控没有导航接口时给出提示而不是报错。"""
        for name in ("_switch_view", "switch_view", "show_page"):
            handler = getattr(self.app, name, None)
            if callable(handler):
                try:
                    handler("page:page_devices")
                    return True
                except Exception:
                    continue
        self._info("请手动打开设备页",
                   "在左侧导航选择「设备信任」，即可修改权限或吊销设备。")
        return False


def build(app, parent):
    return ContinuityPage(app, parent).build()


__all__ = ["ContinuityPage", "build"]
