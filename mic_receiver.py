# -*- coding: utf-8 -*-
r"""
手机麦克风 · PC 端接收与播放引擎

做一件事
--------
把手机传上来的 PCM 音频**实时**播放到电脑的音频输出设备，不落盘。

如何变成"麦克风"
----------------
Windows 不允许用户态凭空造一个麦克风设备（WO Mic 靠的是自带内核驱动）。
所以这里自动找一条现成通路：
  · 优先虚拟声卡：播放到 "CABLE Input"，其它软件选 "CABLE Output"
  · 否则立体声混音：播放到与该混音同厂商的扬声器，其它软件选「立体声混音」
两者都不存在时提示用户装 VB-Cable 或启用立体声混音。

技术实现
--------
用 ctypes 调 Windows 的 winmm（waveOut 系列）做流式播放。
之所以不用 WASAPI：WASAPI 需要 COM 接口定义，在纯标准库 + ctypes 下代码量会翻几倍，
而 waveOut 对"低延迟播放一段 PCM 流"这个需求完全够用。

关键细节
--------
  · WAVEHDR 在 64 位下的字段顺序与填充必须准确，否则 waveOutWrite 会失败
  · 缓冲区写完后必须 waveOutUnprepareHeader 才能释放，否则内存泄漏
  · 用一个"待回收列表"定期清理已播放完的 header（WHDR_DONE）
"""

import re
import ctypes
import threading
import time
from ctypes import wintypes
from datetime import datetime


# ==================== winmm 绑定 ====================

_winmm = ctypes.windll.winmm

WAVE_MAPPER = -1
WAVE_FORMAT_PCM = 0x0001
WHDR_DONE = 0x00000001


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
    ]


class WAVEOUTCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.DWORD),
        ("szPname", wintypes.WCHAR * 32),
        ("dwFormats", wintypes.DWORD),
        ("wChannels", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


_winmm.waveOutGetNumDevs.restype = wintypes.UINT
_winmm.waveOutGetDevCapsW.argtypes = [ctypes.c_void_p,
                                      ctypes.POINTER(WAVEOUTCAPS),
                                      wintypes.UINT]
_winmm.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p),
                               wintypes.UINT,
                               ctypes.POINTER(WAVEFORMATEX),
                               ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
_winmm.waveOutPrepareHeader.argtypes = [ctypes.c_void_p,
                                        ctypes.POINTER(WAVEHDR), wintypes.UINT]
_winmm.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(WAVEHDR), wintypes.UINT]
_winmm.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR),
                                wintypes.UINT]
_winmm.waveOutReset.argtypes = [ctypes.c_void_p]
_winmm.waveOutClose.argtypes = [ctypes.c_void_p]


def list_output_devices():
    """
    枚举音频输出设备。
    返回 [{"index": i, "name": "扬声器 (Realtek)"}]
    说明：设备索引会随插拔变化，因此界面上要显示名称让人选。
    """
    devices = []
    try:
        count = _winmm.waveOutGetNumDevs()
    except Exception:
        return devices
    for i in range(count):
        caps = WAVEOUTCAPS()
        try:
            rc = _winmm.waveOutGetDevCapsW(ctypes.c_void_p(i),
                                           ctypes.byref(caps),
                                           ctypes.sizeof(caps))
            if rc == 0:
                devices.append({"index": i, "name": caps.szPname})
        except Exception:
            continue
    return devices


def find_device_index(keyword):
    """按名称关键字查找设备索引，找不到返回 None"""
    if not keyword:
        return None
    low = str(keyword).lower()
    for d in list_output_devices():
        if low in d["name"].lower():
            return d["index"]
    return None


# ==================== 输入设备 / 虚拟麦克风通路 ====================

class WAVEINCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.DWORD),
        ("szPname", wintypes.WCHAR * 32),
        ("dwFormats", wintypes.DWORD),
        ("wChannels", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
    ]


_winmm.waveInGetNumDevs.restype = wintypes.UINT
_winmm.waveInGetDevCapsW.argtypes = [ctypes.c_void_p,
                                     ctypes.POINTER(WAVEINCAPS),
                                     wintypes.UINT]


def list_input_devices():
    """枚举录音（麦克风）设备。返回 [{"index": i, "name": "..."}]"""
    devices = []
    try:
        count = _winmm.waveInGetNumDevs()
    except Exception:
        return devices
    for i in range(count):
        caps = WAVEINCAPS()
        try:
            rc = _winmm.waveInGetDevCapsW(ctypes.c_void_p(i),
                                          ctypes.byref(caps),
                                          ctypes.sizeof(caps))
            if rc == 0:
                devices.append({"index": i, "name": caps.szPname})
        except Exception:
            continue
    return devices


# 虚拟声卡（能直接当麦克风用的驱动型设备）
CABLE_RENDER_HINTS = ("cable input", "vb-audio", "voicemeeter input",
                      "virtual audio cable", "virtual cable", "line 1 (virtual")
CABLE_MIC_HINTS = ("cable output", "vb-audio", "voicemeeter output",
                   "virtual audio cable", "virtual cable", "line 1 (virtual")
# 立体声混音：录的是电脑正在播放的声音，零安装就能当麦克风
STEREO_MIX_HINTS = ("立体声混音", "stereo mix", "what u hear", "wave out mix",
                    "混音 (", "混音(")


def _vendor_of(name):
    """取名字最后一对括号里的厂商标识：'立体声混音 (Realtek(R) Audio)' -> 'Realtek(R) Audio'"""
    s = str(name or "")
    m = re.search(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*$", s)
    return m.group(1).strip() if m else ""


def detect_mic_route():
    """
    找出"把手机声音变成麦克风"的最佳通路。

    返回
    ----
    {
      "kind": "cable" | "stereo_mix" | "none",
      "render": {"index": i, "name": "..."} | None,   # 声音该播到哪个输出设备
      "mic": "CABLE Output (...)" | "立体声混音 (...)",  # 其它软件该选哪个麦克风
      "needs_confirmation": bool,   # stere mix 回退必须用户显式确认
      "note": "给用户看的说明"
    }

    优先级
    ------
    1. 虚拟声卡（VB-Cable / VoiceMeeter 等）：声音只在软件间流动，不外放、不混入系统其它声音
    2. 立体声混音：把声音播到同厂商的扬声器，其它软件选「立体声混音」采集
       （零安装，但会把电脑上的其它声音一起录进去，并且会外放）
    """
    outs = list_output_devices()
    ins = list_input_devices()

    render = None
    for d in outs:
        low = d["name"].lower()
        if any(h in low for h in CABLE_RENDER_HINTS):
            render = d
            break
    mic_name = ""
    for d in ins:
        low = d["name"].lower()
        if any(h in low for h in CABLE_MIC_HINTS):
            mic_name = d["name"]
            break
    if render and mic_name:
        return {
            "kind": "cable",
            "render": render,
            "mic": mic_name,
            "needs_confirmation": False,
            "note": "声音直接进入虚拟声卡。其它软件把麦克风选成「%s」即可，不会外放。" % mic_name,
        }

    # 立体声混音
    mix = None
    for d in ins:
        low = d["name"].lower()
        if any(h in low for h in STEREO_MIX_HINTS):
            mix = d
            break
    if mix:
        vendor = _vendor_of(mix["name"])
        target = None
        if vendor:
            for d in outs:
                if vendor.lower() in d["name"].lower():
                    target = d
                    if "扬声器" in d["name"] or "speaker" in d["name"].lower():
                        break
        if target is None:
            for d in outs:
                if "扬声器" in d["name"] or "speaker" in d["name"].lower():
                    target = d
                    break
        if target is None and outs:
            target = outs[0]
        if target:
            return {
                "kind": "stereo_mix",
                "render": target,
                "mic": mix["name"],
                "needs_confirmation": True,
                "note": ("声音会播到「%s」，其它软件把麦克风选成「%s」即可。"
                         "注意：这条路会把电脑上其它声音一起录进去，并且会外放，"
                         "必须由用户显式确认后才能使用。"
                         % (target["name"], mix["name"])),
            }

    womic = [d["name"] for d in ins if "wo mic" in d["name"].lower()]
    note = "没有找到虚拟声卡或「立体声混音」。"
    if womic:
        note += ("检测到「%s」，但它只能由 WO Mic 客户端写入，本程序无法直接使用；"
                 "请安装 VB-Cable 虚拟声卡，或启用「立体声混音」。" % womic[0])
    else:
        note += "可安装 VB-Cable 虚拟声卡（免费），或在声音设置里启用「立体声混音」。"
    return {"kind": "none", "render": None, "mic": "",
            "needs_confirmation": False, "note": note}


# ==================== 流式播放器 ====================

class _WaveOutPlayer:
    """
    极简流式播放器：把 PCM 分块塞给 waveOut。

    waveOut 的模型是"提交缓冲区 → 播完置 WHDR_DONE"，
    所以这里维护 pending 列表，每次写新数据前先回收已完成的。
    """

    def __init__(self, device_index, rate, channels, bits=16):
        self.ok = False
        self.handle = ctypes.c_void_p()
        self.rate = rate
        self.channels = channels
        self.bits = bits
        self.block_align = channels * bits // 8
        self._pending = []
        self._lock = threading.Lock()
        self._error = ""

        wfx = WAVEFORMATEX()
        wfx.wFormatTag = WAVE_FORMAT_PCM
        wfx.nChannels = channels
        wfx.nSamplesPerSec = rate
        wfx.wBitsPerSample = bits
        wfx.nBlockAlign = self.block_align
        wfx.nAvgBytesPerSec = rate * self.block_align
        wfx.cbSize = 0

        dev = WAVE_MAPPER if device_index is None else int(device_index)
        rc = _winmm.waveOutOpen(ctypes.byref(self.handle), dev,
                                ctypes.byref(wfx), None, None, 0)
        if rc != 0:
            self._error = "waveOutOpen 失败，错误码 %d（设备可能被独占）" % rc
            return
        self.ok = True

    def _recycle(self):
        """回收已播放完的缓冲区"""
        alive = []
        for (hdr, buf) in self._pending:
            if hdr.dwFlags & WHDR_DONE:
                try:
                    _winmm.waveOutUnprepareHeader(self.handle,
                                                  ctypes.byref(hdr),
                                                  ctypes.sizeof(hdr))
                except Exception:
                    pass
            else:
                alive.append((hdr, buf))
        self._pending = alive

    def write(self, pcm: bytes):
        if not self.ok or not pcm:
            return False
        try:
            with self._lock:
                self._recycle()
                # 缓冲区过多说明播放端跟不上，丢弃最旧的避免内存堆积
                while len(self._pending) > 12:
                    hdr, buf = self._pending.pop(0)
                    try:
                        _winmm.waveOutUnprepareHeader(self.handle,
                                                      ctypes.byref(hdr),
                                                      ctypes.sizeof(hdr))
                    except Exception:
                        pass
                buf = ctypes.create_string_buffer(pcm, len(pcm))
                hdr = WAVEHDR()
                hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
                hdr.dwBufferLength = len(pcm)
                if _winmm.waveOutPrepareHeader(self.handle, ctypes.byref(hdr),
                                               ctypes.sizeof(hdr)) != 0:
                    return False
                if _winmm.waveOutWrite(self.handle, ctypes.byref(hdr),
                                       ctypes.sizeof(hdr)) != 0:
                    return False
                self._pending.append((hdr, buf))
            return True
        except Exception:
            return False

    def close(self):
        if not self.ok:
            return
        self.ok = False
        try:
            _winmm.waveOutReset(self.handle)
        except Exception:
            pass
        with self._lock:
            for (hdr, buf) in self._pending:
                try:
                    _winmm.waveOutUnprepareHeader(self.handle,
                                                  ctypes.byref(hdr),
                                                  ctypes.sizeof(hdr))
                except Exception:
                    pass
            self._pending = []
        try:
            _winmm.waveOutClose(self.handle)
        except Exception:
            pass

    def error(self):
        return self._error


# ==================== 接收会话 ====================

class MicSession:
    """一次"手机麦克风"录音会话"""

    def __init__(self, rate=16000, channels=1, bits=16,
                 save_dir=None, output_device=None):
        self.rate = int(rate or 16000)
        self.channels = int(channels or 1)
        self.bits = int(bits or 16)
        self.output_device = output_device

        self.started_at = datetime.now()
        self.bytes_received = 0
        self.frames = 0
        self.playing = False
        self.player = None
        self._cond = threading.Condition()
        self._error = ""

        # 抖动缓冲：先攒约 120ms 再播放，用一点延迟换连续的声音。
        # 网络抖动（Wi-Fi 省电、路由排队）时不会立刻把声卡饿死。
        self._jitter = bytearray()
        self._block_align = self.channels * self.bits // 8
        self._bytes_per_sec = max(1, self.rate * self._block_align)
        self._preroll = max(self._block_align,
                            int(self._bytes_per_sec * 0.12))
        self._max_buffer = max(self._preroll * 4,
                               int(self._bytes_per_sec * 0.6))
        self._frame_bytes = max(self._block_align,
                                int(self._bytes_per_sec * 0.04))
        self._last_feed = 0.0
        self._primed = False
        self._feeder = None
        self._feeder_stop = False

    def open(self):
        """只做实时播放：声音不落盘"""
        if self.output_device is not None:
            idx = self.output_device
            if isinstance(idx, str):
                idx = find_device_index(idx)
            if idx is None:
                self._error = "找不到指定的输出设备"
            else:
                p = _WaveOutPlayer(idx, self.rate, self.channels, self.bits)
                if p.ok:
                    self.player = p
                    self.playing = True
                    self._start_feeder()
                else:
                    self._error = p.error()
        return True

    def _start_feeder(self):
        if self._feeder is not None or self.player is None:
            return
        self._feeder_stop = False
        t = threading.Thread(target=self._feed_loop, name="hs-mic-play",
                             daemon=True)
        self._feeder = t
        t.start()

    def _stop_feeder(self):
        t = self._feeder
        if t is None:
            return
        if t is threading.current_thread():
            self._feeder = None
            return
        with self._cond:
            self._feeder_stop = True
            self._cond.notify_all()
        try:
            t.join(timeout=1.0)
        except Exception:
            pass
        self._feeder = None

    def _feed_loop(self):
        """按实时速率从抖动缓冲取数据写声卡，避免来一帧写一帧造成卡顿"""
        next_write = time.monotonic()
        while True:
            with self._cond:
                if self._feeder_stop:
                    return
                if not self._primed:
                    if len(self._jitter) < self._preroll:
                        self._cond.wait(0.05)
                        continue
                    self._primed = True
                    next_write = time.monotonic()
                if len(self._jitter) < self._frame_bytes:
                    last = self._last_feed
                    self._cond.wait(0.03)
                    if (len(self._jitter) < self._preroll
                            and time.monotonic() - last > 0.4):
                        # 断流超过 0.4 秒：下次重新预缓冲，避免半帧半帧地播
                        self._primed = False
                    continue
                data = bytes(self._jitter[:self._frame_bytes])
                del self._jitter[:self._frame_bytes]
                backlog = len(self._jitter)
                player = self.player
            if player is not None:
                player.write(data)
            now = time.monotonic()
            if backlog > int(self._bytes_per_sec * 0.35):
                # 积压过多说明网络在补发旧音频：不再等待，尽快追上
                next_write = now
            else:
                next_write += self._frame_bytes / float(self._bytes_per_sec)
                delay = next_write - now
                if delay > 0:
                    time.sleep(min(delay, 0.08))

    def switch_output(self, device_index):
        """
        运行中切换输出设备：关掉旧播放器并按新设备重开。
        device_index 为 None 表示停止输出（不修改已接收的数据统计）。
        """
        self._stop_feeder()
        with self._cond:
            if self.player:
                self.player.close()
                self.player = None
            self.playing = False
            self._error = ""
            if device_index is None:
                return True, ""
            p = _WaveOutPlayer(device_index, self.rate, self.channels, self.bits)
            if p.ok:
                self.player = p
                self.playing = True
                self._jitter.clear()
                self._primed = False
            else:
                self._error = p.error()
                return False, self._error
        self._start_feeder()
        return True, ""

    def feed(self, pcm):
        """喂入一段 PCM 数据；由播放线程按实时节奏交给声卡"""
        if not pcm:
            return
        with self._cond:
            self.bytes_received += len(pcm)
            self.frames += len(pcm) // max(1, self.channels * self.bits // 8)
            if not self.player:
                return
            self._jitter.extend(pcm)
            self._last_feed = time.monotonic()
            if len(self._jitter) > self._max_buffer:
                # 缓冲过大说明播放端落后：丢掉最旧的数据，控制延迟
                del self._jitter[:len(self._jitter) - self._max_buffer]
            self._cond.notify_all()

    def close(self):
        self._stop_feeder()
        with self._cond:
            self._jitter.clear()
            if self.player:
                self.player.close()
                self.player = None
                self.playing = False
        return self.summary()

    def audio_seconds(self):
        """按已收到的音频字节数换算时长（不能用墙上时间：网络抖动会造成误判）"""
        bps = max(1, self.rate * self.channels * (self.bits // 8))
        return round(self.bytes_received / float(bps), 1)

    def summary(self):
        return {
            "seconds": self.audio_seconds(),
            "bytes": self.bytes_received,
            "playing": self.playing,
            "error": self._error,
        }


class MicEngine:
    """
    手机麦克风总管：管理会话、提供设备列表。
    LinkService 收到 mic_start / 二进制帧 / mic_stop 时调用它。
    """

    def __init__(self, progress_callback=None):
        self.progress_callback = progress_callback
        self.session = None
        self.history = []           # 完成的录音记录
        self.output_device = "auto"  # "auto" / None(仅保存) / 设备名 / 索引
        self.stereo_mix_confirmed = False   # 立体声混音回退必须显式确认
        self.route = {"kind": "none", "render": None, "mic": "",
                      "needs_confirmation": False, "note": ""}
        self.route = detect_mic_route()

    def devices(self):
        return list_output_devices()

    def mic_targets(self):
        """其它软件可以选来当麦克风的设备名（供界面提示）"""
        return [d["name"] for d in list_input_devices()]

    def refresh_route(self):
        self.route = detect_mic_route()
        return self.route

    def confirm_stereo_mix(self, approved=True):
        """
        PC 端二次确认：没有虚拟声卡时，是否允许回退到「立体声混音」。
        不调用则默认禁止回退，声音只保存不输出到声卡。
        """
        self.stereo_mix_confirmed = bool(approved)
        # 已经开始的会话要立刻按新选择切换输出，否则用户点了「是」仍然没声音
        session = self.session
        if session is not None:
            try:
                ok, err = session.switch_output(self._resolve_render())
            except Exception:
                ok, err = False, ""
            if not ok and err:
                return False, "已保存确认，但切换声卡失败：%s" % err
        if self.stereo_mix_confirmed:
            return True, "已确认允许立体声混音回退（外放且会混入电脑其它声音）"
        return True, "已撤销立体声混音授权，声音将不再输出到该设备"

    def mic_relay_status(self):
        """常驻转播状态 API：供主控在界面上持续显示"""
        route = self.route or {}
        return {
            "active": self.session is not None,
            "playing": bool(self.session and self.session.playing),
            "output_device": self.output_device,
            "route_kind": route.get("kind", "none"),
            # 用户已经确认过立体声混音后，不再反复询问
            "needs_confirmation": (bool(route.get("needs_confirmation"))
                                   and not self.stereo_mix_confirmed),
            "stereo_mix_confirmed": self.stereo_mix_confirmed,
            "mic_target": route.get("mic", ""),
            "note": route.get("note", ""),
        }

    def set_output_device(self, device):
        """
        device 取值：
          "auto"  自动选最佳虚拟麦克风通路（默认）
          None    不输出声音
          名称/索引 指定输出设备

        手机麦克风正在传输时切换也会立即生效，不需要先断开再重连。
        """
        if isinstance(device, str) and device != "auto":
            if find_device_index(device) is None:
                return False, "找不到输出设备「%s」，请重新选择" % device

        self.output_device = device
        if device == "auto":
            note = self.refresh_route().get("note", "")
            msg = note or "已切换为自动选择输出"
        elif device is None:
            msg = "已切换为不输出：手机声音不会送到电脑声卡"
        else:
            msg = "已切换输出设备：%s" % device

        session = self.session
        if session is not None:
            ok, err = session.switch_output(self._resolve_render())
            if not ok:
                return False, "选择已保存，但实时切换失败：%s" % err
            msg += "（已实时生效）"
            if device == "auto" and session.playing:
                target = (self.route or {}).get("mic", "")
                if target:
                    msg += "；其它软件把麦克风选成「%s」" % target
        return True, msg

    def _resolve_render(self):
        """把 output_device 解析成 waveOut 设备索引；None 表示不播放"""
        dev = self.output_device
        if dev is None:
            return None
        if dev == "auto":
            if not self.route or self.route.get("kind") == "none":
                self.refresh_route()
            if ((self.route or {}).get("kind") == "stereo_mix"
                    and not self.stereo_mix_confirmed):
                # 默认禁止自动回退到立体声混音：必须显式确认
                return None
            r = (self.route or {}).get("render")
            return r["index"] if r else None
        if isinstance(dev, str):
            return find_device_index(dev)
        return int(dev)

    def start(self, rate=16000, channels=1, bits=16):
        if self.session is not None:
            self.stop()
        idx = self._resolve_render()
        s = MicSession(rate=rate, channels=channels, bits=bits,
                       output_device=idx)
        if not s.open():
            return False, s._error
        self.session = s
        msg = "手机麦克风已接入"
        if s.playing:
            target = ""
            if self.output_device == "auto":
                target = (self.route or {}).get("mic", "")
            if target:
                msg += "：其它软件把麦克风选成「%s」即可" % target
            else:
                msg += "：声音实时输出到声卡"
        elif s._error:
            msg += "（%s）" % s._error
        else:
            note = (self.route or {}).get("note", "")
            msg += "；但声音没有输出" + ("：" + note if note else "")
        return True, msg

    def feed(self, pcm):
        if self.session is None:
            return False
        self.session.feed(pcm)
        return True

    def stop(self):
        if self.session is None:
            return False, "当前没有进行中的麦克风会话"
        info = self.session.close()
        self.history.append(info)
        if len(self.history) > 100:
            self.history = self.history[-100:]
        self.session = None
        return True, "麦克风已断开，共 %.1f 秒" % info["seconds"]

    def is_active(self):
        return self.session is not None

    def status(self):
        if self.session is None:
            out = {"active": False, "devices": self.devices(),
                   "route": self.route, "mic_targets": self.mic_targets()}
            out.update(self.mic_relay_status())
            return out
        s = self.session
        out = {
            "active": True,
            "seconds": s.audio_seconds(),
            "bytes": s.bytes_received,
            "playing": s.playing,
            "rate": s.rate,
            "devices": self.devices(),
            "route": self.route,
            "mic_targets": self.mic_targets(),
            "error": s._error,
        }
        out.update(self.mic_relay_status())
        return out
