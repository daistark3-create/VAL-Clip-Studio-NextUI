# -*- coding: utf-8 -*-
"""killfeed.py —— 实时侦测自己的击杀 / 多杀（读右上角击杀播报）。

原理（对标 EVO 的对局中读屏）：
  1. 每 interval 秒截一次屏幕右上角的击杀播报区域
  2. RapidOCR 读出每条播报的"击杀者 / 被击杀者"
  3. 击杀者 == 自己 → 记一次击杀（同一对播报 12 秒内只算一次，避免播报还挂在屏幕上被重复计数）
  4. 8 秒内累计 ≥2 次 → 判定多杀，记录爆发起点与人数，供录制打点/自动剪辑使用

只用屏幕像素，不碰游戏（不注入、不读内存、不模拟输入）。
"""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np
from PIL import ImageGrab

import ocr_engine

# 击杀播报区域（占屏幕的比例）：左、上、右、下
ROI = (0.68, 0.015, 1.0, 0.20)
UPSCALE = 2                 # 小字放大后识别更稳
DEDUPE_SECONDS = 12.0       # 同一条播报的存活时间
BURST_SECONDS = 8.0         # 多杀判定窗口
MIN_BRIGHTNESS = 8.0        # 低于这个平均亮度视为黑屏（独占全屏常见）


def _row_group(items, tol=14):
    """按 y 中心把文字分组（同一行播报的文字 y 接近）。"""
    rows = []
    for it in sorted(items, key=lambda d: d["y"]):
        cy = it["y"] + it["h"] / 2
        for row in rows:
            if abs(row["cy"] - cy) <= tol:
                row["items"].append(it)
                break
        else:
            rows.append({"cy": cy, "items": [it]})
    return rows


def parse_feed(items):
    """把 OCR 结果解析成 [(击杀者, 被击杀者), ...]；每行按 x 排序，左为击杀者、右为被击杀者。"""
    out = []
    for row in _row_group(items):
        row["items"].sort(key=lambda d: d["x"])
        words = [d["text"].strip() for d in row["items"] if d["text"].strip()]
        if len(words) >= 2:
            out.append((words[0], words[-1]))
    return out


def is_me(name, me):
    """名字比对：忽略大小写、忽略 # 后面的 tag、忽略空格；防 OCR 漏字短碎片误判。"""
    if not me:
        return False

    def norm(s):
        return (s or "").split("#")[0].replace(" ", "").strip().lower()

    a, b = norm(name), norm(me)
    if not a or not b:
        return False
    if a == b:
        return True
    short_len = min(len(a), len(b))
    long_len = max(len(a), len(b))
    if short_len < 3 or (short_len / long_len) < 0.6:
        return False
    return a.startswith(b) or b.startswith(a)


class Monitor(threading.Thread):
    """击杀播报监视器。回调 on_kill(时间戳, 击杀者, 被击杀者)、on_multikill(起点时间戳, 人数)。"""

    def __init__(self, me, on_kill=None, on_multikill=None, interval=1.5,
                 log=None, region=None):
        super().__init__(daemon=True)
        self.me = me
        self.on_kill = on_kill or (lambda *a: None)
        self.on_multikill = on_multikill or (lambda *a: None)
        self.interval = interval
        self.log = log or (lambda m: None)
        self.region = region          # (x, y, w, h) 屏幕坐标；None = 用 ROI 比例
        self._stop_ev = threading.Event()
        self._seen = {}               # (killer, victim) -> 上次见到的时间
        self._kills = []              # 自己的击杀时间戳
        self._burst_done = 0.0        # 已上报过爆发的最后一个击杀时间
        self._black_warned = False
        self._prev_thumb = None
        self._last_ocr_ts = 0.0

    def stop(self):
        self._stop_ev.set()

    # ---- 截屏 ----
    def _bbox(self):
        if self.region:
            return self.region
        import ctypes
        u = ctypes.windll.user32
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        x = int(sw * ROI[0])
        y = int(sh * ROI[1])
        return x, y, int(sw * ROI[2]), int(sh * ROI[3])

    def _grab(self):
        l, t, r, b = self._bbox()
        return ocr_engine.grab_region((l, t, r, b))

    def _analyze(self, img):
        if img is None or img.size == 0:
            return []
        if float(img.mean()) < MIN_BRIGHTNESS:
            if not self._black_warned:
                self._black_warned = True
                self.log("⚠ 截图几乎是全黑的：独占全屏模式下无法截屏，请改用「无边框窗口化」")
            return []
        # 画面几乎无变化时跳过重复 OCR，显著降低后台录制时的 CPU 占用（最多间隔 6s 强制复检一次）
        now_m = time.monotonic()
        thumb = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (64, 24), interpolation=cv2.INTER_AREA)
        if self._prev_thumb is not None and (now_m - self._last_ocr_ts) < 6.0:
            diff = float(np.abs(thumb.astype(np.int16) - self._prev_thumb.astype(np.int16)).mean())
            if diff < 1.2:
                return []
        self._prev_thumb = thumb
        self._last_ocr_ts = now_m
        if UPSCALE != 1:
            img = cv2.resize(img, None, fx=UPSCALE, fy=UPSCALE, interpolation=cv2.INTER_CUBIC)
        return parse_feed(ocr_engine.read_boxes(img))

    def run(self):
        self.log(f"击杀侦测已启动（玩家={self.me}，每 {self.interval}s 一次）")
        while not self._stop_ev.is_set():
            try:
                now = time.time()
                for killer, victim in self._analyze(self._grab()):
                    key = (killer, victim)
                    last = self._seen.get(key, 0.0)
                    if now - last < DEDUPE_SECONDS:
                        continue           # 播报还挂在屏幕上，不重复计数
                    self._seen[key] = now
                    if is_me(killer, self.me):
                        self._kills.append(now)
                        self.on_kill(now, killer, victim)
                        self._check_burst(now)
            except Exception as exc:
                self.log(f"击杀侦测异常：{exc}")
            self._stop_ev.wait(self.interval)
        self.log("击杀侦测已停止")

    def _check_burst(self, now):
        window = [t for t in self._kills if now - t <= BURST_SECONDS]
        if len(window) < 2:
            return
        if window[0] <= self._burst_done:
            return                     # 这一波已经上报过
        self._burst_done = window[0]
        self.on_multikill(window[0], len(window))
