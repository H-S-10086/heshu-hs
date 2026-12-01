# -*- coding: utf-8 -*-
"""统一的后台任务执行器：异常兜底、进度回主线程、任务引用回收。"""
import threading
import hs_log


class AsyncRunnerMixin(object):
    def _after(self, delay, callback):
        """窗口正在关闭时 root.after 会失败；静默忽略即可。"""
        if getattr(self, "_closing", False):
            return False
        try:
            self.root.after(delay, callback)
            return True
        except Exception:
            return False

    def run_async(self, work, on_done=None, on_progress=None):
        """
        在后台线程执行 work(progress_cb)，完成后在主线程调用 on_done(result)。
        on_progress 为空时，进度只更新状态栏；页面可传入自己的回调同时更新页面进度条。
        """
        def _progress(percent, msg):
            self._progress_value = percent
            def _apply():
                self.set_status(msg)
                if on_progress:
                    try:
                        on_progress(percent, msg)
                    except Exception:
                        pass
            self._after(0, _apply)

        def _safe_done(result):
            if not on_done:
                return
            try:
                on_done(result)
            except Exception as exc:
                # 页面切走后控件可能已销毁；绝不让异常逃进 Tk 事件循环
                hs_log.log_exception("on_done 回调失败")
                try:
                    self.set_status("后台任务完成，但界面刷新失败：%s" % exc)
                except Exception:
                    pass

        def _runner():
            try:
                result = work(_progress)
            except Exception as e:
                hs_log.log_exception("后台任务失败")
                self._after(0, lambda err=e: self.show_error("操作失败", str(err)))
                return
            if on_done:
                self._after(0, lambda r=result: _safe_done(r))
            self._after(0, self._prune_tasks)

        t = threading.Thread(target=_runner, daemon=True)
        self._async_tasks.append(t)
        t.start()

    def _prune_tasks(self):
        self._async_tasks = [t for t in self._async_tasks if t.is_alive()]
