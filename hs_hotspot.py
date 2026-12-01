# -*- coding: utf-8 -*-
"""hs_hotspot -- Windows 移动热点控制（纯系统自带 PowerShell + WinRT）。

不引入第三方依赖：
  * 用 Windows PowerShell 5.1 调用 WinRT 的 NetworkOperatorTetheringManager；
  * 所有函数阻塞，调用方应放在后台线程（页面里用 run_async）。
"""

import os
import re
import secrets
import string
import subprocess
import tempfile

_CREATE_NO_WINDOW = 0x08000000

_SCRIPT = r'''
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$null = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
$null = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringAccessPointConfiguration,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]

$asTaskOp = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]

function AwaitOp($op, $type) {
  $task = $asTaskOp.MakeGenericMethod($type).Invoke($null, @($op))
  if (-not $task.Wait(25000)) { throw "WinRT 操作超时" }
  return $task.Result
}
function AwaitAction($action) {
  $task = $asTaskAction.Invoke($null, @($action))
  if (-not $task.Wait(25000)) { throw "WinRT 操作超时" }
}

$p = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
if ($null -eq $p) { "ERROR=没有可共享的上网连接"; exit 2 }
$m = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
if ($null -eq $m) { "ERROR=当前网卡不支持移动热点"; exit 3 }

"UPLINK=" + $p.NetworkAdapter.IanaInterfaceType
"MAX=" + $m.MaxClientCount

$op = "__OP__"
if ($op -eq "probe") {
  "STATE=" + $m.TetheringOperationalState
  $cfg = $m.GetCurrentAccessPointConfiguration()
  if ($null -ne $cfg) {
    "SSID=" + $cfg.Ssid
    "PASS=" + $cfg.Passphrase
  }
} elseif ($op -eq "start") {
  $cfg = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringAccessPointConfiguration]::new()
  $cfg.Ssid = "__SSID__"
  $cfg.Passphrase = "__PASS__"
  AwaitAction($m.ConfigureAccessPointAsync($cfg))
  $res = AwaitOp ($m.StartTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
  "STATUS=" + $res.Status
  if ($res.Status.ToString() -ne "Success") {
    "ERROR=" + $res.AdditionalErrorMessage
    exit 4
  }
  "STATE=" + $m.TetheringOperationalState
  "SSID=" + $m.GetCurrentAccessPointConfiguration().Ssid
} elseif ($op -eq "stop") {
  $res = AwaitOp ($m.StopTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
  "STATUS=" + $res.Status
  "STATE=" + $m.TetheringOperationalState
}
"OK=1"
'''


def _esc(value):
    return str(value or "").replace("'", "''")


def _run(op, ssid="", pwd=""):
    script = (_SCRIPT.replace("__OP__", op)
              .replace("__SSID__", _esc(ssid))
              .replace("__PASS__", _esc(pwd)))
    fd, path = tempfile.mkstemp(prefix="hs_hotspot_", suffix=".ps1")
    os.close(fd)
    try:
        # PowerShell 5 需要 BOM 才能正确识别 UTF-8 脚本
        with open(path, "w", encoding="utf-8-sig", newline="\n") as f:
            f.write(script)
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", path],
            capture_output=True, text=True, timeout=45,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        result = parse_output(out)
        result["exit"] = proc.returncode
        return result
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "调用系统热点接口超时"}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        try:
            os.remove(path)
        except Exception:
            pass


def parse_output(text):
    """解析 PowerShell 输出的 KEY=VALUE 行。"""
    data = {"ok": False}
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().upper()
        value = value.strip()
        if not key:
            continue
        if key == "OK":
            data["ok"] = value == "1"
        elif key == "STATE":
            data["state"] = value
        elif key == "UPLINK":
            try:
                data["uplink"] = int(value)
            except Exception:
                pass
        elif key == "MAX":
            try:
                data["max_clients"] = int(value)
            except Exception:
                pass
        elif key == "SSID":
            data["ssid"] = value
        elif key == "PASS":
            data["password"] = value
        elif key == "STATUS":
            data["status"] = value
        elif key == "ERROR":
            data["error"] = value
    return data


def probe():
    """探测热点能力；返回 {ok, state, uplink, max_clients, ssid, error}"""
    if os.name != "nt":
        return {"ok": False, "error": "仅支持 Windows"}
    return _run("probe")


def start(ssid=None, password=None):
    """开启移动热点。ssid/password 为空时自动生成随机值。"""
    ssid = ssid or ("HeShu-HS-" + secrets.token_hex(2).upper())
    if password is None:
        alphabet = string.ascii_letters + string.digits
        password = "".join(secrets.choice(alphabet) for _ in range(12))
    res = _run("start", ssid, password)
    res["ssid"] = res.get("ssid") or ssid
    res["password"] = password
    return res


def stop():
    """关闭移动热点。"""
    return _run("stop")


def uplink_is_wifi(uplink):
    """IanaInterfaceType=71 表示 IEEE 802.11（Wi-Fi）。"""
    try:
        return int(uplink) == 71
    except Exception:
        return False
