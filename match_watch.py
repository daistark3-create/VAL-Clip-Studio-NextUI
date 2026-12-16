# -*- coding: utf-8 -*-
"""match_watch.py —— 通过识别游戏 HUD 判断"是否在局内"。

思路：
  * 局内画面的顶部中央一定有比分条 + 回合倒计时（形如 `0:06`）
  * 只截顶部这一条、只识别这一小块，开销很小（约 0.1 秒）
  * 连续几次都识别不到，才认为对局结束（避免切桌面、买枪界面误判）

对外只暴露 is_in_match(img) 和 MatchWatcher。
"""
from __future__ import annotations

import re
import time

import cv2
import numpy as np

# 顶部比分条区域（占屏幕的比例）
HUD_ROI = (0.18, 0.0, 0.82, 0.085)
# 回合计时器是 0:00 ~ 9:59（分钟一位数）；终局比分是 13:10 这种两位分钟，靠这一点区分
TIMER_RE = re.compile(r"(?<!\d)[0-9]\s*[:：]\s*[0-9]{2}(?!\d)")
NUM_RE = re.compile(r"^\d{1,2}$")

def grab_hud():
    """截取顶部 HUD 条，返回 BGR 图；截不到返回 None（与 killfeed 共用单实例 dxcam）。"""
    import ctypes
    import ocr_engine
    u = ctypes.windll.user32
    sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    box = (int(sw * HUD_ROI[0]), int(sh * HUD_ROI[1]), int(sw * HUD_ROI[2]), int(sh * HUD_ROI[3]))
    return ocr_engine.grab_region(box)


def hud_lines(img):
    """识别 HUD 条里的文字，返回 [(文字, 置信度)]。

    HUD 条很宽（约 1200×90），如果放大反而更慢；直接交给引擎，
    引擎侧已限制长边 960，识别一次约 0.3–0.6 秒。
    """
    import ocr_engine
    if img is None or img.size == 0:
        return []
    try:
        return ocr_engine.read(img)
    except Exception:
        return []


def is_in_match(img=None, lines=None, debug_log=None):
    """判断当前是否在局内：能看到回合倒计时（0:00–9:59）且附近有比分数字。

    终局比分（如 13:10）是两位分钟，不会被当成倒计时。
    """
    if lines is None:
        if img is None:
            img = grab_hud()
        lines = hud_lines(img)
    texts = [t for t, s in lines if s > 0.5]
    good_timer = False
    for t in texts:
        m = TIMER_RE.search(t)
        if m:
            mm = re.match(r"[0-9]", m.group(0))
            if mm and int(mm.group(0)) <= 9:
                good_timer = True
                break
    nums = sum(1 for t in texts if NUM_RE.match(t.strip()))
    if debug_log:
        try:
            import time as _t
            with open(debug_log, "a", encoding="utf-8") as f:
                f.write(f"{_t.strftime('%H:%M:%S')} timer={good_timer} nums={nums} texts={texts}\n")
        except Exception:
            pass
    return good_timer and nums >= 1


class MatchWatcher:
    """轮询判断在不在局内；不在局内连续 miss_limit 次才算结束。"""

    def __init__(self, interval=3.0, miss_limit=3, log=None, debug_log=None):
        self.interval = interval
        self.miss_limit = miss_limit
        self.log = log or (lambda m: None)
        self.debug_log = debug_log
        self.in_match = False
        self._miss = 0
        self._stop = False

    def poll(self):
        """返回 'started' / 'ended' / None。"""
        ok = is_in_match(debug_log=self.debug_log)
        if ok:
            self._miss = 0
            if not self.in_match:
                self.in_match = True
                return "started"
            return None
        if self.in_match:
            self._miss += 1
            if self._miss >= self.miss_limit:
                self.in_match = False
                self._miss = 0
                return "ended"
        return None
