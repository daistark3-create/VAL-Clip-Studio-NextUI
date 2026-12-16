# -*- coding: utf-8 -*-
"""audio_play.py —— 预览播放时的音频播放器（Windows waveOut，纯 ctypes）。

只负责「播放时能听到声音」和「音量大小」，不改动任何文件；
导出片段仍然用 ffmpeg -c copy，音量和录制的原始响度完全一致。

用法：
    p = PCMPlayer()
    p.play(ffmpeg, path, start_seconds)
    p.set_volume(0.0 ~ 1.0)
    p.stop()
"""
from __future__ import annotations

import ctypes
import subprocess
import threading
import time
from ctypes import wintypes as wt

try:
    import audioop                      # 3.12 仍有；没有就退化为纯 Python
except Exception:
    audioop = None

winmm = ctypes.windll.winmm
CREATE_NO_WINDOW = 0x08000000
WAVE_MAPPER = -1
WHDR_DONE = 0x00000001
WHDR_PREPARED = 0x00000002


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", ctypes.c_ushort),
                ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_uint32),
                ("nAvgBytesPerSec", ctypes.c_uint32),
                ("nBlockAlign", ctypes.c_ushort),
                ("wBitsPerSample", ctypes.c_ushort),
                ("cbSize", ctypes.c_ushort)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_void_p),
                ("dwBufferLength", ctypes.c_uint32),
                ("dwBytesRecorded", ctypes.c_uint32),
                ("dwUser", ctypes.c_size_t),
                ("dwFlags", ctypes.c_uint32),
                ("dwLoops", ctypes.c_uint32),
                ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_size_t)]


winmm.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint, ctypes.c_void_p,
                              ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint]
winmm.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]
winmm.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), ctypes.c_uint]


class PCMPlayer:
    """一边拉 ffmpeg 的 PCM，一边喂给声卡；音量只作用在内存里的采样上。"""

    CHUNK = 0.05            # 每块 50ms：缓冲小，改音量几乎立刻听得到
    BUFFERS = 3             # 最多排队 3 块 ≈ 150ms

    def __init__(self):
        self.volume = 0.8
        self.proc = None
        self._hwo = None
        self._thread = None
        self._running = False
        self._rate = 48000
        self._ch = 2

    # ---- 内部 ----
    def _open_device(self):
        fmt = WAVEFORMATEX(wFormatTag=1,                      # PCM
                           nChannels=self._ch,
                           nSamplesPerSec=self._rate,
                           wBitsPerSample=16,
                           cbSize=0)
        fmt.nBlockAlign = self._ch * 2
        fmt.nAvgBytesPerSec = self._rate * fmt.nBlockAlign
        hwo = ctypes.c_void_p()
        hr = winmm.waveOutOpen(ctypes.byref(hwo), WAVE_MAPPER, ctypes.byref(fmt), 0, 0, 0)
        if hr != 0:
            return None
        return hwo

    def _scale(self, data):
        v = max(0.0, min(1.0, self.volume))
        if v >= 0.999:
            return data
        if audioop is not None:
            try:
                return audioop.mul(data, 2, v)
            except Exception:
                pass
        import array
        a = array.array("h")
        a.frombytes(data[: len(data) // 2 * 2])
        for i in range(len(a)):
            a[i] = int(a[i] * v)
        return a.tobytes()

    def _feeder(self, hwo):
        chunk_bytes = int(self._rate * self._ch * 2 * self.CHUNK)
        headers = []
        bufs = []
        try:
            while self._running and self.proc is not None:
                # 先回收已播完的缓冲
                free = None
                for h, b in list(zip(headers, bufs)):
                    if h.dwFlags & WHDR_DONE:
                        free = (h, b)
                        headers.remove(h)
                        bufs.remove(b)
                        winmm.waveOutUnprepareHeader(hwo, ctypes.byref(h), ctypes.sizeof(WAVEHDR))
                        break
                if free is None and len(headers) >= self.BUFFERS:
                    time.sleep(0.01)
                    continue
                data = self.proc.stdout.read(chunk_bytes)
                if not data:
                    break
                if len(data) % 4:
                    data = data[: len(data) // 4 * 4]
                data = self._scale(data)
                buf = ctypes.create_string_buffer(data, len(data))
                hdr = WAVEHDR(lpData=ctypes.cast(buf, ctypes.c_void_p),
                              dwBufferLength=len(data))
                winmm.waveOutPrepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                winmm.waveOutWrite(hwo, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                headers.append(hdr)
                bufs.append(buf)
            # 等剩下的播完
            t0 = time.time()
            while headers and time.time() - t0 < 5:
                if all(h.dwFlags & WHDR_DONE for h in headers):
                    break
                time.sleep(0.05)
        except Exception:
            pass
        finally:
            try:
                winmm.waveOutReset(hwo)
                winmm.waveOutClose(hwo)
            except Exception:
                pass

    # ---- 对外 ----
    def play(self, ffmpeg, path, start=0.0, rate=48000, channels=2):
        self.stop()
        self._rate, self._ch = rate, channels
        hwo = self._open_device()
        if hwo is None:
            return False
        self._hwo = hwo
        try:
            self.proc = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}",
                 "-i", path, "-vn", "-f", "s16le", "-ar", str(rate), "-ac", str(channels),
                 "pipe:1"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW)
        except Exception:
            try:
                winmm.waveOutClose(hwo)
            except Exception:
                pass
            self._hwo = None
            return False
        self._running = True
        self._thread = threading.Thread(target=self._feeder, args=(hwo,), daemon=True)
        self._thread.start()
        return True

    def set_volume(self, v):
        self.volume = max(0.0, min(1.0, float(v)))

    def stop(self):
        """停止播放：立即返回，进程回收和声卡关闭交给后台线程，避免拖慢界面。"""
        self._running = False
        p, self.proc = self.proc, None
        if p is not None:
            def _cleanup(proc):
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
            threading.Thread(target=_cleanup, args=(p,), daemon=True).start()
        # 不在这里 join：喂数据线程会在 stdout 关闭后自己退出并关闭声卡设备
