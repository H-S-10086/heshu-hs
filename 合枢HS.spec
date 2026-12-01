# -*- mode: python ; coding: utf-8 -*-
# 合枢 HS 打包配置。3.0 起 exe 文件名与产品名统一为合枢HS.exe；
# 旧名 C盘清理大师.exe 由安装器在首次迁移时卸载清理。
import os
import re

# 从源码自动推导 hiddenimports：新增模块不必再手工维护 spec 清单。
_SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
# 只扫描运行时代码目录；docs/tools/installer_output 等不参与打包。
_SKIP_DIRS = {"build", "dist", "tests", "__pycache__", "android",
              "docs", "tools", "installer_output", "site", ".github"}
_PY_SOURCES = []
for _root, _dirs, _files in os.walk(_SPEC_DIR):
    _dirs[:] = [d for d in _dirs if d not in _SKIP_DIRS]
    for _f in _files:
        if _f.endswith(".py"):
            _PY_SOURCES.append(os.path.join(_root, _f))

_MODULES = set()
for _path in _PY_SOURCES:
    try:
        with open(_path, "r", encoding="utf-8") as _fh:
            _text = _fh.read()
    except Exception:
        continue
    for _m in re.finditer(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", _text, re.M):
        _MODULES.add(_m.group(1))
# 页面与 hs_* 模块大多由导航表按名字动态导入，静态 import 正则扫不到；
# 直接把源码树中的每个模块名加入 hiddenimports，避免打包后出现“模块暂不可用”。
for _path in _PY_SOURCES:
    _rel = os.path.relpath(_path, _SPEC_DIR)
    _mod = _rel[:-3].replace(os.sep, ".")
    if _mod and _mod != "main":
        _MODULES.add(_mod)
for _extra in ("version", "hs_crypto", "hs_log", "hs_pathguard", "page_base"):
    _MODULES.add(_extra)
_hiddenimports = sorted(_MODULES)


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('rules/builtin_apps.json', 'rules')],
    hiddenimports=_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='合枢HS',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# onedir：安装版不再解压到 %TEMP%\_MEIxxxx，退出时不会出现
# “Failed to remove temporary directory” 警告，启动也更快。
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='合枢HS',
)
