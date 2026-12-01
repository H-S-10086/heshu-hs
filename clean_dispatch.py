# -*- coding: utf-8 -*-
"""清理分派：按分类把扫描结果交给对应引擎，含备份失败中止与审计清单。"""
import os
import tkinter as tk
from tkinter import messagebox
from scanner import format_size
from app_constants import (Theme, get_size_safe, _sysreclaim_mod,
                           _software_mod, _registry_mod, _hs_rules_mod,
                           _hs_safety_mod)
import hs_log


class CleanDispatchMixin(object):
    def _dispatch_clean(self, items, progress_cb):
        """
        按分类把清理任务分派给对应的引擎。
        返回 (释放字节数, 日志列表)
        """
        freed = 0
        logs = []
        total = len(items) or 1

        # 分组收集
        generic = []          # 走通用目录/文件删除
        registry_items = []   # 注册表项
        ghost_items = []      # 失效软件注册记录
        empty_folders = []    # 空文件夹
        empty_leftovers = []  # 空壳残留目录（需删除目录本身，不能走通用清理）
        shortcut_files = []   # 失效快捷方式（按文件删）
        app_rule_items = []   # 规则引擎结果（需走独立护栏与报告）
        windows_old = []          # 用户实际勾选的升级残留路径，逐项删除
        component_store = False
        restore_points = False
        skipped_hints = 0

        # 只有明确"可安全删除"的分类才进入通用文件删除分支。
        # 采用白名单机制而非黑名单：任何未列入白名单的分类一律只做提示，
        # 这样即使将来新增了扫描类型，也不会因为遗漏判断而误删重要数据
        # （例如驱动仓库 DriverStore、WinSxS 组件存储这类绝对不能直接删除的目录）。
        ACTIONABLE_CATEGORIES = {
            "系统垃圾", "微信专清", "QQ专清", "隐私清理", "深度清理",
            "系统清理", "深度回收", "注册表垃圾", "软件残留", "应用缓存",
        }

        for r in items:
            cat = getattr(r, "category", "")
            src = getattr(r, "source", "")
            path = getattr(r, "path", "")

            if cat not in ACTIONABLE_CATEGORIES:
                # 提示类项目：大文件、硬件告警、磁盘优化建议、弹窗、网络建议、文件粉碎建议等
                skipped_hints += 1
                continue

            if cat == "注册表垃圾":
                registry_items.append(r)
            elif cat == "软件残留" and "幽灵软件" in src:
                ghost_items.append(r)
            elif cat == "软件残留" and "空壳" in src:
                empty_leftovers.append(path)
            elif cat == "系统清理" and src == "空文件夹":
                empty_folders.append(path)
            elif cat == "系统清理" and "失效快捷方式" in src:
                shortcut_files.append(path)
            elif cat == "深度回收":
                if "Windows.old" in src:
                    targets = list(getattr(r, "paths", None) or [])
                    if not targets and path:
                        targets = [path]
                    windows_old.extend(targets)
                elif "组件存储" in src:
                    component_store = True
                elif "还原点" in src:
                    restore_points = True
                else:
                    generic.append(r)
            elif getattr(r, "rule_id", None):
                app_rule_items.append(r)
            else:
                generic.append(r)

        step = 0
        step_total = sum(1 for x in (bool(registry_items), bool(ghost_items),
                                     bool(empty_leftovers), bool(empty_folders),
                                     bool(shortcut_files),
                                     windows_old, component_store, restore_points,
                                     bool(app_rule_items), bool(generic)) if x) or 1

        def _bump(msg):
            nonlocal step
            step += 1
            progress_cb(int(step / step_total * 100), msg)

        # 1) 注册表
        if registry_items:
            if _registry_mod:
                try:
                    engine = _registry_mod.RegistryEngine()
                    # 严格模式：备份失败即中止注册表清理，不再冒险直接删键
                    cnt, reg_logs = engine.backup_then_clean(registry_items)
                    logs.append(f"注册表清理：成功 {cnt} 项（备份失败时会跳过）")
                    logs.extend(reg_logs[:6])
                except Exception as e:
                    hs_log.log_exception("注册表清理失败")
                    logs.append(f"注册表清理失败：{e}")
            else:
                logs.append("注册表引擎不可用，已跳过注册表清理")
            _bump("注册表清理完成")

        # 2) 失效软件注册记录
        if ghost_items:
            if _software_mod:
                try:
                    mgr = _software_mod.SoftwareManager()
                    cnt, failures = mgr.clean_ghost_registry_entries(ghost_items, backup=True)
                    logs.append(f"清理失效软件记录：{cnt} 条")
                    if getattr(mgr, "last_ghost_backup", None):
                        logs.append(f"幽灵软件删键前已备份：{mgr.last_ghost_backup}")
                    for p, reason in failures[:4]:
                        logs.append(f"  {p}：{reason}")
                except Exception as e:
                    logs.append(f"清理失效软件记录失败：{e}")
            else:
                logs.append("软件管理引擎不可用，已跳过")
            _bump("失效软件记录清理完成")

        # 2.5) 空壳残留目录（要删除目录本身，不能用通用目录清理）
        if empty_leftovers:
            if _software_mod:
                try:
                    cnt, failures = _software_mod.SoftwareManager().remove_empty_leftover_folders(empty_leftovers)
                    logs.append(f"删除空壳残留目录：{cnt} 个")
                    for p, reason in failures[:4]:
                        logs.append(f"  {p}：{reason}")
                except Exception as e:
                    logs.append(f"删除空壳残留目录失败：{e}")
            else:
                logs.append("软件管理引擎不可用，已跳过空壳残留目录")
            _bump("空壳残留目录清理完成")

        # 3) 空文件夹
        if empty_folders:
            if _sysreclaim_mod:
                try:
                    cnt, failures = _sysreclaim_mod.SysReclaimEngine().clean_empty_folders(empty_folders)
                    logs.append(f"删除空文件夹：{cnt} 个")
                    for p, reason in failures[:3]:
                        logs.append(f"  {p}：{reason}")
                except Exception as e:
                    logs.append(f"删除空文件夹失败：{e}")
            else:
                logs.append("系统回收引擎不可用，已跳过")
            _bump("空文件夹清理完成")

        # 4) 失效快捷方式
        if shortcut_files:
            ok_count = 0
            for p in shortcut_files:
                try:
                    if os.path.isfile(p):
                        os.remove(p)
                        ok_count += 1
                except (OSError, PermissionError):
                    pass
            logs.append(f"删除失效快捷方式：{ok_count} 个")
            _bump("失效快捷方式清理完成")

        # 5) Windows.old
        if windows_old:
            if _sysreclaim_mod:
                try:
                    before = get_size_safe("C:\\Windows.old")
                    ok, msg = _sysreclaim_mod.SysReclaimEngine().delete_windows_old(
                        targets=windows_old)
                    logs.append(f"Windows.old：{msg}")
                    if ok:
                        freed += before
                except Exception as e:
                    logs.append(f"删除 Windows.old 失败：{e}")
            else:
                logs.append("系统回收引擎不可用，已跳过 Windows.old")
            _bump("旧系统备份处理完成")

        # 6) 组件存储
        if component_store:
            if _sysreclaim_mod:
                try:
                    engine = _sysreclaim_mod.SysReclaimEngine()
                    info_before = engine.analyze_component_store()
                    before = info_before.get("component_store_size", 0) if info_before.get("success") else 0
                    ok, msg = engine.clean_component_store(reset_base=False)
                    logs.append(f"组件存储清理：{msg}")
                    if ok and before:
                        # DISM 清理后释放量无法精确获取，此处仅记录已执行的清理
                        logs.append("（组件存储清理的精确释放量需系统重新统计后显示）")
                except Exception as e:
                    logs.append(f"组件存储清理失败：{e}")
            else:
                logs.append("系统回收引擎不可用，已跳过组件存储")
            _bump("组件存储清理完成")

        # 7) 还原点
        if restore_points:
            if _sysreclaim_mod:
                try:
                    ok, msg = _sysreclaim_mod.SysReclaimEngine().delete_restore_points(
                        confirm_system_restore_points=True)
                    logs.append("卷影副本：%s（只删除确认为系统还原点的副本）" % msg)
                except Exception as e:
                    logs.append(f"删除还原点失败：{e}")
            else:
                logs.append("系统回收引擎不可用，已跳过还原点")
            _bump("还原点处理完成")

        # 8) 应用缓存规则（独立护栏 + 可解释报告）
        if app_rule_items:
            if _hs_rules_mod:
                try:
                    rep = _hs_rules_mod.execute(app_rule_items)
                    freed += rep.freed_bytes
                    logs.append("应用缓存：实际释放 %s" % format_size(rep.freed_bytes))
                    logs.extend(rep.summary_lines(format_size)[:10])
                except Exception as e:
                    logs.append("应用缓存清理失败：%s" % e)
            else:
                logs.append("规则引擎不可用，已跳过应用缓存")
            _bump("应用缓存清理完成")

        # 9) 通用删除
        if generic:
            try:
                sub_results = [r for r in generic if getattr(r, "size", 0) > 0 or True]
                # 借用现有清理引擎的分派逻辑；它已处理临时目录/回收站/浏览器缓存/休眠文件等
                manifest = None
                if _hs_safety_mod is not None:
                    try:
                        manifest = _hs_safety_mod.Manifest()
                        self.clean_engine.manifest = manifest
                    except Exception:
                        manifest = None
                try:
                    freed_generic = self.clean_engine.clean_results(sub_results)
                finally:
                    self.clean_engine.manifest = None
                if manifest is not None:
                    try:
                        manifest.finish()
                        if manifest.deleted:
                            logs.append(
                                "本次清理已生成可撤销清单 %s（可在扫描页点「撤销上次清理」）"
                                % manifest.sid)
                    except Exception:
                        pass
                freed += freed_generic
                logs.append(f"文件清理：实际释放 {format_size(freed_generic)}")
                skipped_files = getattr(self.clean_engine, "last_skipped", [])
                if skipped_files:
                    reasons = {}
                    for _p, why in skipped_files:
                        reasons[why] = reasons.get(why, 0) + 1
                    brief = "；".join("%s %d 项" % (k, v)
                                      for k, v in list(reasons.items())[:5])
                    logs.append(f"跳过 {len(skipped_files)} 项：{brief}")
            except Exception as e:
                logs.append(f"文件清理失败：{e}")
            _bump("文件清理完成")

        if skipped_hints:
            logs.append(
                f"已跳过 {skipped_hints} 个提示类项目（如大文件、硬件告警、驱动仓库、SSD 优化建议、"
                "文件粉碎建议等）。这些项目需要您确认后在对应功能页手动处理，"
                "本工具不会自动删除它们，以免造成不可逆损失。")

        return freed, logs
