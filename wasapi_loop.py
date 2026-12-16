# -*- coding: utf-8 -*-
"""wasapi_loop.py —— WASAPI 回环录音（ctypes，无第三方依赖）。

原理和 NVIDIA ShadowPlay 一样：用 WASAPI 的 loopback 标志打开「默认播放设备」，
就能录到系统正在播放的声音（QQ 音乐、游戏音效都算），不需要立体声混音或虚拟声卡。

用法：
    cap = LoopbackCapture(on_pcm)      # on_pcm(bytes) 收到 s16le PCM
    cap.start()
    ...
    cap.stop()
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import POINTER, byref, c_void_p, c_uint32, c_ubyte, c_ushort

ole32 = ctypes.windll.ole32
kernel32 = ctypes.windll.kernel32

CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
IID_IAudioClient = "{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}"
IID_IAudioCaptureClient = "{C8ADBD64-E71E-48A0-A4DE-185C395CD317}"

KSDATAFORMAT_SUBTYPE_PCM = "{00000001-0000-0010-8000-00aa00389b71}"
KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = "{00000003-0000-0010-8000-00aa00389b71}"

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
eRender, eConsole = 0, 0
CLSCTX_ALL = 0x17
COINIT_MULTITHREADED = 0x0


class GUID(ctypes.Structure):
    _fields_ = [("Data1", c_uint32),
                ("Data2", c_ushort),
                ("Data3", c_ushort),
                ("Data4", c_ubyte * 8)]


def guid(s):
    g = GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return g


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1                       # Windows 的 WAVEFORMATEX 是紧凑排列，不加对齐填充
    _fields_ = [("wFormatTag", c_ushort),
                ("nChannels", c_ushort),
                ("nSamplesPerSec", c_uint32),
                ("nAvgBytesPerSec", c_uint32),
                ("nBlockAlign", c_ushort),
                ("wBitsPerSample", c_ushort),
                ("cbSize", c_ushort)]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("Format", WAVEFORMATEX),
                ("wValidBitsPerSample", c_ushort),
                ("dwChannelMask", c_uint32),
                ("SubFormat", GUID)]


def _vtable(obj, index):
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
    return vtbl[index]


def _call(obj, index, restype, argtypes, *args):
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    fn = proto(_vtable(obj, index))
    return fn(obj, *args)


class LoopbackCapture(threading.Thread):
    """后台线程：把系统正在播放的声音转成 s16le PCM 交出去。"""

    def __init__(self, on_pcm=None, on_error=None):
        super().__init__(daemon=True)
        self.on_pcm = on_pcm or (lambda b: None)
        self.on_error = on_error or (lambda m: None)
        self.rate = 48000
        self.channels = 2
        self.bits = 16
        self._running = False
        self._ready = threading.Event()

    # ---- 内部 ----
    def _open(self):
        dev_enum = c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(guid(CLSID_MMDeviceEnumerator)), None,
                                    CLSCTX_ALL, ctypes.byref(guid(IID_IMMDeviceEnumerator)),
                                    ctypes.byref(dev_enum))
        if hr != 0:
            raise OSError(f"CoCreateInstance 失败 hr=0x{hr & 0xFFFFFFFF:08X}")
        device = c_void_p()
        # GetDefaultAudioEndpoint(3 是 EnumAudioEndpoints 之后的位置)
        hr = _call(dev_enum, 4, ctypes.c_long,
                   [ctypes.c_int, ctypes.c_int, POINTER(c_void_p)],
                   eRender, eConsole, byref(device))
        if hr != 0:
            raise OSError(f"GetDefaultAudioEndpoint 失败 hr=0x{hr & 0xFFFFFFFF:08X}")

        client = c_void_p()
        hr = _call(device, 3, ctypes.c_long,
                   [POINTER(GUID), ctypes.c_uint32, c_void_p, POINTER(c_void_p)],
                   byref(guid(IID_IAudioClient)), CLSCTX_ALL, None, byref(client))
        if hr != 0:
            raise OSError(f"Activate(IAudioClient) 失败 hr=0x{hr & 0xFFFFFFFF:08X}")

        fmt_ptr = c_void_p()
        hr = _call(client, 8, ctypes.c_long, [POINTER(c_void_p)], byref(fmt_ptr))
        if hr != 0:
            raise OSError(f"GetMixFormat 失败 hr=0x{hr & 0xFFFFFFFF:08X}")
        wf = ctypes.cast(fmt_ptr, POINTER(WAVEFORMATEX)).contents
        self.rate = wf.nSamplesPerSec
        self.channels = wf.nChannels
        self.bits = wf.wBitsPerSample
        # 判断是不是 32 位浮点：EXTENSIBLE 要看 SubFormat（IEEE_FLOAT 的 Data1 是 3）
        if wf.wFormatTag == 0xFFFE:
            ext = ctypes.cast(fmt_ptr, POINTER(WAVEFORMATEXTENSIBLE)).contents
            self._is_float = ext.SubFormat.Data1 == 3
        else:
            self._is_float = wf.wFormatTag == 3        # WAVE_FORMAT_IEEE_FLOAT

        # Initialize：共享模式 + 回环
        hr = _call(client, 3, ctypes.c_long,
                   [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong,
                    c_void_p, c_void_p],
                   AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK,
                   10000000, 0, fmt_ptr, None)      # 1 秒缓冲
        if hr != 0:
            raise OSError(f"Initialize(loopback) 失败 hr=0x{hr & 0xFFFFFFFF:08X}")

        cap = c_void_p()
        hr = _call(client, 14, ctypes.c_long, [POINTER(GUID), POINTER(c_void_p)],
                   byref(guid(IID_IAudioCaptureClient)), byref(cap))
        if hr != 0:
            raise OSError(f"GetService(IAudioCaptureClient) 失败 hr=0x{hr & 0xFFFFFFFF:08X}")

        hr = _call(client, 10, ctypes.c_long, [])       # Start
        if hr != 0:
            raise OSError(f"Start 失败 hr=0x{hr & 0xFFFFFFFF:08X}")
        self._client, self._capture = client, cap

    def _convert(self, data_ptr, frames):
        n = frames * self.channels
        if self._is_float:
            buf = ctypes.cast(data_ptr, POINTER(ctypes.c_float * n)).contents
            out = bytearray(n * 2)
            for i, v in enumerate(buf):
                s = int(max(-1.0, min(1.0, v)) * 32767)
                out[i * 2] = s & 0xFF
                out[i * 2 + 1] = (s >> 8) & 0xFF
            return bytes(out)
        # 16 位整数
        buf = ctypes.cast(data_ptr, POINTER(ctypes.c_short * n)).contents
        return bytes(ctypes.string_at(ctypes.byref(buf), n * 2))

    def run(self):
        try:
            ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        except Exception:
            pass
        try:
            self._open()
        except Exception as exc:
            self.on_error(str(exc))
            self._ready.set()
            return
        self._running = True
        self._ready.set()
        pkt = ctypes.c_uint32()
        ptr = c_void_p()
        frames = ctypes.c_uint32()
        flags = ctypes.c_uint32()
        devpos = ctypes.c_ulonglong()
        qpc = ctypes.c_ulonglong()
        try:
            while self._running:
                hr = _call(self._capture, 5, ctypes.c_long, [POINTER(c_uint32)], byref(pkt))
                if hr != 0:
                    break
                while pkt.value and self._running:
                    hr = _call(self._capture, 3, ctypes.c_long,
                               [POINTER(c_void_p), POINTER(c_uint32), POINTER(c_uint32),
                                POINTER(ctypes.c_ulonglong), POINTER(ctypes.c_ulonglong)],
                               byref(ptr), byref(frames), byref(flags), byref(devpos), byref(qpc))
                    if hr != 0:
                        break
                    try:
                        if flags.value & AUDCLNT_BUFFERFLAGS_SILENT:
                            n = frames.value * self.channels * 2
                            self.on_pcm(b"\x00" * n)
                        else:
                            self.on_pcm(self._convert(ptr, frames.value))
                    finally:
                        _call(self._capture, 4, ctypes.c_long, [c_uint32], frames.value)
                    hr = _call(self._capture, 5, ctypes.c_long, [POINTER(c_uint32)], byref(pkt))
                    if hr != 0:
                        break
                time.sleep(0.01)
        except Exception as exc:
            self.on_error(str(exc))
        finally:
            try:
                _call(self._client, 11, ctypes.c_long, [])      # Stop
            except Exception:
                pass

    def stop(self):
        self._running = False
        self.join(timeout=2.0)

    def wait_ready(self, timeout=3.0):
        return self._ready.wait(timeout)
