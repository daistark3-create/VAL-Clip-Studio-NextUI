# -*- coding: utf-8 -*-
"""Valorant Clip Studio —— 无畏契约录像/剪辑/战绩（界面仿 EVO 浅色风格）

界面语言参考 EVO：浅灰背景 + 白色圆角卡片 + 红色主按钮 + 左侧图标侧边栏。
后端（ffmpeg 录制、热键打点、录像库、战绩、赛后 OCR 抓取）与原版一致。
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import launcher_ocr
import keyframes
import killfeed
import player
import agent_icons
import match_watch
import wasapi_loop
import wegame_client
import wegame_ui
import stats_ui
import obs_control

BASE = os.path.dirname(os.path.abspath(__file__))
VIDEO_DIR = os.path.join(BASE, "录像")
CLIP_DIR = os.path.join(BASE, "剪辑")
FFMPEG = os.path.join(BASE, "ffmpeg.exe")
CONFIG = os.path.join(BASE, "config.json")
STATS = os.path.join(BASE, "stats.json")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ValorantClipStudio"


def _autostart_cmd():
    py = os.path.join(BASE, "python", "pythonw.exe")
    script = os.path.join(BASE, "ValorantClipStudio.py")
    return f'"{py}" "{script}" --tray'


def autostart_enabled():
    """注册表里是否有我们的开机启动项。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def set_autostart(enable):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, _autostart_cmd())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass
MARKERS_SUFFIX = ".json"

GAME_PROC = "VALORANT-Win64-Shipping.exe"

# ---- EVO 浅色设计令牌 ----
BG = "#F6F6F3"
SIDE = "#EFEFEA"
CARD = "#FFFFFF"
BORDER = "#E4E6E9"
TEXT = "#17191E"
MUTED = "#5F6670"
ACCENT = "#E5484D"
ACCENT_DARK = "#D93636"
INFO = "#4C9AFF"
GOOD = "#1E7A52"
CHIP = "#EEF0F3"

FONT = "Microsoft YaHei UI"
MONO = "Consolas"

RESOLUTIONS = [
    ("1920x1080（1080p）", 1920, 1080),
    ("1440x1080（4:3）", 1440, 1080),
    ("2560x1440（2K）", 2560, 1440),
    ("1600x900", 1600, 900),
    ("1280x720（720p）", 1280, 720),
    ("3840x2160（4K）", 3840, 2160),
    ("原生分辨率", 0, 0),
]
FPS_CHOICES = [30, 60, 90, 120]
ENCODERS = [("NVIDIA NVENC（推荐）", "nvenc"), ("x264（CPU）", "x264")]

DEFAULT_CONFIG = {
    "resolution": 0,
    "fps": 60,
    "encoder": "nvenc",
    "bitrate_mbps": 20,
    "auto_record": True,
    "auto_capture_stats": False,
    "auto_killfeed": False,
    "player_name": "",
    "audio_mode": "both",          # off / mic / system / both
    "audio_mic_device": "",
    "audio_system_device": "",
}

AUDIO_MODES = [("关闭", "off"), ("麦克风", "mic"), ("系统声音", "system"), ("两者混音", "both")]

VK_F9 = 0x78
CREATE_NO_WINDOW = 0x08000000


def _supports_ddagrab():
    """本机 ffmpeg 是否支持 DXGI 桌面复制（比 gdigrab 快得多，游戏全屏也不掉帧）。"""
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-filters"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
                             timeout=10).stdout.decode("utf-8", "ignore")
        return "ddagrab" in out
    except Exception:
        return False


HAS_DDAGRAB = None
def has_ddagrab():
    global HAS_DDAGRAB
    if HAS_DDAGRAB is None:
        HAS_DDAGRAB = _supports_ddagrab()
    return HAS_DDAGRAB   # 让 ffmpeg 子进程不弹黑色控制台窗口

_AUDIO_CACHE = {"t": 0.0, "devs": []}


def list_audio_devices(refresh=False):
    """列出 DirectShow 音频采集设备名（缓存 60 秒，探测一次约 1 秒）。"""
    now = time.time()
    if not refresh and now - _AUDIO_CACHE["t"] < 60 and _AUDIO_CACHE["devs"]:
        return list(_AUDIO_CACHE["devs"])
    try:
        p = subprocess.run([FFMPEG, "-hide_banner", "-list_devices", "true",
                            "-f", "dshow", "-i", "dummy"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=CREATE_NO_WINDOW, timeout=10)
        text = (p.stderr or "") + (p.stdout or "")
    except Exception:
        return list(_AUDIO_CACHE["devs"])
    devs = []
    for line in text.splitlines():
        m = re.search(r'"(.+?)"\s+\(audio\)', line)
        if m:
            devs.append(m.group(1))
    _AUDIO_CACHE.update({"t": now, "devs": devs})
    return devs


def pick_audio_devices(cfg):
    """按音源模式挑出要录的设备名列表（可能为空）。"""
    mode = cfg.get("audio_mode", "both")
    if mode == "off":
        return []
    devs = list_audio_devices()
    if not devs:
        return []
    mic = cfg.get("audio_mic_device") or ""
    sysd = cfg.get("audio_system_device") or ""
    if mic not in devs:
        mic = next((d for d in devs if ("麦克风" in d or "Microphone" in d or "麦克风阵列" in d)), "")
    if sysd not in devs:
        sysd = next((d for d in devs
                     if any(k in d for k in ("CABLE Output", "立体声混音", "Stereo Mix", "Loopback", "混音"))), "")
    if mode == "mic":
        return [mic] if mic else []
    if mode == "system":
        return [sysd] if sysd else []
    return [d for d in (mic, sysd) if d]


def audio_devices_for(cfg):
    """录制时实际使用的设备（可能因为系统声音设备缺失而只剩麦克风）。"""
    return pick_audio_devices(cfg)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:   # utf-8-sig 兼容记事本保存的 BOM
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)           # 先写临时文件再替换，隐藏属性文件也能覆盖
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise
    try:
        import fileutil
        fileutil.hide_sidecar(path)      # 录像的附属 JSON 设为隐藏
    except Exception:
        pass


def ffmpeg_duration(path):
    try:
        p = subprocess.run([FFMPEG, "-hide_banner", "-i", path],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20,
                           creationflags=CREATE_NO_WINDOW)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", p.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def fmt_time(sec):
    sec = max(0, int(sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"


class Recorder:
    def __init__(self):
        self.proc = None
        self.path = None
        self.started_at = 0.0
        self.markers = []

    @property
    def running(self):
        if getattr(self, "backend", "ffmpeg") == "obs":
            return bool(getattr(self, "_obs_active", False))
        return self.proc is not None and self.proc.poll() is None

    def elapsed(self):
        return time.time() - self.started_at if self.running else 0.0

    def start(self, cfg):
        if self.running:
            return False, "已在录制中"
        os.makedirs(VIDEO_DIR, exist_ok=True)
        # 优先交给便携版 OBS（游戏捕获 + NVENC）；失败再回退内置 ffmpeg
        self.obs_error = ""
        if cfg.get("use_obs") is not False and obs_control.available():
            try:
                if self._start_with_obs(cfg):
                    return True, self.path
            except Exception as exc:
                self.obs_error = str(exc) or exc.__class__.__name__
                self.backend = "ffmpeg"
                self._obs_active = False
        self.backend = "ffmpeg"
        name = time.strftime("VAL_%Y%m%d_%H%M%S.mp4")
        out = os.path.join(VIDEO_DIR, name)
        w, h = RESOLUTIONS[cfg["resolution"]][1], RESOLUTIONS[cfg["resolution"]][2]
        fps = int(cfg["fps"])
        use_dda = has_ddagrab()
        if use_dda:
            args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"ddagrab=0:framerate={fps}:draw_mouse=1"]
            # ddagrab 输出 D3D11 帧，需下载到内存再编码
            chain = ["hwdownload", "format=bgra"]
        else:
            args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "gdigrab", "-framerate", str(fps), "-i", "desktop"]
            chain = []
        if w and h:
            chain.append(f"scale={w}:{h}:flags=fast_bilinear")
        chain.append("format=yuv420p")
        vf = ",".join(chain) if chain else None

        # 音频：麦克风走 dshow 直接进 mp4；系统声音走 WASAPI 回环，先写裸 PCM，
        # 停止后再混进 mp4（NVIDIA ShadowPlay 也是回环+麦克风混一条轨）
        mode = cfg.get("audio_mode", "off")
        mic_dev = ""
        want_system = mode in ("system", "both")
        if mode in ("mic", "both"):
            devs = audio_devices_for(cfg)
            mic_dev = devs[0] if devs else ""
        audio_idx = []
        if mic_dev:
            args += ["-f", "dshow", "-i", f"audio={mic_dev}"]
            audio_idx.append(1)

        if audio_idx:
            parts = []
            if vf:
                parts.append(f"[0:v]{vf}[v]")
            args += ["-filter_complex", ";".join(parts)] if parts else []
            args += ["-map", "[v]" if vf else "0:v"]
            args += ["-map", f"{audio_idx[0]}:a"]
            args += ["-c:a", "aac", "-b:a", "192k"]
        elif vf:
            args += ["-vf", vf]
        if cfg["encoder"] == "nvenc" and obs_control.has_nvenc():
            args += ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ull",
                     "-rc", "cbr", "-zerolatency", "1", "-bf", "0", "-g", str(fps * 2),
                     "-b:v", f"{cfg['bitrate_mbps']}M", "-maxrate", f"{cfg['bitrate_mbps']}M",
                     "-bufsize", f"{int(cfg['bitrate_mbps']) * 2}M"]
        else:
            args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
        args += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", out]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL,
                                         creationflags=CREATE_NO_WINDOW | 0x00000080)  # HIGH_PRIORITY_CLASS
        except Exception as exc:
            self.proc = None
            return False, f"启动 ffmpeg 失败：{exc}"
        self.path = out
        self.started_at = time.time()
        try:
            self.boost()
        except Exception:
            pass
        self.markers = []
        self.has_mic = bool(mic_dev)
        self.raw_path = None
        self.loop_cap = None
        self._raw_file = None
        if want_system:
            self._start_loopback(out)
        return True, out

    def _start_with_obs(self, cfg):
        """启动 OBS 并按本程序配置录制。成功返回 True。"""
        if not obs_control.start_obs():
            self.obs_error = "OBS 无法启动或未就绪"
            return False
        client = obs_control.OBSClient()
        self._obs_nvenc_fallback = False
        try:
            res = obs_control.configure(client, cfg, VIDEO_DIR,
                                        audio_mode=cfg.get("audio_mode", "both"))
            self._obs_nvenc_fallback = bool(isinstance(res, dict) and res.get("nvenc_fallback"))
            if not obs_control.start_record(client):
                self.obs_error = "OBS 拒绝开始录制"
                return False
        finally:
            client.close()
        self.backend = "obs"
        self._obs_active = True
        self.path = os.path.join(VIDEO_DIR, "OBS_录制中.mp4")   # 结束时再取具体文件名
        self._obs_started = time.time()
        self.started_at = time.time()
        self.markers = []
        self.proc = None
        self.loop_cap = None
        self.raw_path = None
        self._raw_file = None
        self.has_mic = cfg.get("audio_mode", "both") in ("mic", "both")
        self.loop_error = ""
        self._obs_started = time.time()
        return True

    def _stop_with_obs(self):
        self._last_was_obs = True
        try:
            client = obs_control.OBSClient()
            try:
                obs_control.stop_record(client)
            finally:
                client.close()
        except Exception:
            pass
        self._obs_active = False
        self.backend = "ffmpeg"
        started = getattr(self, "_obs_started", 0)
        path = None
        # OBS 停止后要写索引，文件可能短暂被占用：轮询到稳定再改名
        for _ in range(60):
            try:
                files = [os.path.join(VIDEO_DIR, f) for f in os.listdir(VIDEO_DIR)
                         if f.lower().endswith(".mp4") and
                         os.path.getmtime(os.path.join(VIDEO_DIR, f)) >= started - 3]
                files.sort(key=os.path.getmtime, reverse=True)
                if not files:
                    time.sleep(0.4)
                    continue
                cand = files[0]
                size1 = os.path.getsize(cand)
                time.sleep(0.35)
                if os.path.getsize(cand) != size1:
                    continue
                if time.time() - os.path.getmtime(cand) < 0.6:
                    continue
                try:
                    if ffmpeg_duration(cand) < 0.5:
                        time.sleep(0.4)
                        continue
                except Exception:
                    time.sleep(0.4)
                    continue
                want = os.path.join(VIDEO_DIR, time.strftime(
                    "VAL_%Y%m%d_%H%M%S.mp4", time.localtime(self.started_at)))
                try:
                    if os.path.abspath(cand) != os.path.abspath(want):
                        os.replace(cand, want)
                        cand = want
                except Exception:
                    pass
                path = cand
                break
            except Exception:
                time.sleep(0.4)
        if not path or not os.path.exists(path):
            return None
        meta = {
            "video": os.path.basename(path),
            "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started_at)),
            "duration": round(ffmpeg_duration(path), 2),
            "markers": list(self.markers),
        }
        save_json(path + MARKERS_SUFFIX, meta)
        return meta

    def _start_loopback(self, out):
        """开 WASAPI 回环，把系统声写成裸 PCM（s16le，和回环设备同采样率）。"""
        raw = out + ".snd"
        try:
            self._raw_file = open(raw, "wb")
        except Exception:
            self._raw_file = None
            return
        self.raw_path = raw
        self._raw_rate = 48000
        self._raw_ch = 2

        def on_pcm(b):
            f = self._raw_file
            if f is not None:
                try:
                    f.write(b)
                except Exception:
                    pass

        def on_err(msg):
            self.loop_error = msg

        self.loop_error = ""
        cap = wasapi_loop.LoopbackCapture(on_pcm=on_pcm, on_error=on_err)
        cap.start()
        cap.wait_ready(3)
        if self.loop_error:
            try:
                self._raw_file.close()
            except Exception:
                pass
            self._raw_file = None
            self.raw_path = None
            return
        self._raw_rate, self._raw_ch = cap.rate, cap.channels
        self.loop_cap = cap

    def _mux_loop_audio(self):
        """把回环 PCM 混进 mp4（有麦克风轨就混，没有就直接加一条音轨）。"""
        if not (self.raw_path and self.path and os.path.exists(self.raw_path)):
            return False
        if os.path.getsize(self.raw_path) < 4096:
            return False
        tmp = self.path + ".mux.mp4"
        has_audio = self.has_mic
        if has_audio:
            # 混音后再过一道限幅，防止系统音量很大时叠加过 0 dBFS 削波
            filt = ("[0:a][1:a]amix=inputs=2:duration=first:normalize=0[mix];"
                    "[mix]alimiter=limit=0.95[aout]")
            maps = ["-map", "0:v", "-map", "[aout]"]
            fc = ["-filter_complex", filt]
        else:
            maps = ["-map", "0:v", "-map", "1:a"]
            fc = []
        args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-i", self.path,
                "-f", "s16le", "-ar", str(self._raw_rate), "-ac", str(self._raw_ch),
                "-i", self.raw_path] + fc + maps + [
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", tmp]
        try:
            subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                           timeout=600, check=True)
            os.replace(tmp, self.path)
            return True
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return False
        finally:
            try:
                os.remove(self.raw_path)
            except Exception:
                pass
            self.raw_path = None

    def boost(self):
        """对抗后台压制（Pavise/EcoQoS 等）：拉高 ffmpeg 优先级、关闭能效节流、提高 I/O 优先级。"""
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            PROCESS_SET_INFORMATION = 0x0200
            PROCESS_QUERY_INFORMATION = 0x0400
            HIGH_PRIORITY_CLASS = 0x0080
            h = k32.OpenProcess(PROCESS_SET_INFORMATION | PROCESS_QUERY_INFORMATION, False, proc.pid)
            if not h:
                return
            try:
                k32.SetPriorityClass(h, HIGH_PRIORITY_CLASS)

                class STATE(ctypes.Structure):
                    _fields_ = [("Version", wintypes.ULONG),
                                ("ControlMask", wintypes.ULONG),
                                ("StateMask", wintypes.ULONG)]

                # ControlMask=1（EXECUTION_SPEED），StateMask=0 = 关闭节流
                st = STATE(1, 1, 0)
                k32.SetProcessInformation(h, 4, ctypes.byref(st), ctypes.sizeof(st))
                try:
                    ntdll = ctypes.WinDLL("ntdll")
                    pr = ctypes.c_int(3)          # IoPriorityHigh
                    ntdll.NtSetInformationProcess(h, 33, ctypes.byref(pr), ctypes.c_uint(4))
                except Exception:
                    pass
            finally:
                k32.CloseHandle(h)
        except Exception:
            pass

    def stalled_seconds(self):
        """录制文件多久没有增长了（秒）。>0 说明采集卡住。"""
        if not self.running or not self.path or not os.path.exists(self.path):
            return 0.0
        try:
            size = os.path.getsize(self.path)
        except Exception:
            return 0.0
        now = time.time()
        if size != getattr(self, "_last_size", -1):
            self._last_size = size
            self._last_size_at = now
            return 0.0
        return now - getattr(self, "_last_size_at", now)

    def add_marker(self):
        if not self.running:
            return None
        t = self.elapsed()
        self.markers.append(round(t, 2))
        return t

    def add_marker_at(self, t):
        """在指定时刻打点（用于自动侦测到的多杀）。"""
        if not self.running:
            return None
        t = max(0.0, min(float(t), self.elapsed()))
        self.markers.append(round(t, 2))
        return t

    def stop(self):
        if not self.running:
            return None
        if getattr(self, "backend", "ffmpeg") == "obs":
            return self._stop_with_obs()
        try:
            self.proc.stdin.write(b"q")
            self.proc.stdin.flush()
            self.proc.wait(timeout=15)
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None
        # 收尾：停回环 → 关裸 PCM → 混进 mp4
        if self.loop_cap is not None:
            try:
                self.loop_cap.stop()
            except Exception:
                pass
            self.loop_cap = None
        if self._raw_file is not None:
            try:
                self._raw_file.close()
            except Exception:
                pass
            self._raw_file = None
        if self.path and self.raw_path:
            self._mux_loop_audio()
        if self.path and os.path.exists(self.path):
            meta = {
                "video": os.path.basename(self.path),
                "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started_at)),
                "duration": round(ffmpeg_duration(self.path), 2),
                "markers": self.markers,
            }
            save_json(self.path + MARKERS_SUFFIX, meta)
            return meta
        return None


class HotkeyThread(threading.Thread):
    HOTKEYS = {1: VK_F9}

    def __init__(self, on_hotkey, on_fail=None):
        super().__init__(daemon=True)
        self.on_hotkey = on_hotkey
        self.on_fail = on_fail
        self._stop_ev = threading.Event()

    def run(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        registered = [k for k, vk in self.HOTKEYS.items() if user32.RegisterHotKey(None, k, 0, vk)]
        if not registered:
            if self.on_fail:
                try:
                    self.on_fail()
                except Exception:
                    pass
            return
        msg = wintypes.MSG()
        try:
            while not self._stop_ev.is_set():
                if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0312:
                        self.on_hotkey(int(msg.wParam))
                time.sleep(0.05)
        finally:
            for k in registered:
                user32.UnregisterHotKey(None, k)


def recycle_files(paths):
    """删到回收站（可还原），返回 True/False。"""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    existing = [p for p in paths if p and os.path.exists(p)]
    if not existing:
        return False
    op = SHFILEOPSTRUCTW()
    op.wFunc = 3                                  # FO_DELETE
    op.pFrom = "\0".join(existing) + "\0\0"
    op.fFlags = 0x0040 | 0x0010 | 0x0004          # ALLOWUNDO | NOCONFIRMATION | SILENT
    try:
        return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0
    except Exception:
        return False


def draw_trash(canvas, color="#E5484D", size=16):
    """在 Canvas 上画一个红色垃圾桶。"""
    s = size
    canvas.delete("all")
    # 桶盖
    canvas.create_line(s * 0.18, s * 0.28, s * 0.82, s * 0.28, fill=color, width=2, capstyle="round")
    # 提手
    canvas.create_line(s * 0.38, s * 0.28, s * 0.40, s * 0.16, fill=color, width=2, capstyle="round")
    canvas.create_line(s * 0.40, s * 0.16, s * 0.60, s * 0.16, fill=color, width=2, capstyle="round")
    canvas.create_line(s * 0.60, s * 0.16, s * 0.62, s * 0.28, fill=color, width=2, capstyle="round")
    # 桶身
    canvas.create_line(s * 0.26, s * 0.30, s * 0.32, s * 0.86, fill=color, width=2, capstyle="round")
    canvas.create_line(s * 0.74, s * 0.30, s * 0.68, s * 0.86, fill=color, width=2, capstyle="round")
    canvas.create_line(s * 0.32, s * 0.86, s * 0.68, s * 0.86, fill=color, width=2, capstyle="round")
    # 两道竖纹
    canvas.create_line(s * 0.44, s * 0.40, s * 0.45, s * 0.74, fill=color, width=1)
    canvas.create_line(s * 0.56, s * 0.40, s * 0.55, s * 0.74, fill=color, width=1)


class ThinScrollbar(tk.Canvas):
    """浏览器风格的细滚动条：一根红色圆头小段，内容装得下时自动隐藏。"""

    def __init__(self, master, target, color="#E5484D", bg="#FFFFFF", width=12):
        super().__init__(master, width=width, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.target = target
        self.color = color
        self.first = 0.0
        self.last = 1.0
        self._drag = None
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))

    def set_view(self, first, last):
        try:
            self.first, self.last = float(first), float(last)
        except (TypeError, ValueError):
            return
        self._draw()

    def _thumb(self):
        h = max(1, self.winfo_height())
        top = self.first * h
        bot = self.last * h
        if bot - top < 30:                 # 太短就补到 30px，方便抓
            mid = (top + bot) / 2
            top, bot = mid - 15, mid + 15
        return max(3, top + 3), min(h - 3, bot - 3), h

    def _draw(self):
        self.delete("all")
        if self.last - self.first >= 0.999:
            return
        y1, y2, _ = self._thumb()
        cx = max(2, self.winfo_width() // 2)
        self.create_line(cx, y1, cx, y2, width=5, fill=self.color, capstyle="round")

    def _on_press(self, e):
        if self.last - self.first >= 0.999:
            return                      # 内容装得下：不响应
        y1, y2, _ = self._thumb()
        if y1 <= e.y <= y2:
            self._drag = e.y - y1
        else:
            span = self.last - self.first
            frac = e.y / max(1, self.winfo_height()) - span / 2
            self.target.yview_moveto(max(0.0, min(1.0, frac)))

    def _on_drag(self, e):
        if self._drag is None:
            return
        _, _, h = self._thumb()
        frac = (e.y - self._drag) / h
        self.target.yview_moveto(max(0.0, min(1.0, frac)))


def bind_wheel_tree(widget, handler):
    """给控件及其所有子控件绑定滚轮事件（替换式，避免重复叠加）。"""
    try:
        widget.bind("<MouseWheel>", handler)
    except Exception:
        pass
    for child in widget.winfo_children():
        bind_wheel_tree(child, handler)


class ThinScrollbarH(tk.Canvas):
    """横向的红色圆头细滚动条。"""

    def __init__(self, master, target, color="#E5484D", bg="#FFFFFF", height=12):
        super().__init__(master, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.target = target
        self.color = color
        self.first = 0.0
        self.last = 1.0
        self._drag = None
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))

    def set_view(self, first, last):
        try:
            self.first, self.last = float(first), float(last)
        except (TypeError, ValueError):
            return
        self._draw()

    def _thumb(self):
        w = max(1, self.winfo_width())
        a = self.first * w
        b = self.last * w
        if b - a < 30:
            mid = (a + b) / 2
            a, b = mid - 15, mid + 15
        return max(3, a + 3), min(w - 3, b - 3), w

    def _draw(self):
        self.delete("all")
        if self.last - self.first >= 0.999:
            return
        x1, x2, _ = self._thumb()
        cy = max(2, self.winfo_height() // 2)
        self.create_line(x1, cy, x2, cy, width=5, fill=self.color, capstyle="round")

    def _on_press(self, e):
        if self.last - self.first >= 0.999:
            return
        x1, x2, _ = self._thumb()
        if x1 <= e.x <= x2:
            self._drag = e.x - x1
        else:
            span = self.last - self.first
            frac = e.x / max(1, self.winfo_width()) - span / 2
            self.target.xview_moveto(max(0.0, min(1.0, frac)))

    def _on_drag(self, e):
        if self._drag is None:
            return
        _, _, w = self._thumb()
        self.target.xview_moveto(max(0.0, min(1.0, (e.x - self._drag) / w)))


class ScrollArea(tk.Frame):
    """带红色细滚动条的可滚动区域（横竖都有），内容装得下时自动隐藏。"""

    def __init__(self, master, bg="#FFFFFF", accent="#E5484D"):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        self.vbar = ThinScrollbar(self, self.canvas, color=accent, bg=bg)
        self.hbar = ThinScrollbarH(self, self.canvas, color=accent, bg=bg)
        self.canvas.configure(yscrollcommand=self.vbar.set_view,
                              xscrollcommand=self.hbar.set_view)
        self.vbar.pack(side="right", fill="y", padx=(4, 0))
        self.hbar.pack(side="bottom", fill="x", pady=(4, 0))
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.refresh())
        self.body.bind("<Configure>", lambda e: self.refresh())
        self.canvas.bind("<MouseWheel>", self._wheel, add="+")
        self.body.bind("<MouseWheel>", self._wheel, add="+")

    def _wheel(self, event):
        bbox = self.canvas.bbox("all")
        if not bbox or (bbox[3] - bbox[1]) <= self.canvas.winfo_height() + 1:
            return "break"
        self.canvas.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def refresh(self):
        try:
            self.body.update_idletasks()
            w = max(self.body.winfo_reqwidth(), self.canvas.winfo_width())
            h = max(self.body.winfo_reqheight(), self.canvas.winfo_height())
            self.canvas.itemconfigure(self._win, width=w, height=h)
            self.canvas.configure(scrollregion=(0, 0, w, h))
            bind_wheel_tree(self.body, self._wheel)      # 子控件上滚轮也能滚
        except Exception:
            pass


class Splash(tk.Toplevel):
    """启动动画：图标弹出 + 文字「For Val Lovers」淡入 + 细线展开。"""

    W, H = 380, 268
    BG = "#0D0F13"
    LINE = "#262C38"
    TEXT_COLOR = "#F2F4F7"
    TAGLINE = "For Val Lovers"

    def __init__(self, master, icon_path, on_done=None, total_ms=1750):
        super().__init__(master)
        self.overrideredirect(True)
        self.configure(bg=self.LINE)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.0)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x, y = (sw - self.W) // 2, (sh - self.H) // 2 - 40
        self.geometry(f"{self.W}x{self.H}+{x}+{y}")
        self.on_done = on_done
        self.total = total_ms

        inner = tk.Frame(self, bg=self.BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        self.icon_holder = tk.Frame(inner, bg=self.BG, width=110, height=110)
        self.icon_holder.pack(pady=(52, 0))
        self.icon_holder.pack_propagate(False)
        self.lbl_icon = tk.Label(self.icon_holder, bg=self.BG, bd=0)
        self.lbl_icon.pack(expand=True)

        self.lbl_text = tk.Label(inner, text=self.TAGLINE, bg=self.BG, fg=self.BG,
                                 font=(FONT, 14))
        self.lbl_text.pack(pady=(14, 0))

        self.line = tk.Canvas(inner, width=150, height=6, bg=self.BG, highlightthickness=0)
        self.line.pack(pady=(10, 0))

        self._imgs = {}
        self._photos = []
        try:
            from PIL import Image, ImageTk
            base = Image.open(icon_path).convert("RGBA")
            base = base.resize((128, 128), Image.LANCZOS)      # 先统一高质量放大
            self._master_icon = base
            for s in range(44, 105, 3):
                im = base.resize((s, s), Image.LANCZOS)
                ph = ImageTk.PhotoImage(im)
                self._imgs[s] = ph
                self._photos.append(ph)
        except Exception:
            self._master_icon = None

        self._t0 = time.time()
        self.after(16, self._tick)

    @staticmethod
    def _lerp_color(c1, c2, t):
        a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
        b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
        return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))

    def _tick(self):
        t = (time.time() - self._t0) * 1000.0        # 毫秒
        try:
            # 1) 窗口淡入（0-220ms）
            alpha = min(1.0, t / 220.0)
            self.attributes("-alpha", alpha * (1.0 if t < self.total - 260 else max(0.0, (self.total - t) / 260.0)))

            # 2) 图标弹出（0-460ms，先快后慢）
            k = min(1.0, t / 460.0)
            eased = 1 - (1 - k) ** 3
            size = int(44 + (102 - 44) * eased)
            step = min(self._imgs, key=lambda s: abs(s - size)) if self._imgs else None
            if step:
                self.lbl_icon.configure(image=self._imgs[step])
                self.lbl_icon.image = self._imgs[step]

            # 3) 文字淡入（380-900ms）
            tk_ = max(0.0, min(1.0, (t - 380) / 520.0))
            self.lbl_text.configure(fg=self._lerp_color(self.BG, self.TEXT_COLOR, tk_))

            # 4) 细线展开（600-1150ms）
            lk = max(0.0, min(1.0, (t - 600) / 550.0))
            half = 76 * lk
            self.line.delete("all")
            if half > 0.5:
                cy = 3
                self.line.create_line(75 - half, cy, 75 + half, cy, width=2,
                                      fill=ACCENT, capstyle="round")

            if t >= self.total:
                self.destroy()
                if self.on_done:
                    self.on_done()
                return
        except Exception:
            self.destroy()
            if self.on_done:
                self.on_done()
            return
        self.after(16, self._tick)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Valorant Clip Studio —— 无畏契约录像 / 剪辑 / 战绩")
        try:
            self.iconbitmap(os.path.join(BASE, "app.ico"))   # 去掉 Tk 默认的羽毛笔图标
        except Exception:
            pass
        self.geometry("1180x760")
        self.minsize(1040, 680)
        self.configure(bg=BG)
        self._is_max = False
        self._geom_before = "1180x760"
        _sw, _sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"1180x760+{max(0, (_sw - 1180) // 2)}+{max(0, (_sh - 760) // 2 - 20)}")
        self.cfg = {**DEFAULT_CONFIG, **load_json(CONFIG, {})}
        self.recorder = Recorder()
        self.events = queue.Queue()
        self.game_was_running = False
        self.stats = load_json(STATS, [])
        self._capturing = False
        self._battle_cache = {}
        self._manual_refresh = False
        self._sync_busy = False
        self.kill_monitor = None
        self.tray = None
        self.game_running = False
        self.report_callback_exception = self._on_tk_error
        self._start_watchdog()
        self._auto_on = bool(self.cfg.get("auto_record", True))   # 供后台线程读取（不能跨线程读 Tk 变量）
        self.pages = {}
        self.nav = {}

        os.makedirs(VIDEO_DIR, exist_ok=True)
        os.makedirs(CLIP_DIR, exist_ok=True)
        self._init_style()

        self.side = tk.Frame(self, bg=SIDE, width=216)
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)

        self.main = tk.Frame(self, bg=BG)
        self.main.pack(side="left", fill="both", expand=True)

        self._build_sidebar()
        self._build_header()
        self.body = tk.Frame(self.main, bg=BG)
        self.body.pack(fill="both", expand=True, padx=22, pady=(4, 18))

        self.pages["rec"] = tk.Frame(self.body, bg=BG)
        self.pages["lib"] = tk.Frame(self.body, bg=BG)
        self.pages["stats"] = tk.Frame(self.body, bg=BG)
        self._build_rec()
        self._build_lib()
        self._build_stats()
        self.show_page("rec")
        self.after(250, self._style_caption)

        HotkeyThread(
            self._on_hotkey,
            on_fail=lambda: self.events.put("⚠ 全局热键 F9 注册失败（可能已被其他软件占用）"),
        ).start()
        threading.Thread(target=self._watch_game, daemon=True).start()
        threading.Thread(target=self._watch_match, daemon=True).start()
        self.after(500, self._tick)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Unmap>", self._hide_popups, add="+")

    # ---------- 基础样式 ----------
    def _init_style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("Evo.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                     bordercolor=BORDER, borderwidth=0, rowheight=30, font=(FONT, 9))
        st.configure("Evo.Treeview.Heading", background=CHIP, foreground=MUTED,
                     relief="flat", borderwidth=0, font=(FONT, 9))
        st.map("Evo.Treeview", background=[("selected", "#E8EEF9")], foreground=[("selected", TEXT)])
        st.configure("Evo.TCombobox", fieldbackground=CARD, background=CARD, foreground=TEXT,
                     arrowcolor=MUTED, bordercolor=BORDER, lightcolor=CARD, darkcolor=CARD,
                     padding=6)
        st.map("Evo.TCombobox", fieldbackground=[("readonly", CARD)], bordercolor=[("focus", INFO)])

    def card(self, parent):
        return tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)

    def label(self, parent, text, size=10, color=TEXT, bold=False, bg=CARD, **kw):
        return tk.Label(parent, text=text, bg=bg, fg=color,
                        font=(FONT, size, "bold") if bold else (FONT, size), **kw)

    def button(self, parent, text, cmd, primary=False, width=None):
        kw = dict(text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                  font=(FONT, 10, "bold") if primary else (FONT, 10),
                  padx=18 if primary else 14, pady=9 if primary else 7)
        if width:
            kw["width"] = width
        if primary:
            kw.update(bg=ACCENT, fg="#FFFFFF", activebackground=ACCENT_DARK, activeforeground="#FFFFFF")
        else:
            kw.update(bg=CARD, fg=TEXT, activebackground=CHIP, activeforeground=TEXT,
                      highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER)
        return tk.Button(parent, **kw)

    def combo(self, parent, var, values, width=22):
        cb = ttk.Combobox(parent, textvariable=var, values=values, state="readonly",
                          style="Evo.TCombobox", width=width, font=(FONT, 10))
        return cb

    def entry(self, parent, var, width=10):
        return tk.Entry(parent, textvariable=var, width=width, bg=CARD, fg=TEXT, relief="flat",
                        font=(FONT, 10), insertbackground=TEXT, highlightthickness=1,
                        highlightbackground=BORDER, highlightcolor=INFO)

    def spin(self, parent, var, lo, hi, width=8):
        return tk.Spinbox(parent, from_=lo, to=hi, textvariable=var, width=width, bg=CARD,
                          fg=TEXT, relief="flat", font=(FONT, 10), buttonbackground=CHIP,
                          highlightthickness=1, highlightbackground=BORDER)

    # ---------- 侧边栏 ----------
    def _build_sidebar(self):
        top = tk.Frame(self.side, bg=SIDE)
        top.pack(fill="x", padx=16, pady=(18, 10))
        logo = tk.Label(top, bg=SIDE, bd=0)
        try:
            from PIL import Image, ImageTk
            im = Image.open(os.path.join(BASE, "app.ico")).convert("RGBA").resize((34, 34), Image.LANCZOS)
            self._logo_photo = ImageTk.PhotoImage(im)
            logo.configure(image=self._logo_photo)
        except Exception:
            logo.configure(text="V", fg="#FFFFFF", bg=ACCENT, font=(FONT, 16, "bold"),
                           width=2, height=1)
        logo.pack(side="left")
        tk.Label(top, text="Clip Studio", bg=SIDE, fg=TEXT,
                 font=(FONT, 12, "bold")).pack(side="left", padx=10)

        self.nav_items = [("rec", "录制"), ("lib", "录像库"), ("stats", "战绩")]
        holder = tk.Frame(self.side, bg=SIDE)
        holder.pack(fill="x", padx=10, pady=(8, 0))
        for key, text in self.nav_items:
            row = tk.Frame(holder, bg=SIDE, cursor="hand2")
            row.pack(fill="x", pady=2)
            bar = tk.Frame(row, bg=SIDE, width=3)
            bar.pack(side="left", fill="y")
            inner = tk.Frame(row, bg=SIDE)
            inner.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=8)
            icon = tk.Canvas(inner, width=16, height=16, bg=SIDE, highlightthickness=0)
            icon.pack(side="left")
            self._draw_nav_icon(icon, key, MUTED)
            lbl = tk.Label(inner, text=text, bg=SIDE, fg=MUTED, font=(FONT, 10))
            lbl.pack(side="left", padx=10)
            self.nav[key] = {"row": row, "inner": inner, "icon": icon, "label": lbl, "bar": bar}
            for w in (row, inner, lbl):
                w.bind("<Button-1>", lambda e, k=key: self.show_page(k))

        foot = tk.Frame(self.side, bg=SIDE)
        foot.pack(side="bottom", fill="x", padx=16, pady=14)
        self.auto_mode = "idle"          # idle=待机（对局自动录）/ off=关闭（只手动）
        mode_row = tk.Frame(foot, bg=SIDE)
        mode_row.pack(anchor="w")
        self.lbl_mode_idle = tk.Label(mode_row, text="● 待机", bg=SIDE, fg=ACCENT,
                                      font=(FONT, 9), cursor="hand2")
        self.lbl_mode_idle.pack(side="left")
        self.lbl_mode_off = tk.Label(mode_row, text="● 关闭", bg=SIDE, fg=MUTED,
                                     font=(FONT, 9), cursor="hand2")
        self.lbl_mode_off.pack(side="left", padx=(14, 0))
        for w in (self.lbl_mode_idle, self.lbl_mode_off):
            w.bind("<Button-1>", lambda e: None)
        self.lbl_mode_idle.bind("<Button-1>", lambda e: self._set_auto_mode("idle"))
        self.lbl_mode_off.bind("<Button-1>", lambda e: self._set_auto_mode("off"))

    def _draw_nav_icon(self, canvas, key, color):
        canvas.delete("all")
        if key == "rec":
            canvas.create_oval(4, 4, 12, 12, outline=color, width=2)
        elif key == "lib":
            canvas.create_rectangle(3, 4, 13, 12, outline=color, width=2)
            canvas.create_line(3, 7, 13, 7, fill=color, width=1)
        else:
            canvas.create_line(3, 12, 3, 8, fill=color, width=2)
            canvas.create_line(7, 12, 7, 5, fill=color, width=2)
            canvas.create_line(11, 12, 11, 9, fill=color, width=2)

    def show_page(self, key):
        for k, page in self.pages.items():
            page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        for k, ref in self.nav.items():
            active = k == key
            bg = CARD if active else SIDE
            for w in (ref["row"], ref["inner"], ref["label"]):
                w.configure(bg=bg)
            ref["label"].configure(fg=TEXT if active else MUTED)
            ref["bar"].configure(bg=ACCENT if active else SIDE)
            self._draw_nav_icon(ref["icon"], k, TEXT if active else MUTED)
            ref["icon"].configure(bg=bg)
        self.header_title.config(text={"rec": "录制", "lib": "录像库", "stats": "战绩"}[key])


    def _style_caption(self):
        """把系统标题栏染成界面底色、文字与底色相同（看起来没有标题行），
        最大化/最小化/关闭仍是系统原生按钮。"""
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()

            def colorref(hexs):
                r = int(hexs[1:3], 16)
                g = int(hexs[3:5], 16)
                b = int(hexs[5:7], 16)
                return r | (g << 8) | (b << 16)

            pairs = (
                (20, 0, True),                       # DWMWA_USE_IMMERSIVE_DARK_MODE = 浅色
                (35, colorref(BG), False),           # DWMWA_CAPTION_COLOR：标题栏底色
                (36, colorref(BG), False),           # DWMWA_TEXT_COLOR：文字同底色 → 看不见
                (34, colorref(BORDER), False),       # DWMWA_BORDER_COLOR：1px 边框
            )
            for attr, val, is_bool in pairs:
                v = ctypes.c_int(int(val))
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(v),
                    ctypes.sizeof(ctypes.c_int))
        except Exception:
            pass

    def _build_header(self):
        head = tk.Frame(self.main, bg=BG)
        head.pack(fill="x", padx=22, pady=(16, 6))
        self.header_title = tk.Label(head, text="录制", bg=BG, fg=TEXT, font=(FONT, 17, "bold"))
        self.header_title.pack(side="left")
        self.chip = tk.Label(head, text="待机", bg=CHIP, fg=MUTED, font=(FONT, 9),
                             padx=10, pady=4)
        self.chip.pack(side="right")
        self.autostart_on = autostart_enabled()
        self.lbl_autostart = tk.Label(head, text="● 开机自启动", bg=BG,
                                      fg=ACCENT if self.autostart_on else MUTED,
                                      font=(FONT, 9), cursor="hand2")
        self.lbl_autostart.pack(side="right", padx=(0, 16))
        self.lbl_autostart.bind("<Button-1>", lambda e: self._toggle_autostart())

    # ---------- 录制页 ----------
    def _build_rec(self):
        f = self.pages["rec"]
        toolbar = tk.Frame(f, bg=BG)
        toolbar.pack(fill="x", pady=(6, 10))

        c1 = self.card(f)
        c1.pack(fill="x", pady=(0, 10))
        tk.Frame(c1, bg=ACCENT, width=3).pack(side="left", fill="y")
        inner = tk.Frame(c1, bg=CARD)
        inner.pack(fill="both", expand=True, padx=18, pady=16)
        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x")
        self.label(head, "录制设置", 12, TEXT, True).pack(side="left")
        self.btn_save = self.button(head, "保存", self._save_settings, primary=True)
        self.btn_save.pack(side="right")
        self.lbl_saved = self.label(head, "", 9, MUTED)
        self.lbl_saved.pack(side="right", padx=(0, 10))
        self.label(inner, "分辨率、帧率与编码方式；修改后点右上角「保存」才会永久生效。",
                   9, MUTED).pack(anchor="w", pady=(2, 14))

        grid = tk.Frame(inner, bg=CARD)
        grid.pack(fill="x")
        self.label(grid, "分辨率", 9, MUTED).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.var_res = tk.StringVar(value=RESOLUTIONS[self.cfg["resolution"]][0])
        self.combo(grid, self.var_res, [r[0] for r in RESOLUTIONS], 24).grid(row=1, column=0, sticky="w", padx=(0, 26))

        self.label(grid, "帧率", 9, MUTED).grid(row=0, column=1, sticky="w", pady=(0, 4))
        self.var_fps = tk.IntVar(value=self.cfg["fps"])
        self.combo(grid, self.var_fps, FPS_CHOICES, 8).grid(row=1, column=1, sticky="w", padx=(0, 26))

        self.label(grid, "编码器", 9, MUTED).grid(row=0, column=2, sticky="w", pady=(0, 4))
        self.var_enc = tk.StringVar(value=[e[0] for e in ENCODERS if e[1] == self.cfg["encoder"]][0])
        self.combo(grid, self.var_enc, [e[0] for e in ENCODERS], 22).grid(row=1, column=2, sticky="w", padx=(0, 26))

        self.label(grid, "码率 (Mbps)", 9, MUTED).grid(row=0, column=3, sticky="w", pady=(0, 4))
        self.var_bitrate = tk.IntVar(value=self.cfg["bitrate_mbps"])
        self.spin(grid, self.var_bitrate, 5, 80).grid(row=1, column=3, sticky="w")

        self.var_auto = tk.BooleanVar(value=self.cfg["auto_record"])
        self._dot_switch(inner, "检测到进入局内自动录制，对局结束后自动停止",
                         self.var_auto).pack(anchor="w", pady=(14, 0))

        audio_row = tk.Frame(inner, bg=CARD)
        audio_row.pack(anchor="w", pady=(10, 0))
        self.label(audio_row, "音源", 9, MUTED, bg=CARD).pack(side="left")
        self.audio_mode = self.cfg.get("audio_mode", "both")
        self.audio_labels = {}
        for text, mode in AUDIO_MODES:
            lbl = tk.Label(audio_row, text=f"● {text}", bg=CARD,
                           fg=ACCENT if mode == self.audio_mode else MUTED,
                           font=(FONT, 9), cursor="hand2")
            lbl.pack(side="left", padx=(14, 0))
            lbl.bind("<Button-1>", lambda e, m=mode: self._set_audio_mode(m))
            self.audio_labels[mode] = lbl

        kf = tk.Frame(inner, bg=CARD)
        kf.pack(anchor="w", pady=(8, 0))
        self.var_kill = tk.BooleanVar(value=bool(self.cfg.get("auto_killfeed", False)))
        self._dot_switch(kf, "自动侦测多杀", self.var_kill,
                         self._save_kill_opts).pack(side="left")
        self.label(kf, "游戏名", 9, MUTED).pack(side="left", padx=(16, 6))
        self.var_me = tk.StringVar(value=self.cfg.get("player_name", ""))
        e = self.entry(kf, self.var_me, 14)
        e.pack(side="left")
        e.bind("<Return>", lambda _e: self._save_kill_name())
        self.button(kf, "保存游戏名", self._save_kill_name).pack(side="left", padx=8)
        self.lbl_me_saved = self.label(kf, "", 9, MUTED)
        self.lbl_me_saved.pack(side="left")

        c2 = self.card(f)
        c2.pack(fill="x", pady=(0, 10))
        row = tk.Frame(c2, bg=CARD)
        row.pack(fill="x", padx=18, pady=16)
        left = tk.Frame(row, bg=CARD)
        left.pack(side="left")
        self.btn_rec = self.button(left, "开始录制", self._toggle_record, primary=True, width=14)
        self.btn_rec.pack(anchor="w")
        btns = tk.Frame(left, bg=CARD)
        btns.pack(anchor="w", pady=(10, 0))
        self.button(btns, "打开录像目录", lambda: os.startfile(VIDEO_DIR)).pack(side="left")
        self.button(btns, "打开剪辑目录", lambda: os.startfile(CLIP_DIR)).pack(side="left", padx=8)

        right = tk.Frame(row, bg=CARD)
        right.pack(side="right")
        self.metric_vars = {}
        for label, key in (("时长", "dur"), ("打点", "marks"), ("文件", "size")):
            box = tk.Frame(right, bg=CARD)
            box.pack(side="left", padx=(24, 0))
            var = tk.StringVar(value="--")
            self.metric_vars[key] = var
            tk.Label(box, textvariable=var, bg=CARD, fg=TEXT,
                     font=(MONO, 16, "bold")).pack(anchor="e")
            self.label(box, label, 9, MUTED).pack(anchor="e")

        c3 = self.card(f)
        c3.pack(fill="both", expand=True)
        top3 = tk.Frame(c3, bg=CARD)
        top3.pack(fill="x", padx=18, pady=(14, 6))
        self.label(top3, "运行日志", 11, TEXT, True).pack(side="left")
        self.label(top3, "F9 打点", 9, MUTED).pack(side="right")
        self.log = tk.Text(c3, height=10, bg=CHIP, fg=MUTED, relief="flat", bd=0,
                           font=(MONO, 9), insertbackground=TEXT, padx=12, pady=10)
        self.log.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        self._log(f"录像目录：{VIDEO_DIR}")
        self._log(f"ffmpeg：{'已就绪' if os.path.exists(FFMPEG) else '缺失'}")

    def _obs_check_async(self):
        """后台查询 OBS 是否还在录；连续 2 次不是录制中才处理，避免刚开录的竞态。"""
        if getattr(self, "_obs_recovering", False):
            return

        def work():
            try:
                st = obs_control.record_state()
            except Exception:
                st = None
            if st is True:
                self._obs_fail = 0
                return
            self._obs_fail = getattr(self, "_obs_fail", 0) + 1
            if self._obs_fail < 2:
                return
            self._obs_fail = 0
            self._obs_recovering = True
            try:
                meta = self.recorder._stop_with_obs()
            except Exception:
                meta = None
            self.events.put(("obs_interrupted", meta))

        threading.Thread(target=work, daemon=True).start()

    def _on_obs_interrupted(self, meta):
        """OBS 崩溃/被关闭导致录制中断：界面复位并保存已录部分。"""
        self._obs_recovering = False
        try:
            self._stop_kill_monitor()
            self.btn_rec.config(text="开始录制")
            self._sync_state_chip()
            if meta:
                self._log(f"⚠ OBS 录制中断，已保存：{meta['video']}（{fmt_time(meta['duration'])}）")
            else:
                self._log("⚠ OBS 录制中断，且没有取到有效文件")
            try:
                self.refresh_library()
            except Exception:
                pass
        except Exception as exc:
            self._log(f"OBS 中断处理异常：{exc}")

    def _recover_obs_interrupt(self):
        """兼容旧入口：后台执行恢复。"""
        self._obs_check_async()

    def _recover_recording(self):
        """停止卡住的录制（保留已录部分），立刻用同一套设置重新开始。"""
        try:
            r = self.recorder
            was_auto = self.var_auto.get() if hasattr(self, "var_auto") else True
            meta = r.stop()
            if meta:
                self._log(f"已保存卡顿前的部分：{meta['video']}（{fmt_time(meta['duration'])}）")
            cfg = self._collect_cfg() if hasattr(self, "_collect_cfg") else self.cfg
            ok, path = self.recorder.start(cfg)
            if ok:
                self._log(f"录制已自动恢复：{os.path.basename(path)}")
                self.btn_rec.config(text="停止录制")
                self._start_kill_monitor() if hasattr(self, "_start_kill_monitor") else None
            else:
                self._log(f"录制恢复失败：{path}")
        except Exception as exc:
            self._log(f"录制恢复异常：{exc}")
        finally:
            self.after(1500, lambda: setattr(self, "_stall_recovering", False))
            try:
                self.refresh_library()
            except Exception:
                pass

    def _toggle_record(self):
        if self.recorder.running:
            meta = self.recorder.stop()
            self._stop_kill_monitor()
            self.btn_rec.config(text="开始录制")
            if meta:
                self._log(f"已保存：{meta['video']}　时长 {fmt_time(meta['duration'])}　打点 {len(meta['markers'])} 个")
                self.refresh_library()
            elif getattr(self.recorder, "_last_was_obs", False):
                self._log("⚠ 停止录制后没有取到有效文件（OBS 可能异常退出）")
            return
        cfg = self._collect_cfg()
        used = audio_devices_for(cfg)
        ok, info = self.recorder.start(cfg)
        if ok:
            self.btn_rec.config(text="停止录制")
            if getattr(self.recorder, "backend", "ffmpeg") == "obs":
                self._log("开始录制 → OBS（停止后生成文件）")
                if getattr(self.recorder, "_obs_nvenc_fallback", False):
                    self._log("⚠ 未检测到 NVIDIA NVENC，已自动切换为 x264 编码")
            else:
                self._log(f"开始录制 → {os.path.basename(info)}")
                if getattr(self.recorder, "obs_error", ""):
                    self._log(f"⚠ OBS 不可用，已回退内置录制：{self.recorder.obs_error}")
            mode = cfg.get("audio_mode", "off")
            if getattr(self.recorder, "backend", "ffmpeg") == "obs":
                mode = "off"        # OBS 自己处理音源，不走 WASAPI 回环提示
            if mode != "off":
                parts = []
                if self.recorder.has_mic:
                    parts.append("麦克风")
                if self.recorder.loop_cap is not None:
                    rate = getattr(self.recorder, "_raw_rate", 48000)
                    parts.append(f"系统声音（WASAPI 回环 {rate}Hz）")
                if parts:
                    self._log("音源：" + " + ".join(parts))
                else:
                    self._log("⚠ 没有可用的音频设备，本次为无声录制")
                if mode in ("system", "both") and self.recorder.loop_cap is None:
                    self._log(f"⚠ 系统声音回环未启动：{self.recorder.loop_error or '未知原因'}")
            self._start_kill_monitor()
        else:
            self._log(f"录制失败：{info}")
            messagebox.showerror("录制失败", info)

    def _save_kill_opts(self):
        # 只同步到内存；落盘统一由「保存」按钮或「保存游戏名」负责
        self.cfg["auto_killfeed"] = bool(self.var_kill.get())
        self.cfg["player_name"] = self.var_me.get().strip()

    def _save_kill_name(self):
        """保存游戏名：非空时自动勾选「自动侦测多杀」，下次启动仍然记得。"""
        name = self.var_me.get().strip()
        if not name:
            self.lbl_me_saved.config(text="请先填写游戏名", fg=ACCENT)
            return
        self.var_kill.set(True)
        self.cfg["auto_killfeed"] = True
        self.cfg["player_name"] = name
        save_json(CONFIG, self.cfg)
        self.lbl_me_saved.config(text=f"已保存：{name}（多杀侦测已开启）", fg=GOOD)
        self._log(f"游戏名已保存：{name}，自动侦测多杀已开启（下次启动自动生效）")

    def _start_kill_monitor(self):
        self._save_kill_opts()          # 先落盘，避免下次忘记游戏名
        if not self.var_kill.get():
            return
        me = self.var_me.get().strip()
        if not me:
            self._log("未填游戏名，跳过击杀侦测（填写后下次录制生效）")
            return
        if self.kill_monitor and self.kill_monitor.is_alive():
            return
        self.kill_monitor = killfeed.Monitor(
            me=me,
            on_kill=lambda ts, killer, victim: self.events.put(f"击杀：{killer} → {victim}"),
            on_multikill=lambda ts, n: self.events.put(("multikill", (ts, n))),
            log=lambda m: self.events.put(m),
        )
        self.kill_monitor.start()

    def _stop_kill_monitor(self):
        if self.kill_monitor:
            self.kill_monitor.stop()
            self.kill_monitor = None

    def _set_audio_mode(self, mode):
        """切换音源（红点=当前选中）。"""
        self.audio_mode = mode
        for m, lbl in self.audio_labels.items():
            lbl.config(fg=ACCENT if m == mode else MUTED)
        names = dict((v, k) for k, v in AUDIO_MODES)
        self._log(f"音源：{names.get(mode, mode)}（点右上角「保存」后永久生效）")

    def _dot_switch(self, parent, text, var, cmd=None):
        """红灰点开关：开=红点红字，关=灰点灰字。"""
        lbl = tk.Label(parent, text=f"● {text}", bg=CARD,
                       fg=ACCENT if var.get() else MUTED,
                       font=(FONT, 9), cursor="hand2")

        def toggle(_event=None):
            var.set(not var.get())
            lbl.config(fg=ACCENT if var.get() else MUTED)
            if cmd:
                try:
                    cmd()
                except Exception:
                    pass

        lbl.bind("<Button-1>", toggle)
        return lbl

    def _toggle_autostart(self):
        """点一下切换开机自启动（写注册表 Run 项，永久生效）。"""
        on = not self.autostart_on
        try:
            set_autostart(on)
        except Exception as exc:
            self._log(f"开机自启动设置失败：{exc}")
            return
        self.autostart_on = on
        self.lbl_autostart.config(fg=ACCENT if on else MUTED)
        self.cfg["auto_start"] = on
        save_json(CONFIG, self.cfg)
        if on:
            self._log("开机自启动：已开启（登录后在通知区域静默运行）")
        else:
            self._log("开机自启动：已关闭")

    def _start_tray(self):
        """常驻通知区域图标（程序运行期间一直在）。"""
        try:
            if getattr(self, "tray", None) is not None:
                return
            import tray
            self.tray = tray.TrayIcon(
                "Valorant Clip Studio",
                os.path.join(BASE, "app.ico"),
                on_open=lambda: self.events.put(("tray_open", None)),
                on_quit=lambda: self.events.put(("tray_quit", None)),
                on_show_obs=lambda: obs_control.show_obs_window())
            self.tray.start()
        except Exception as exc:
            self.tray = None
            self._log(f"通知区域图标创建失败：{exc}")

    def _show_window(self):
        try:
            self.deiconify()
            self.state("normal")
            self.lift()
            self.attributes("-topmost", True)
            self.after(300, lambda: self.attributes("-topmost", False))
            self.focus_force()
        except Exception:
            pass

    def _set_auto_mode(self, mode):
        """切换自动录制模式：idle=待机（对局开始自动录）/ off=关闭（只能手动）。"""
        self.auto_mode = mode
        self.lbl_mode_idle.config(fg=ACCENT if mode == "idle" else MUTED)
        self.lbl_mode_off.config(fg=ACCENT if mode == "off" else MUTED)
        if not self.recorder.running:      # 没在录时让右上角状态跟着切换
            self._sync_state_chip()
        if mode == "idle":
            self._log("自动录制：待机（进入局内自动开始，结束后自动停止）")
        else:
            self._log("自动录制：关闭（任何时候都不会自动录，只能手动点「开始录制」）")

    def _sync_state_chip(self):
        """右上角状态：录制中 > 关闭 > 待机。"""
        if self.recorder.running:
            self.chip.config(text="● 录制中", fg=ACCENT)
        elif self.auto_mode == "off":
            self.chip.config(text="● 关闭", fg=ACCENT)
        else:
            self.chip.config(text="● 待机", fg=MUTED)

    def _on_tk_error(self, exc, val, tb):
        """Tk 回调里的异常：写到 _logs/error.log，避免 silently 卡住。"""
        try:
            import traceback
            os.makedirs(os.path.join(BASE, "_logs"), exist_ok=True)
            with open(os.path.join(BASE, "_logs", "error.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  Tk 回调异常\n")
                f.write("".join(traceback.format_exception(exc, val, tb)) + "\n")
        except Exception:
            pass

    def _start_watchdog(self):
        """界面卡死看门狗：主线程 4 秒没心跳就把所有线程栈写进日志。"""
        self._main_tid = threading.get_ident()
        self._beat = time.time()

        def ui_beat():
            self._beat = time.time()
            try:
                self.after(500, ui_beat)
            except Exception:
                pass

        self.after(500, ui_beat)

        def watch():
            import sys
            import traceback
            while True:
                time.sleep(2)
                lag = time.time() - self._beat
                if lag > 4:
                    try:
                        os.makedirs(os.path.join(BASE, "_logs"), exist_ok=True)
                        frames = sys._current_frames()
                        with open(os.path.join(BASE, "_logs", "freeze.log"), "a", encoding="utf-8") as f:
                            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] UI 卡住 {lag:.1f} 秒\n")
                            for tid, fr in frames.items():
                                name = "主线程" if tid == self._main_tid else f"线程{tid}"
                                f.write(f"--- {name} ---\n")
                                f.write("".join(traceback.format_stack(fr)))
                            f.write("\n")
                    except Exception:
                        pass
                    self._beat = time.time()     # 只记一次，避免刷屏

        threading.Thread(target=watch, daemon=True).start()

    def _collect_cfg(self):
        idx = [i for i, r in enumerate(RESOLUTIONS) if r[0] == self.var_res.get()]
        enc = [e[1] for e in ENCODERS if e[0] == self.var_enc.get()][0]
        cfg = {
            "resolution": idx[0] if idx else 0,
            "fps": int(self.var_fps.get()),
            "encoder": enc,
            "bitrate_mbps": int(self.var_bitrate.get()),
            "auto_record": bool(self.var_auto.get()),
            "auto_killfeed": bool(self.var_kill.get()),
            "auto_start": bool(self.cfg.get("auto_start", False)),
            "audio_mode": self.audio_mode,
            "player_name": self.var_me.get().strip(),
        }
        self.cfg = cfg
        return cfg          # 只更新内存；落盘由「保存」按钮负责

    def _save_settings(self):
        """点「保存」才把当前界面上的设置永久写入 config.json。"""
        cfg = self._collect_cfg()
        save_json(CONFIG, cfg)
        self.lbl_saved.config(text=f"已保存 {time.strftime('%H:%M:%S')}", fg=GOOD)
        self._log("设置已保存（分辨率/帧率/编码/码率/自动录制/多杀侦测/游戏名）")
        self.after(3000, lambda: self.lbl_saved.config(text=""))

    def _on_hotkey(self, key_id=1):
        t = self.recorder.add_marker()
        if t is not None:
            self.events.put(f"[{fmt_time(t)}] 已打点")

    # ---------- 录像库 ----------
    def _build_lib(self):
        f = self.pages["lib"]
        bar = tk.Frame(f, bg=BG)
        bar.pack(fill="x", pady=(6, 10))
        self.button(bar, "刷新", self.refresh_library).pack(side="left")
        self.button(bar, "内置播放 / 剪辑", self._open_player, primary=True).pack(side="left", padx=8)
        self.button(bar, "用系统播放器打开", self._play_selected).pack(side="left")
        self.button(bar, "打开所在文件夹", self._open_folder).pack(side="left", padx=8)

        c = self.card(f)
        c.pack(fill="both", expand=True, pady=(0, 10))
        head = tk.Frame(c, bg=CHIP)
        head.pack(fill="x", padx=14, pady=(14, 0))
        for text, width, anchor in (("#", 5, "center"), ("录制时间", 24, "w"),
                                    ("时长", 10, "center"), ("打点", 8, "center"),
                                    ("大小", 10, "center")):
            tk.Label(head, text=text, bg=CHIP, fg=MUTED, font=(FONT, 9),
                     width=width, anchor=anchor).pack(side="left", padx=2, pady=6)

        wrap = tk.Frame(c, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=(14, 4), pady=(0, 10))
        self.lib_canvas = tk.Canvas(wrap, bg=CARD, highlightthickness=0)
        self.lib_sb = ThinScrollbar(wrap, self.lib_canvas, color=ACCENT, bg=CARD)
        self.lib_canvas.configure(yscrollcommand=self.lib_sb.set_view)
        self.lib_sb.pack(side="right", fill="y", padx=(4, 0))
        self.lib_canvas.pack(side="left", fill="both", expand=True)
        self.lib_rows = tk.Frame(self.lib_canvas, bg=CARD)
        self.lib_win = self.lib_canvas.create_window((0, 0), window=self.lib_rows, anchor="nw")
        self.lib_canvas.bind("<Configure>",
                             lambda e: self.lib_canvas.itemconfigure(self.lib_win, width=e.width))
        self.lib_rows.bind("<Configure>",
                           lambda e: self.lib_canvas.configure(scrollregion=self.lib_canvas.bbox("all")))
        self.lib_canvas.bind("<MouseWheel>", self._lib_wheel)

        self.selected_name = None
        self.row_widgets = []
        self.refresh_library()

    def refresh_library(self):
        for w in self.lib_rows.winfo_children():
            w.destroy()
        self.row_widgets = []
        self.selected_name = None
        if not os.path.isdir(VIDEO_DIR):
            return
        # 文件名里带时间戳，按名字升序 = 最早录制的在最上面
        files = sorted(n for n in os.listdir(VIDEO_DIR) if n.lower().endswith(".mp4"))
        for idx, name in enumerate(files, 1):
            path = os.path.join(VIDEO_DIR, name)
            meta = load_json(path + MARKERS_SUFFIX, {})
            dur = meta.get("duration") or ffmpeg_duration(path)
            started = meta.get("started", "")
            if not started:
                m = name.replace("VAL_", "")
                started = f"{m[0:4]}-{m[4:6]}-{m[6:8]} {m[9:11]}:{m[11:13]}:{m[13:15]}"
            row = tk.Frame(self.lib_rows, bg=CARD, cursor="hand2")
            row.pack(fill="x", pady=1)
            cells = [
                (str(idx), ACCENT, 5, "center", (FONT, 11, "bold")),
                (started, TEXT, 24, "w", (FONT, 9)),
                (fmt_time(dur), TEXT, 10, "center", (FONT, 9)),
                (str(len(meta.get("markers", []))), TEXT, 8, "center", (FONT, 9)),
                (f"{os.path.getsize(path) / 1048576:.0f} MB", MUTED, 10, "center", (FONT, 9)),
            ]
            labels = []
            for text, color, width, anchor, font in cells:
                lb = tk.Label(row, text=text, bg=CARD, fg=color, font=font,
                              width=width, anchor=anchor)
                lb.pack(side="left", padx=2, pady=5)
                labels.append(lb)
            trash = tk.Canvas(row, width=18, height=18, bg=CARD,
                              highlightthickness=0, cursor="hand2")
            draw_trash(trash, ACCENT, 18)
            trash.pack(side="right", padx=(0, 14))
            trash.bind("<Button-1>", lambda e, n=name: self._delete_recording(n) or "break")
            trash.bind("<Enter>", lambda e, w=trash: draw_trash(w, "#B3262C", 18))
            trash.bind("<Leave>", lambda e, w=trash: draw_trash(w, ACCENT, 18))
            for w in [row] + labels:
                w.bind("<Button-1>", lambda e, n=name, r=row: self._lib_select(n, r))
                w.bind("<Double-Button-1>", lambda e, n=name: self._lib_open(n))
            labels.append(trash)          # 只用于选中时同步背景色（不参与上面的点击绑定）
            self.row_widgets.append((name, row, labels))
        if self.row_widgets:
            self._lib_select(self.row_widgets[0][0], self.row_widgets[0][1])
        try:
            self.lib_canvas.yview_moveto(0)      # 刷新后回到顶部，避免残留滚动位置
        except Exception:
            pass
        bind_wheel_tree(self.lib_rows, self._lib_wheel)   # 行上的滚轮也能滚

    def _delete_recording(self, name):
        """点垃圾桶：把这条录像连同索引/打点一起删到回收站（可还原）。"""
        path = os.path.join(VIDEO_DIR, name)
        ok = recycle_files([path, path + MARKERS_SUFFIX, path + ".clips.json"])
        if ok:
            self._log(f"已删除录像：{name}（可在回收站还原）")
        else:
            self._log(f"删除失败：{name}")
        self.refresh_library()

    def _lib_select(self, name, row):
        self.selected_name = name
        for _n, r, labels in self.row_widgets:
            bg = "#E8EEF9" if r is row else CARD
            r.configure(bg=bg)
            for lb in labels:
                lb.configure(bg=bg)
        self._show_markers()

    def _lib_open(self, name):
        self.selected_name = name
        self._show_markers()
        self._open_player()

    def _lib_fits(self):
        """内容是否完整装得下（装得下就不允许滚动）。"""
        try:
            bbox = self.lib_canvas.bbox("all")
            if not bbox:
                return True
            return (bbox[3] - bbox[1]) <= self.lib_canvas.winfo_height() + 1
        except Exception:
            return True

    def _lib_wheel(self, event):
        if self._lib_fits():
            return "break"          # 不需要滚动：吃掉滚轮事件，列表保持不动
        try:
            self.lib_canvas.yview_scroll(int(-event.delta / 120), "units")
        except Exception:
            pass
        return "break"

    def _selected(self):
        return self.selected_name

    def _open_player(self):
        name = self._selected()
        if not name:
            messagebox.showinfo("播放", "先在列表里选中一条录像")
            return
        path = os.path.join(VIDEO_DIR, name)
        meta = load_json(path + MARKERS_SUFFIX, {})
        win = tk.Toplevel(self)
        win.title(f"内置播放 —— {name}")
        try:
            win.iconbitmap(os.path.join(BASE, "app.ico"))
        except Exception:
            pass
        win.geometry("1020x720")
        win.configure(bg=BG)
        vp = player.VideoPlayer(win, FFMPEG, path, CLIP_DIR,
                                markers=meta.get("markers", []),
                                on_clip=lambda p: self._log(f"已剪辑：{os.path.basename(p)}"),
                                on_delete=lambda p: (self._log(f"已删除录像：{os.path.basename(p)}"),
                                                     self.refresh_library()),
                                bg=BG, card=CARD, text=TEXT, muted=MUTED,
                                accent=ACCENT, border=BORDER, font=FONT)
        vp.pack(fill="both", expand=True)

        def close_player(event=None):
            if getattr(self, "_player_win", None) is win:
                self._unbind_player_priority()
                self._player_win = None
                self._player_vp = None
                self._player_close = None
            try:
                vp.destroy()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass
            return "break"

        # 本播放窗口（含小窗口）：空格=播放/暂停，Esc=关闭本窗口
        def _on_space(event=None):
            try:
                vp.toggle()
            except Exception:
                pass
            return "break"

        def _on_escape(event=None):
            return close_player()

        def _bind_player_keys(widget):
            try:
                widget.bind("<space>", _on_space)
                widget.bind("<Escape>", _on_escape)
            except Exception:
                pass
            for child in widget.winfo_children():
                _bind_player_keys(child)

        win.bind("<space>", _on_space)
        win.bind("<Escape>", _on_escape)
        _bind_player_keys(win)
        win.protocol("WM_DELETE_WINDOW", close_player)
        self._player_win = win
        self._player_vp = vp
        self._player_close = close_player
        self._bind_player_priority()
        win.focus_force()

    def _bind_player_priority(self):
        """播放窗口打开期间：主窗口里的空格/Esc 也优先作用于这个播放窗口。"""
        def walk(w):
            try:
                w.bind("<space>", self._player_priority_space)
                w.bind("<Escape>", self._player_priority_escape)
            except Exception:
                pass
            for child in w.winfo_children():
                if isinstance(child, tk.Toplevel):
                    continue
                walk(child)
        walk(self)

    def _unbind_player_priority(self):
        def walk(w):
            try:
                w.unbind("<space>")
                w.unbind("<Escape>")
            except Exception:
                pass
            for child in w.winfo_children():
                if isinstance(child, tk.Toplevel):
                    continue
                walk(child)
        walk(self)

    def _player_priority_space(self, event=None):
        win = getattr(self, "_player_win", None)
        vp = getattr(self, "_player_vp", None)
        try:
            alive = win is not None and win.winfo_exists() and win.winfo_ismapped()
        except Exception:
            alive = False
        if alive and vp is not None:
            try:
                vp.toggle()
            except Exception:
                pass
            return "break"
        return None

    def _player_priority_escape(self, event=None):
        win = getattr(self, "_player_win", None)
        cb = getattr(self, "_player_close", None)
        try:
            alive = win is not None and win.winfo_exists() and win.winfo_ismapped()
        except Exception:
            alive = False
        if alive and cb:
            cb()
            return "break"
        return None

    def _play_selected(self):
        name = self._selected()
        if name:
            os.startfile(os.path.join(VIDEO_DIR, name))

    def _open_folder(self):
        name = self._selected()
        os.startfile(VIDEO_DIR if not name else VIDEO_DIR)

    def _show_markers(self):
        if not hasattr(self, "marker_list") or not hasattr(self, "canvas"):
            return          # 时间轴一栏已移除，这里直接跳过
        name = self._selected()
        self.canvas.delete("all")
        self.marker_list.delete(0, "end")
        if not name:
            return
        meta = load_json(os.path.join(VIDEO_DIR, name) + MARKERS_SUFFIX, {})
        dur = meta.get("duration") or 1
        w = max(self.canvas.winfo_width(), 400)
        y = 32
        self.canvas.create_line(20, y, w - 20, y, fill="#C9CDD4", width=2)
        for i, t in enumerate(meta.get("markers", [])):
            x = 20 + (w - 40) * min(1.0, t / dur if dur else 0)
            self.canvas.create_line(x, y - 12, x, y + 12, fill=ACCENT, width=3)
            self.canvas.create_text(x, y - 20, text=fmt_time(t), fill=MUTED, font=(MONO, 8))
            self.marker_list.insert("end", f"#{i + 1}  {fmt_time(t)}")

    def _clip_selected(self):
        name = self._selected()
        if not name:
            messagebox.showinfo("剪辑", "先在列表里选中一条录像")
            return
        if not hasattr(self, "marker_list"):
            messagebox.showinfo("剪辑", "时间轴一栏已移除，请用「内置播放 / 剪辑」在播放器里选片段导出")
            return
        sel = self.marker_list.curselection()
        if not sel:
            messagebox.showinfo("剪辑", "先选中一个打点")
            return
        path = os.path.join(VIDEO_DIR, name)
        meta = load_json(path + MARKERS_SUFFIX, {})
        t = meta.get("markers", [])[sel[0]]
        want = max(0.0, t - 5)
        kf = keyframes.keyframe_times(path)
        start = keyframes.snap(kf, want) if kf else want
        out = os.path.join(CLIP_DIR, f"{os.path.splitext(name)[0]}_clip{sel[0] + 1}_{int(t)}s.mp4")
        part = out + ".tmp.mp4"
        try:
            subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                            "-ss", f"{start:.3f}", "-t", "10", "-i", path,
                            "-c", "copy", part], timeout=120, check=True,
                           creationflags=CREATE_NO_WINDOW)
            os.replace(part, out)
            extra = f"，对齐关键帧 -{want - start:.2f}s" if kf and start < want else ""
            self._log(f"已剪辑：{os.path.basename(out)}（起点 {start:.2f}s{extra}）")
            os.startfile(CLIP_DIR)
        except Exception as exc:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
            messagebox.showerror("剪辑失败", str(exc))

    # ---------- 战绩 ----------
    def _build_stats(self):
        f = self.pages["stats"]
        bar = tk.Frame(f, bg=BG)
        bar.pack(fill="x", pady=(6, 8))
        b_entry = self.button(bar, "录入本局", self._open_stats_form, primary=True, width=6)
        b_entry.configure(padx=18, pady=9)
        b_entry.pack(side="left")
        b_refresh = self.button(bar, "刷新", self._sync_wegame, width=6)
        b_refresh.configure(padx=18, pady=9)
        b_refresh.pack(side="left", padx=8)
        b_logout = self.button(bar, "退出登录", self._logout_wegame, width=6)
        b_logout.configure(padx=18, pady=9)
        b_logout.pack(side="left")
        self.label(bar, "仅保留最近 50 局", 9, MUTED, bg=BG).pack(side="right")

        self.sv = {k: tk.StringVar() for k in ("agent", "k", "d", "a", "hs", "adr", "fb", "fd")}
        self.stat_index = None
        self._agent_photos = {}

        self.stats_view = stats_ui.StatsView(f, self, ScrollArea)
        self.stats_view.pack(fill="both", expand=True)

        # 没有战绩时的前置引导页（扫码连接 WeGame）
        self.stats_landing = wegame_ui.LandingPanel(
            f, on_connect=self._open_wegame_login, on_demo=self._load_demo_stats)
        self.stats_landing.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._refresh_stats()
    # ---------- WeGame 战绩接入 ----------
    _WG_NAMES = {}

    def _wegame_names(self, kind):
        """assets/wegame/{agents,maps}.json 里的 uuid/路径 → 中文名。"""
        if kind in self._WG_NAMES:
            return self._WG_NAMES[kind]
        table = {}
        try:
            path = os.path.join(BASE, "assets", "wegame", f"{kind}.json")
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f).get("data", [])
            if kind == "agents":
                for a in data:
                    table[str(a.get("uuid", "")).lower()] = a.get("displayName", "")
            else:
                for m in data:
                    url = m.get("mapUrl") or ""
                    parts = [p for p in url.split("/") if p and p.lower() not in ("game", "maps")]
                    for key in (parts[-1] if parts else "", parts[-2] if len(parts) > 1 else ""):
                        if key:
                            table.setdefault(key.lower(), m.get("displayName", ""))
        except Exception:
            table = {}
        self._WG_NAMES[kind] = table
        return table

    def _logout_wegame(self):
        """退出登录：清空战绩、删除 WeGame 凭据，回到登录页，下次登录重新拉取。"""
        # 关掉开着的扫码窗口
        try:
            dlg = getattr(self, "_login_dialog", None)
            if dlg is not None and dlg.winfo_exists():
                dlg.destroy()
        except Exception:
            pass
        # 删除 WeGame 登录凭据
        try:
            auth = wegame_client.AUTH_PATH
            if os.path.exists(auth):
                try:
                    os.remove(auth)
                except PermissionError:
                    os.chmod(auth, 0o666)
                    os.remove(auth)
        except Exception:
            pass
        # 清空战绩数据与内存缓存
        self.stats = []
        try:
            self._battle_cache = {}
        except Exception:
            pass
        try:
            save_json(STATS, self.stats)
        except Exception:
            pass
        # 收起侧边抽屉
        try:
            sv = getattr(self, "stats_view", None)
            drawer = getattr(sv, "_drawer", None) if sv is not None else None
            if drawer is not None and drawer.winfo_exists():
                drawer.withdraw()
        except Exception:
            pass
        # 回到登录界面
        self._refresh_stats()
        try:
            if hasattr(self, "stats_landing"):
                self.stats_landing.place(relx=0, rely=0, relwidth=1, relheight=1)
                self.stats_landing.lift()
        except Exception:
            pass
        self._log("已退出 WeGame 登录：已清空战绩数据，下次登录将重新从 WeGame 拉取")

    def _open_wegame_login(self):
        anchor = getattr(self, "stats_landing", None)
        self._login_dialog = wegame_ui.LoginDialog(self, on_success=self._on_wegame_login, anchor=anchor)

    def _build_roster(self, players, agents, subject):
        roster = []
        for p in players:
            ph = float(p.get("totalHeadshots") or 0)
            pb = float(p.get("totalBodyshots") or 0)
            pl = float(p.get("totalLegshots") or 0)
            ptot = ph + pb + pl
            pdmg = float(p.get("totalDamage") or 0)
            prd = int(p.get("statsRoundsPlayed") or 0) or 0
            roster.append({
                "name": p.get("name") or "",
                "uid": p.get("subject") or "",
                "agent": agents.get(str(p.get("characterId", "")).lower(), ""),
                "team": p.get("teamId") or "",
                "k": int(p.get("statsKills") or 0),
                "d": int(p.get("statsDeaths") or 0),
                "a": int(p.get("statsAssists") or 0),
                "hs": round(ph / ptot * 100, 1) if ptot else "",
                "adr": round(pdmg / prd) if (pdmg and prd >= 5) else "",
                "score": int(round(float(p.get("performanceScore") or 0))),
                "is_me": str(p.get("subject")) == subject,
            })
        return roster

    def _ensure_players_async(self, row, done=None):
        """老对局没有十人数据时，按需补拉一次详情（不阻塞界面）。"""
        if row.get("players"):
            return False
        mid = row.get("match_id")
        subject = str(row.get("subject") or "")
        cred = wegame_client.load_credential()
        if not mid or not cred:
            return False

        def work():
            try:
                raw = wegame_client.get_battle_detail(cred, mid, subject) or {}
                bd = raw.get("battle_detail") or {}
                agents = self._wegame_names("agents")
                roster = self._build_roster(bd.get("players") or [], agents, subject)
                row["players"] = roster or row.get("players") or []
                try:
                    data = load_json(STATS, [])
                    for i, old in enumerate(data):
                        if old.get("match_id") == mid:
                            data[i] = row
                            break
                    save_json(STATS, data)
                except Exception:
                    pass
                self.events.put(("players_ready", (row, done)))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()
        return True

    def _sync_wegame(self):
        """用已保存的票据同步；没有票据就引导扫码。"""
        cred = wegame_client.load_credential()
        if not cred:
            self._open_wegame_login()
            return
        self._manual_refresh = True
        if getattr(self, "_sync_busy", False):
            self._log("WeGame 正在同步，完成后会自动更新…")
            return
        self._sync_busy = True
        self._log("正在用已保存的票据同步 WeGame 战绩…")

        def work():
            try:
                cred2 = wegame_client.refresh_credential(cred)
                try:
                    wegame_client.save_credential(cred2)
                except Exception as exc:
                    self.events.put(f"票据暂存失败（不影响本次刷新）：{exc}")
                battles = []
                for _ in range(3):
                    try:
                        battles = wegame_client.get_battle_list_paged(cred2, limit=50)
                    except Exception:
                        battles = []
                    if battles:
                        break
                    time.sleep(1.2)
                if not battles:
                    self._manual_refresh = False
                    self.events.put("WeGame 没有返回可用的对局")
                    return
                battles = battles[:50]
                details = {}
                done = {"n": 0}
                lock = threading.Lock()

                def fetch(b):
                    mid = b.get("apEventId")
                    try:
                        details[mid] = wegame_client.get_battle_detail(cred2, mid) or {}
                    except Exception:
                        details[mid] = {}
                    with lock:
                        done["n"] += 1
                        if done["n"] % 10 == 0:
                            self.events.put(f"正在更新 WeGame 数据 {done['n']}/{len(battles)} 场…")

                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(fetch, battles))

                rows = []
                for b in battles:
                    try:
                        rows.append(self._battle_to_stat(cred2, b, detail_raw=details.get(b.get("apEventId"), {})))
                        try:
                            self._battle_cache[b.get('apEventId')] = b
                        except Exception:
                            pass
                    except Exception as exc:
                        self.events.put(f"解析一场对局失败：{exc}")
                self.events.put(("wegame_synced", rows))
            except Exception as exc:
                self._manual_refresh = False
                self.events.put(f"WeGame 同步失败：{exc}")
            finally:
                self._sync_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _on_wegame_login(self, cred):
        self._log("WeGame 登录成功，正在同步战绩…")
        self._sync_busy = True

        def work():
            try:
                battles = wegame_client.get_battle_list_paged(cred, limit=50)
                rows = []
                for b in battles[:50]:
                    try:
                        rows.append(self._battle_to_stat(cred, b, with_detail=True))
                        if len(rows) % 10 == 0:
                            self.events.put(f"正在更新 WeGame 数据 {len(rows)}/50 场…")
                        try:
                            self._battle_cache[b.get('apEventId')] = b
                        except Exception:
                            pass
                    except Exception as exc:
                        self.events.put(f"解析一场对局失败：{exc}")
                self.events.put(("wegame_synced", rows))
            except Exception as exc:
                self.events.put(f"WeGame 战绩读取失败：{exc}")
            finally:
                self._sync_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _wegame_map_table(self):
        """mapId 路径 → {name, uuid, icon}（用于地图名/地图图片）。"""
        if "mapfull" in self._WG_NAMES:
            return self._WG_NAMES["mapfull"]
        table = {}
        try:
            path = os.path.join(BASE, "assets", "wegame", "maps.json")
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f).get("data", [])
            for m in data:
                parts = [p for p in (m.get("mapUrl") or "").split("/")
                         if p and p.lower() not in ("game", "maps")]
                info = {"name": m.get("displayName", ""),
                        "uuid": m.get("uuid", ""),
                        "icon": m.get("listViewIcon") or m.get("displayIcon") or m.get("splash") or ""}
                for key in (parts[-1] if parts else "", parts[-2] if len(parts) > 1 else ""):
                    if key:
                        table.setdefault(key.lower(), info)
        except Exception:
            table = {}
        self._WG_NAMES["mapfull"] = table
        return table

    def _battle_to_stat(self, cred, battle, with_detail=True, detail_raw=None):
        """把 WeGame 一场对局映射成我们战绩页的字段（用真实字段名）。"""
        agents = self._wegame_names("agents")
        maps = self._wegame_names("maps")

        detail = {}
        try:
            if detail_raw is not None:
                raw = detail_raw
            else:
                raw = wegame_client.get_battle_detail(cred, battle.get("apEventId")) or {} if with_detail else {}
            detail = raw.get("battle_detail") or {}
        except Exception:
            detail = {}

        players = detail.get("players") or []
        subject = str(battle.get("subject") or "")
        me = next((p for p in players if str(p.get("subject")) == subject), {})

        def g(src, *keys, default=""):
            for k in keys:
                if isinstance(src, dict) and src.get(k) not in (None, ""):
                    return src[k]
            return default

        k = g(me, "statsKills") or g(battle, "statsKills", default=0)
        d = g(me, "statsDeaths") or g(battle, "statsDeaths", default=0)
        a = g(me, "statsAssists") or g(battle, "statsAssists", default=0)

        heads = float(g(me, "totalHeadshots", default=0) or 0)
        body = float(g(me, "totalBodyshots", default=0) or 0)
        legs = float(g(me, "totalLegshots", default=0) or 0)
        hs = round(heads / (heads + body + legs) * 100, 1) if (heads + body + legs) else ""

        damage = float(g(me, "totalDamage", default=0) or 0)
        rounds = g(me, "statsRoundsPlayed") or g(battle, "statsRoundsPlayed") or g(battle, "roundsPlayed") or 0
        try:
            rounds = int(rounds)
        except Exception:
            rounds = 0
        # 死斗 / 乱斗只有 1 "回合"，ADR 没有意义，不硬算
        adr = round(damage / rounds) if (damage and rounds >= 5) else ""

        # 时间：优先 dtEventTime（"2026-12-13 23:36:56"），否则 gameStartMillis
        tstr = str(g(battle, "dtEventTime", default="")).strip()
        if tstr:
            t = tstr[:16]
        else:
            try:
                ms = int(g(battle, "gameStartMillis", default=0) or 0)
                t = time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))
            except Exception:
                t = time.strftime("%Y-%m-%d %H:%M")

        agent = agents.get(str(battle.get("characterId", "")).lower(), "")
        map_path = str(battle.get("mapId") or g(detail.get("playerGameView") or {}, "mapId", default=""))
        parts = [p for p in map_path.split("/") if p]
        map_info = {}
        for key in ((parts[-1] if parts else ""), (parts[-2] if len(parts) > 1 else "")):
            if key and key.lower() in self._wegame_map_table():
                map_info = self._wegame_map_table()[key.lower()]
                break
        map_name = map_info.get("name") or (parts[-1] if parts else "")
        map_id = map_info.get("uuid") or ""
        map_icon = map_info.get("icon") or ""

        roster = self._build_roster(players, agents, subject)

        score = g(me, "performanceScore", default="")
        if score in ("", None):
            score = g(battle, "performanceScore", default="")
        try:
            score = int(round(float(score)))
        except Exception:
            score = 0
        if score <= 0:
            score = ""            # 死斗/乱斗没有表现分，留空不冒充
        won = str(g(battle, "wonMatch", default="")) in ("1", "True", "true")
        rw = int(g(battle, "roundsWon", default=0) or 0)
        played = int(g(battle, "roundsPlayed", default=0) or g(me, "statsRoundsPlayed", default=0) or 0)
        rl = max(0, played - rw) if played and rw else int(g(battle, "roundsLost", default=0) or 0)
        queue = str(g(battle, "queueId", default=""))
        mode = {"competitive": "竞技", "unrated": "普通", "deathmatch": "死斗",
                "hurm": "团队乱斗", "swiftplay": "极速", "spikerush": "速攻",
                "ggteam": "超激进", "onefa": "一对一", "newmap": "新地图"}.get(queue, queue)
        # 死斗 / 乱斗没有胜负与比分概念，留空
        team_mode = queue in ("competitive", "unrated", "swiftplay", "spikerush", "ggteam")

        return {
            "time": t,
            "agent": agent,
            "k": k, "d": d, "a": a,
            "hs": hs, "adr": adr,
            "kda": round((int(k or 0) + int(a or 0)) / max(1, int(d or 0)), 2),
            "kd": round(int(k or 0) / max(1, int(d or 0)), 2),
            "fb": g(me, "firstKillCount", default=""),
            "fd": g(me, "firstDeathCount", default=""),
            "score": score,                                       # 表现分（上限 500）
            "map": map_name,
            "map_id": map_id,
            "map_icon": map_icon,
            "mode": mode,
            "result": ("胜利" if won else "失败") if team_mode else "",
            "score_line": f"{rw}/{rl}" if (team_mode and (rw or rl)) else "",
            "rounds": rounds,
            "queue": queue,
            "match_id": battle.get("apEventId") or "",
            "players": roster,
            "subject": subject,
            "source": "wegame",
        }

    def _load_demo_stats(self):
        """填充一条示例数据（只在内存里，不落盘）。"""
        demo = {
            "time": time.strftime("%Y-%m-%d %H:%M"),
            "agent": "暮蝶", "k": "33", "d": "18", "a": "6",
            "hs": "34.2", "adr": "210", "fb": "1", "fd": "0",
            "score": "436", "map": "莲华古城", "result": "胜利",
            "score_line": "13/10", "source": "demo",
        }
        self.stats = [demo] + [r for r in self.stats if r.get("source") != "demo"]
        self._log("已载入示例战绩（仅内存展示，不会保存）")
        self._refresh_stats()

    def _open_stats_form(self):
        win = tk.Toplevel(self)
        win.title("录入本局战绩")
        try:
            win.iconbitmap(os.path.join(BASE, "app.ico"))
        except Exception:
            pass
        win.configure(bg=CARD)
        win.resizable(False, False)
        win.transient(self)
        body = tk.Frame(win, bg=CARD)
        body.pack(fill="both", expand=True, padx=22, pady=18)
        tk.Label(body, text="录入本局", bg=CARD, fg=TEXT, font=(FONT, 12, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))
        fields = [("特工", "agent", 14), ("K", "k", 6), ("D", "d", 6), ("A", "a", 6),
                  ("爆头率%", "hs", 8), ("回合伤害", "adr", 8), ("首杀", "fb", 6), ("首死", "fd", 6)]
        for i, (label, key, width) in enumerate(fields):
            r, c = divmod(i, 4)
            self.label(body, label, 9, MUTED).grid(row=1 + r * 2, column=c, sticky="w", pady=(0, 4))
            self.entry(body, self.sv[key], width).grid(row=2 + r * 2, column=c, sticky="w",
                                                       padx=(0, 16), pady=(0, 10))
        btns = tk.Frame(body, bg=CARD)
        btns.grid(row=5, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.button(btns, "保存", lambda: (self._save_stats(), win.destroy()), primary=True).pack(side="left")
        self.button(btns, "取消", win.destroy).pack(side="left", padx=8)

    def _open_captures(self):
        path = launcher_ocr.CAPTURE_DIR
        os.makedirs(path, exist_ok=True)
        os.startfile(path)

    def _grab_agent_icons(self):
        pass          # 已改为使用内置的官方头像素材，此入口停用

    def _save_stats(self):
        row = {k: v.get().strip() for k, v in self.sv.items()}
        if not row.get("k") and not row.get("d"):
            messagebox.showinfo("战绩", "至少填 K 和 D")
            return
        row["time"] = time.strftime("%Y-%m-%d %H:%M")
        self.stats.insert(0, row)
        self.stats = self.stats[:50]
        save_json(STATS, self.stats)
        for v in self.sv.values():
            v.set("")
        self._log("已保存一局战绩")
        self._refresh_stats()

    def _hide_popups(self, event=None):
        """主窗最小化或收进托盘时，收起所有浮动窗口（提示框/抽屉/扫码/视频播放器等）。"""
        try:
            if event is not None and event.widget is not self:
                return
        except Exception:
            pass
        try:
            if getattr(self, "_toast_win", None) is not None and self._toast_win.winfo_exists():
                self._toast_win.destroy()
        except Exception:
            pass
        # 递归收起所有 Toplevel 子窗口（录制视频播放器、二维码弹窗、抽屉、对话框等）
        stack = [self]
        while stack:
            node = stack.pop()
            try:
                children = node.winfo_children()
            except Exception:
                continue
            for child in children:
                if isinstance(child, tk.Toplevel):
                    try:
                        if child.winfo_exists():
                            child.withdraw()
                    except Exception:
                        pass
                stack.append(child)

    def _toast(self, text, ms=1800):
        """右下角轻提示：白底卡片 + 红点，自动消失。"""
        try:
            if getattr(self, "_toast_win", None) is not None and self._toast_win.winfo_exists():
                self._toast_win.destroy()
        except Exception:
            pass
        top = tk.Toplevel(self)
        top.overrideredirect(True)
        top.configure(bg=BORDER)
        card = tk.Frame(top, bg=CARD)
        card.pack(padx=1, pady=1)
        tk.Label(card, text=text, bg=CARD, fg=ACCENT,
                 font=(FONT, 13)).pack(padx=34, pady=16)
        top.withdraw()
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        # 以「战绩」内容卡片为中心（不含左侧总列表）
        target = self.pages.get("stats") if hasattr(self, "pages") else None
        if target is None or not target.winfo_exists():
            target = self
        x = target.winfo_rootx() + (target.winfo_width() - w) // 2
        y = target.winfo_rooty() + (target.winfo_height() - h) // 2
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.deiconify()
        top.lift()
        try:
            top.attributes("-topmost", True)
        except Exception:
            pass
        self._toast_win = top
        self.after(ms, lambda: top.destroy() if top.winfo_exists() else None)

    def _refresh_stats(self):
        if hasattr(self, "stats_view"):
            try:
                self.stats_view.refresh(self.stats)
            except Exception as exc:
                self._log(f"战绩页刷新失败：{exc}")
        if hasattr(self, "stats_landing"):
            if self.stats:
                self.stats_landing.place_forget()
            else:
                self.stats_landing.place(relx=0, rely=0, relwidth=1, relheight=1)
                self.stats_landing.lift()
    def _select_stat(self, idx):
        self.stat_index = idx
        for i, (row, widgets) in enumerate(self.stat_rows):
            bg = "#E8EEF9" if i == idx else CARD
            for w in widgets:
                w.configure(bg=bg)
        self._show_stat_detail(self.stats[idx] if idx is not None and idx < len(self.stats) else None)

    def _show_stat_detail(self, row):
        for w in self.stat_detail.winfo_children():
            w.destroy()
        if not row:
            self.label(self.stat_detail, "选中左侧一局查看详情", 10, MUTED).pack(anchor="w")
            return

        head = tk.Frame(self.stat_detail, bg=CARD)
        head.pack(fill="x")
        left = tk.Frame(head, bg=CARD)
        left.pack(side="left", anchor="nw")

        self.label(left, row.get("time", ""), 10, MUTED).pack(anchor="w")
        self.label(left, row.get("agent") or "未填写特工", 15, TEXT, True).pack(anchor="w", pady=(2, 12))

        big = tk.Frame(left, bg=CARD)
        big.pack(anchor="w", pady=(0, 14))
        for label, value, color in (("击杀", row.get("k", "-"), ACCENT),
                                    ("死亡", row.get("d", "-"), TEXT),
                                    ("助攻", row.get("a", "-"), TEXT)):
            box = tk.Frame(big, bg=CARD)
            box.pack(side="left", padx=(0, 46))
            tk.Label(box, text=str(value or "-") or "-", bg=CARD, fg=color,
                     font=("Consolas", 32, "bold")).pack(anchor="w")
            self.label(box, label, 9, MUTED).pack(anchor="w")

        grid = tk.Frame(left, bg=CARD)
        grid.pack(anchor="w")
        items = [("爆头率", f"{row.get('hs') or '-'}%"), ("回合伤害", row.get("adr") or "-"),
                 ("首杀", row.get("fb") or "-"), ("首死", row.get("fd") or "-")]
        if row.get("score") not in (None, ""):
            items.insert(0, ("表现分", f"{row.get('score')}/500"))
        for i, (label, value) in enumerate(items):
            box = tk.Frame(grid, bg=CHIP)
            box.grid(row=0, column=i, padx=(0, 10), sticky="w")
            tk.Label(box, text=str(value), bg=CHIP, fg=TEXT,
                     font=("Consolas", 15, "bold")).pack(anchor="w", padx=14, pady=(8, 0))
            self.label(box, label, 9, MUTED, bg=CHIP).pack(anchor="w", padx=14, pady=(0, 8))

        # 右上：地图名（红色大字）+ 结果
        right = tk.Frame(head, bg=CARD)
        right.pack(side="right", anchor="ne")
        if row.get("map"):
            tk.Label(right, text=row["map"], bg=CARD, fg=ACCENT,
                     font=(FONT, 22, "bold")).pack(anchor="e")
        if row.get("score_line") or row.get("result"):
            line = " ".join(x for x in (row.get("result", ""), row.get("score_line", "")) if x)
            tk.Label(right, text=line, bg=CARD,
                     fg=GOOD if row.get("result") == "胜利" else ACCENT,
                     font=(FONT, 10, "bold")).pack(anchor="e", pady=(2, 0))

        players = row.get("players") or []
        if players:
            tk.Frame(self.stat_detail, bg=BORDER, height=1).pack(fill="x", pady=(14, 10))
            self._build_scoreboard(self.stat_detail, players)
        try:
            self.stat_area.refresh()
        except Exception:
            pass

    def _build_scoreboard(self, parent, players):
        """按队伍画出全部参赛者的战绩表（仿 WeGame 记分板）。"""
        cols = [("", 168), ("K/D/A", 66), ("KDA", 52), ("部署/拆除", 66),
                ("率先/多重", 78), ("回合均伤", 62), ("精准击败", 62), ("表现评分", 58)]
        teams = [("win", "胜利", "#E9F4EE", GOOD), ("lose", "失败", "#FBE9E9", ACCENT)]
        for key, title, head_bg, head_fg in teams:
            rows = [p for p in players if p.get("team") == key]
            if not rows:
                continue
            block = tk.Frame(parent, bg=CARD)
            block.pack(fill="x", pady=(0, 8))
            for i, (_, w) in enumerate(cols):
                # 列宽随窗口伸展：名字列占 3 份，其余各 1 份
                block.grid_columnconfigure(i, minsize=w, weight=3 if i == 0 else 1)

            # 表头：结果 + 列名
            first_label = title
            score = rows[0].get("score_line") or ""
            head_cell = tk.Frame(block, bg=head_bg)
            head_cell.grid(row=0, column=0, sticky="nsew")
            tk.Label(head_cell, text=first_label, bg=head_bg, fg=head_fg,
                     font=(FONT, 11, "bold")).pack(side="left", padx=10, pady=6)
            for i, (name, _) in enumerate(cols[1:], start=1):
                tk.Label(block, text=name, bg=head_bg, fg=MUTED, font=(FONT, 9),
                         anchor="center").grid(row=0, column=i, sticky="nsew", ipady=8)

            for r, p in enumerate(rows, start=1):
                cell = tk.Frame(block, bg=CARD)
                cell.grid(row=r, column=0, sticky="nsew", pady=1)
                icon = agent_icons.icon_path(p.get("agent"))
                if icon:
                    try:
                        from PIL import Image, ImageTk
                        im = Image.open(icon).convert("RGBA").resize((24, 24), Image.LANCZOS)
                        ph = ImageTk.PhotoImage(im)
                        self._agent_photos[f"{key}_{r}"] = ph      # 唯一键，避免被回收
                        tk.Label(cell, image=ph, bg=CARD).pack(side="left", padx=(2, 5), pady=2)
                    except Exception:
                        pass
                name = p.get("name", "")
                if len(name) > 11:
                    name = name[:10] + "…"
                tk.Label(cell, text=name, bg=CARD, fg=TEXT, font=(FONT, 9),
                         anchor="w").pack(side="left", pady=4)
                values = [f"{p.get('k', '')}/{p.get('d', '')}/{p.get('a', '')}",
                          p.get("kda", ""), p.get("plant", ""), p.get("first", ""),
                          p.get("adr", ""), p.get("hs", ""), p.get("rating", "")]
                for i, v in enumerate(values, start=1):
                    bold = i == len(values)
                    tk.Label(block, text=str(v), bg=CARD,
                             fg=TEXT if not bold else ACCENT,
                             font=(FONT, 9, "bold") if bold else (FONT, 9),
                             anchor="center").grid(row=r, column=i, sticky="nsew", pady=1)

    def _delete_stat(self):
        if self.stat_index is None or self.stat_index >= len(self.stats):
            messagebox.showinfo("战绩", "先选中左侧一局")
            return
        row = self.stats[self.stat_index]
        if not messagebox.askokcancel("删除记录", f"删除这局记录（{row.get('time', '')}）？", parent=self):
            return
        self.stats.pop(self.stat_index)
        save_json(STATS, self.stats)
        self.stat_index = None
        self._refresh_stats()

    def _start_capture(self):
        if self._capturing:
            self._log("正在抓取中，请稍候…")
            return
        self._capturing = True
        self._log("开始抓取赛后战绩…")

        def work():
            try:
                stats, logs, ok = launcher_ocr.capture_match(progress=lambda m: self.events.put(m))
            except Exception as exc:
                stats, logs, ok = {}, [f"抓取异常：{exc}"], False
            self.events.put(("capture_done", (stats, logs, ok)))

        threading.Thread(target=work, daemon=True).start()

    def _apply_capture(self, stats, logs, ok):
        self._capturing = False
        self._battle_cache = {}
        self._manual_refresh = False
        for line in logs:
            self._log(line)
        if not ok or not stats:
            self._log("未解析到有效战绩（可手动录入）")
            return
        uncertain = stats.get("_uncertain") or []
        for key in ("k", "d", "a", "hs", "adr", "fb", "fd"):
            v = stats.get(key)
            if v is None or v == "":
                continue
            self.sv[key].set(f"{v:g}" if isinstance(v, float) else str(v))
        if stats.get("score"):
            line = f"比分 {stats['score']}"
            if stats.get("duration"):
                line += f"　时长 {stats['duration']}"
            self._log(line)
        if uncertain:
            self._log("⚠ 待确认：" + "、".join(uncertain) + "（截图存在 _captures，可对照修改）")
        else:
            self._log("已回填，字段校验通过，请核对后保存")
        self._open_stats_form()          # 弹出录入窗口，核对后点保存

    # ---------- 公共 ----------
    def _log(self, msg):
        try:
            self.log.insert("end", f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            self.log.see("end")
        except Exception:
            pass

    def _watch_match(self):
        """每 3 秒识别一次顶部 HUD：进入局内开始录制，HUD 连续消失判定结束。"""
        import ocr_engine
        dbg = os.path.join(BASE, "_logs", "hud.log")
        os.makedirs(os.path.dirname(dbg), exist_ok=True)
        watcher = match_watch.MatchWatcher(interval=3, miss_limit=3, debug_log=dbg)
        while True:
            try:
                if self.game_running and self._auto_on and self.auto_mode == "idle":
                    ev = watcher.poll()
                    if ev == "started":
                        self.events.put(("match_start", None))
                    elif ev == "ended":
                        self.events.put(("match_end", None))
                else:
                    watcher.in_match = False
                    watcher._miss = 0
                    ocr_engine.release_if_idle()
            except Exception as exc:
                try:
                    with open(dbg, "a", encoding="utf-8") as f:
                        f.write(f"{time.strftime('%H:%M:%S')} 看门狗异常: {exc}\n")
                except Exception:
                    pass
            time.sleep(3)

    def _stop_recording(self):
        if self.recorder.running:
            self._toggle_record()
            self._log("对局结束，录像已保存")

    def _watch_game(self):
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        while True:
            try:
                snap = k32.CreateToolhelp32Snapshot(2, 0)
                running = False
                if snap and snap != -1:
                    class PE32(ctypes.Structure):
                        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
                    pe = PE32()
                    pe.dwSize = ctypes.sizeof(PE32)
                    ok = k32.Process32First(snap, ctypes.byref(pe))
                    while ok:
                        if pe.szExeFile.decode("mbcs", errors="ignore").lower() == GAME_PROC.lower():
                            running = True
                            break
                        ok = k32.Process32Next(snap, ctypes.byref(pe))
                    k32.CloseHandle(snap)
                if running and not self.game_was_running:
                    self.events.put(("game_start", None))
                elif not running and self.game_was_running:
                    self.events.put(("game_stop", None))
                self.game_was_running = running
                self.game_running = running
            except Exception:
                pass
            time.sleep(3)

    def _check_recorder(self):
        """录制自检：ffmpeg 进程退出/采集卡住，或 OBS 录制中断，都保存已录内容并复位。"""
        r = self.recorder
        if getattr(r, "backend", "ffmpeg") == "obs":
            if getattr(r, "_obs_active", False):
                now = time.time()
                if now - getattr(r, "_obs_started", 0) > 3 and now - getattr(self, "_obs_poll", 0) > 2:
                    self._obs_poll = now
                    self._obs_check_async()
            return
        proc = getattr(r, "proc", None)
        if proc is not None and proc.poll() is None:
            now = time.time()
            if now - getattr(self, "_last_boost", 0) > 2:
                self._last_boost = now
                try:
                    r.boost()
                except Exception:
                    pass
            stall = r.stalled_seconds()
            if stall >= 20 and not getattr(self, "_stall_recovering", False):
                self._stall_recovering = True
                self._log(f"⚠ 录制 {stall:.0f} 秒没有新画面，正在自动恢复…")
                self.after(0, self._recover_recording)
            elif stall < 5:
                self._stall_recovering = False
            return
        if proc is None:
            return
        path, markers, started = r.path, list(r.markers), r.started_at
        r.proc = None
        r.path = None
        meta = None
        try:
            if path and os.path.exists(path) and os.path.getsize(path) > 1024:
                meta = {
                    "video": os.path.basename(path),
                    "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
                    "duration": round(ffmpeg_duration(path), 2),
                    "markers": markers,
                }
                save_json(path + MARKERS_SUFFIX, meta)
        except Exception:
            meta = None
        self._stop_kill_monitor()
        self.btn_rec.config(text="开始录制")
        self._sync_state_chip()
        if meta:
            self._log(f"⚠ 录制被意外中断，已保存已录部分：{meta['video']}（{fmt_time(meta['duration'])}）")
        else:
            self._log("⚠ 录制被意外中断，且没有录到有效内容")
        try:
            self.refresh_library()
        except Exception:
            pass

    def _tick(self):
        if not getattr(self, "_alive", True):
            return
        try:
            self._check_recorder()
            try:
                self._auto_on = bool(self.var_auto.get())   # 主线程读一次，后台线程只用这个布尔值
            except Exception:
                pass
            try:
                while True:
                    ev = self.events.get_nowait()
                    if isinstance(ev, tuple):
                        kind, payload = ev
                        if kind == "game_start":
                            self._log("检测到游戏已启动，等待进入局内…")
                        elif kind == "game_stop":
                            if self.recorder.running:
                                self._log("游戏已退出，停止录制")
                                self._toggle_record()
                        elif kind == "match_start":
                            if self.var_auto.get() and not self.recorder.running:
                                self._toggle_record()
                                self._log("检测到进入局内，开始录制")
                        elif kind == "match_end":
                            if self.recorder.running:
                                self._log("检测到对局结束，2 秒后停止录制")
                                self.after(2000, self._stop_recording)
                        elif kind == "capture_stats":
                            self._start_capture()
                        elif kind == "capture_done":
                            self._apply_capture(*payload)
                        elif kind == "tray_open":
                            self._show_window()
                        elif kind == "wegame_synced":
                            rows = payload or []
                            if rows:
                                keep = [r for r in self.stats if r.get("source") != "wegame"]
                                self.stats = (rows + keep)[:50]
                                save_json(STATS, self.stats)
                                self._log(f"WeGame 同步完成：{len(rows)} 场（表现分上限 500）")
                                self._refresh_stats()
                                if getattr(self, "_manual_refresh", False):
                                    self._manual_refresh = False
                                    self._toast("刷新成功")
                            else:
                                self._manual_refresh = False
                                self._log("WeGame 没有返回可用的对局")
                        elif kind == "obs_interrupted":
                            self._on_obs_interrupted(payload)
                        elif kind == "players_ready":
                            try:
                                row, cb = payload
                                if cb:
                                    cb()
                            except Exception:
                                pass
                        elif kind == "tray_quit":
                            self._quit_app()
                            break
                        elif kind == "agent_icons_done":
                            n = len(payload) if isinstance(payload, list) else 0
                            self._log(f"英雄头像已更新：{n} 个")
                            self._refresh_stats()
                        elif kind == "multikill":
                            ts, n = payload
                            label = {2: "双杀", 3: "三杀", 4: "四杀", 5: "五杀"}.get(n, f"{n} 杀")
                            if self.recorder.running:
                                t = ts - self.recorder.started_at
                                if 0 <= t <= self.recorder.elapsed():
                                    self.recorder.add_marker_at(t)
                                    self._log(f"★ 侦测到{label}，已在 {fmt_time(t)} 自动打点")
                                else:
                                    self._log(f"★ 侦测到{label}，但不在录制区间内，未打点")
                            else:
                                self._log(f"★ 侦测到{label}，当前未录制，未打点")
                    else:
                        self._log(ev)
            except queue.Empty:
                pass

            if not getattr(self, "_alive", True):
                return

            if self.recorder.running:
                dur = fmt_time(self.recorder.elapsed())
                marks = str(len(self.recorder.markers))
                size = "--"
                if self.recorder.path and os.path.isfile(self.recorder.path):
                    size = f"{os.path.getsize(self.recorder.path) / 1048576:.0f} MB"
                self.metric_vars["dur"].set(dur)
                self.metric_vars["marks"].set(marks)
                self.metric_vars["size"].set(size)
                self.chip.config(text="● 录制中", fg=ACCENT)
                self.btn_rec.config(text="停止录制")
            else:
                self.metric_vars["dur"].set("--")
                self.metric_vars["marks"].set("--")
                self.metric_vars["size"].set("--")
                if self.auto_mode == "off":
                    self.chip.config(text="● 关闭", fg=ACCENT)
                else:
                    self.chip.config(text="● 待机", fg=MUTED)
        except Exception:
            if getattr(self, "_alive", True):
                self._on_tk_error(*sys.exc_info())
        finally:
            if getattr(self, "_alive", True):
                try:
                    if self.winfo_exists():
                        self.after(500, self._tick)
                except Exception:
                    pass

    def _on_close(self):
        """关闭窗口 = 收进通知区域继续后台运行；真正的退出在托盘菜单里。"""
        if self.tray is None:
            self._start_tray()
        if self.tray is None:          # 托盘创建失败就不要留个看不见的进程
            self._quit_app()
            return
        self.withdraw()
        try:
            self._log("已收进通知区域（右键图标可打开或退出）")
        except Exception:
            pass

    def _quit_app(self):
        """真正退出：停托盘、停录制、关闭随包 OBS、销毁窗口。"""
        self._alive = False
        try:
            if self.tray:
                self.tray.stop()
                self.tray = None
        except Exception:
            pass
        self._stop_kill_monitor()
        if self.recorder.running:
            self.recorder.stop()
        try:
            obs_control.stop_obs()
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    # 单实例：已在运行则把它的窗口叫出来，然后退出（避免两个实例同时录屏）
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ValorantClipStudioInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
        try:
            hwnd = ctypes.windll.user32.FindWindowW("ValorantClipStudioTray", None)
            if hwnd:
                ctypes.windll.user32.PostMessageW(hwnd, 0x0400 + 21, 0, 0)   # WM_TRAY_SHOW
        except Exception:
            pass
        sys.exit(0)

    _app = App()
    _app._start_tray()                 # 常驻托盘：程序一启动就在，不等到关闭时才有
    try:
        threading.Thread(target=obs_control.start_obs, daemon=True).start()
    except Exception:
        pass
    if "--tray" in sys.argv:
        _app.withdraw()
    else:
        _app.withdraw()
        Splash(_app, os.path.join(BASE, "app.ico"),
               on_done=lambda: _app.deiconify())
    _app.mainloop()



