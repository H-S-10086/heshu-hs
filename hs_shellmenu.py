# -*- coding: utf-8 -*-
"""资源管理器右键菜单「发送到合枢 HS 手机」。

* 只写 ``HKCU``（当前用户），不需要管理员权限，不碰 HKLM。
* 键路径：``HKCU\\Software\\Classes\\*\\shell\\HeShuSendToPhone``
  - 默认值（显示名）= 发送到合枢 HS 手机
  - ``Icon`` = exe 路径
  - ``MultiSelectModel`` = ``Player``（多选时只启动一个进程）
  - ``command`` 默认值 = ``"<exe>" --send-to-phone "%1"``
* 非 Windows 一律 no-op 返回 False；任何异常都吞掉并记日志，不阻塞主程序。
* 注册表原语集中在 ``_create_key`` / ``_open_key`` / ``_delete_key`` /
  ``_set_value`` 四个函数里，便于测试整体 mock，绝不写真实 HKCU。

主控接入（main.py / 设置页）::

    import hs_shellmenu
    hs_shellmenu.install_send_to_phone(sys.executable)
    hs_shellmenu.uninstall_send_to_phone()
    hs_shellmenu.is_installed()
"""

import os
import sys

KEY_PATH = r"Software\Classes\*\shell\HeShuSendToPhone"
COMMAND_PATH = KEY_PATH + r"\command"
DISPLAY_NAME = "发送到合枢 HS 手机"
ARG_FLAG = "--send-to-phone"
MULTI_SELECT_MODEL = "Player"

IS_WINDOWS = sys.platform == "win32"

winreg = None


def _log(message):
    try:
        import hs_log
        hs_log.get_logger().warning(message)
    except Exception:
        pass


def _reg():
    """惰性 import winreg；非 Windows 返回 None。"""
    global winreg
    if not IS_WINDOWS:
        return None
    if winreg is None:
        try:
            import winreg as _module
            winreg = _module
        except Exception:
            return None
    return winreg


# ----------------------------------------------------------------------
# 注册表原语（测试可整体替换）
# ----------------------------------------------------------------------

def _wow_flag(module):
    return getattr(module, "KEY_WOW64_64KEY", 0)


def _create_key(path):
    module = _reg()
    if module is None:
        raise OSError("registry unavailable")
    return module.CreateKeyEx(module.HKEY_CURRENT_USER, path, 0,
                              module.KEY_WRITE | _wow_flag(module))


def _open_key(path):
    module = _reg()
    if module is None:
        raise OSError("registry unavailable")
    return module.OpenKey(module.HKEY_CURRENT_USER, path, 0,
                          module.KEY_READ | _wow_flag(module))


def _delete_key(path):
    module = _reg()
    if module is None:
        raise OSError("registry unavailable")
    try:
        module.DeleteKeyEx(module.HKEY_CURRENT_USER, path,
                           _wow_flag(module), 0)
    except AttributeError:
        module.DeleteKey(module.HKEY_CURRENT_USER, path)


def _set_value(key, name, value):
    module = _reg()
    if module is None:
        raise OSError("registry unavailable")
    module.SetValueEx(key, name, 0, module.REG_SZ, value)


# ----------------------------------------------------------------------
# 公开 API
# ----------------------------------------------------------------------

def command_for(exe_path):
    """拼出注册表里的命令行。"""
    return '"%s" %s "%%1"' % (exe_path, ARG_FLAG)


def install_send_to_phone(exe_path):
    """写入右键菜单；成功 True。非 Windows / 非法路径返回 False。"""
    if not IS_WINDOWS:
        return False
    if not isinstance(exe_path, str) or not exe_path.strip():
        _log("右键菜单：exe 路径为空")
        return False
    path = os.path.abspath(os.path.expanduser(exe_path.strip()))
    if not (path.lower().endswith(".exe") or os.path.isfile(path)):
        _log("右键菜单：路径不像可执行文件: " + path)
        return False
    try:
        with _create_key(KEY_PATH) as key:
            _set_value(key, "", DISPLAY_NAME)
            _set_value(key, "Icon", path)
            _set_value(key, "MultiSelectModel", MULTI_SELECT_MODEL)
        with _create_key(COMMAND_PATH) as key:
            _set_value(key, "", command_for(path))
    except Exception as exc:
        _log("右键菜单：写入失败 %s" % (exc,))
        return False
    return True


def uninstall_send_to_phone():
    """删除整棵键；成功或本来不存在都返回 True，非 Windows 返回 False。"""
    if not IS_WINDOWS:
        return False
    ok = True
    for path in (COMMAND_PATH, KEY_PATH):
        try:
            _delete_key(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            # winerror=2 表示键本来就不存在，视为删除成功
            if getattr(exc, "winerror", None) == 2:
                continue
            _log("右键菜单：删除 %s 失败 %s" % (path, exc))
            ok = False
        except Exception as exc:
            _log("右键菜单：删除 %s 失败 %s" % (path, exc))
            ok = False
    return ok


def is_installed():
    """右键菜单是否已存在；非 Windows 返回 False。"""
    if not IS_WINDOWS:
        return False
    try:
        with _open_key(KEY_PATH):
            return True
    except Exception:
        return False


def is_send_to_phone_argv(argv=None):
    """主程序用：判断本次启动是否由右键菜单触发。"""
    args = list(sys.argv[1:] if argv is None else argv)
    return ARG_FLAG in args


def extract_send_paths(argv=None):
    """从命令行里取出 ``--send-to-phone`` 后面的文件路径列表。"""
    args = list(sys.argv[1:] if argv is None else argv)
    out = []
    index = 0
    while index < len(args):
        if args[index] == ARG_FLAG:
            if index + 1 < len(args):
                out.append(args[index + 1])
                index += 2
                continue
        index += 1
    return out
