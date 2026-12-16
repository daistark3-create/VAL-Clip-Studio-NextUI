# -*- coding: utf-8 -*-
"""launcher_ocr.py —— 自动从"无畏契约登录器"抓取赛后战绩（RapidOCR 版）。

流程：
  1. 找到登录器窗口（托盘里也存在，min=True）
  2. WM_SYSCOMMAND + SC_RESTORE 还原（普通 ShowWindow 无效，CEF 会自己缩回）
  3. 截屏 → RapidOCR 识别 → 严格解析（带校验，可疑字段标出来）
  4. WM_SYSCOMMAND + SC_MINIMIZE 缩回托盘
  5. 截图保留在 _captures/ 下（最多 20 张），识别不确定时供人工核对

注意：ACE 会拦截发往登录器的合成点击（SetCursorPos 返回 False），
      所以这里不自动点标签页；用户手动停在「记分板」页即可。
"""
from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes

import cv2
import numpy as np
from PIL import ImageGrab

import ocr_engine

BASE = os.path.dirname(os.path.abspath(__file__))
CAPTURE_DIR = os.path.join(BASE, "_captures")
LAUNCHER_TITLE = "无畏契约登录器"
MAX_CAPTURES = 20

USER32 = ctypes.windll.user32
WM_SYSCOMMAND = 0x0112
SC_RESTORE = 0xF120
SC_MINIMIZE = 0xF020
SW_RESTORE = 9


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def _enum_windows():
    handles = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        USER32.GetWindowTextW(hwnd, buf, 256)
        handles.append((hwnd, buf.value))
        return True

    USER32.EnumWindows(EnumProc(cb), 0)
    return handles


def find_launcher():
    for hwnd, title in _enum_windows():
        if title == LAUNCHER_TITLE:
            return hwnd
    return None


def is_minimized(hwnd):
    return bool(USER32.IsIconic(hwnd))


def restore(hwnd):
    USER32.SendMessageW(hwnd, WM_SYSCOMMAND, SC_RESTORE, 0)


def minimize(hwnd):
    USER32.SendMessageW(hwnd, WM_SYSCOMMAND, SC_MINIMIZE, 0)


def get_rect(hwnd):
    r = RECT()
    USER32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def bring_front(hwnd):
    USER32.ShowWindow(hwnd, SW_RESTORE)
    USER32.BringWindowToTop(hwnd)
    USER32.SetForegroundWindow(hwnd)
    time.sleep(0.35)


def click(x, y):
    """合成点击。返回 True=光标确实移动过；False=被 ACE 拦截。"""
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    before = POINT()
    USER32.GetCursorPos(ctypes.byref(before))
    if not USER32.SetCursorPos(int(x), int(y)):
        return False
    time.sleep(0.08)
    after = POINT()
    USER32.GetCursorPos(ctypes.byref(after))
    moved = (after.x, after.y) != (before.x, before.y)
    USER32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.06)
    USER32.mouse_event(0x0004, 0, 0, 0, 0)
    return moved


def grab(hwnd):
    """截取窗口内容（屏幕拷贝），返回 numpy BGR。"""
    x, y, w, h = get_rect(hwnd)
    img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def save_capture(img):
    """保存截图供人工核对，只留最近 MAX_CAPTURES 张。"""
    try:
        os.makedirs(CAPTURE_DIR, exist_ok=True)
        path = os.path.join(CAPTURE_DIR, time.strftime("board_%Y%m%d_%H%M%S.png"))
        cv2.imencode(".png", img)[1].tofile(path)
        files = sorted(f for f in os.listdir(CAPTURE_DIR) if f.endswith(".png"))
        for old in files[:-MAX_CAPTURES]:
            try:
                os.remove(os.path.join(CAPTURE_DIR, old))
            except OSError:
                pass
        return path
    except Exception:
        return ""


# ---------------- 解析 ----------------

NUM = r"(\d{1,3}(?:[.,]\d{1,3})?)"


def _pct(lines, label):
    """在若干行里找 '<label> 12.34%'，返回 (值, 置信度)。"""
    for text, score in lines:
        m = re.search(label + r"\s*" + NUM + r"\s*[%％]", text)
        if m:
            try:
                return float(m.group(1).replace(",", ".")), score
            except ValueError:
                pass
    return None, 0.0


def parse(lines):
    """lines: [(文字, 置信度)]。返回 (stats, uncertain)。

    校验规则（参考 EVO「数据可信优先」）：
      * 百分比必须在 0–100
      * 头/身/腿三项合计应在 100 附近（±3）
      * 小数点被吞掉的（如 "3421%"）按两位小数还原
    """
    stats = {}
    uncertain = []

    for text, score in lines:
        m = re.search(r"我方\s*(\d{1,2})", text)
        if m:
            stats["score_us"] = int(m.group(1))
        m = re.search(r"敌方\s*(\d{1,2})", text)
        if m:
            stats["score_them"] = int(m.group(1))
        m = re.search(r"时长[：:]\s*(\d{1,3})\s*分\s*(\d{1,2})\s*秒", text)
        if m:
            stats["duration"] = f"{m.group(1)}分{m.group(2)}秒"

    if "score_us" in stats and "score_them" in stats:
        stats["score"] = f"{stats.pop('score_us')}:{stats.pop('score_them')}"

    for text, score in lines:
        m = re.fullmatch(r"\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})\s*", text)
        if m:
            k, d, a = (int(m.group(i)) for i in (1, 2, 3))
            if all(0 <= v <= 99 for v in (k, d, a)):
                stats["k"], stats["d"], stats["a"] = k, d, a
                if score < 0.85:
                    uncertain.append("K/D/A")
                break

    for label, key in (("头部", "hs"), ("身体", "body"), ("腿部", "legs")):
        v, score = _pct(lines, label)
        if v is None:
            continue
        if v > 100 and v < 10000:      # 小数点被吞掉的情况："3421" → 34.21
            v = round(v / 100.0, 2)
        if 0 <= v <= 100:
            stats[key] = v
            if score < 0.85:
                uncertain.append(label)
        else:
            uncertain.append(label)

    if stats.get("hs") is not None and stats.get("body") is not None and stats.get("legs") is not None:
        total = stats["hs"] + stats["body"] + stats["legs"]
        if abs(total - 100) > 3:
            for key in ("hs", "body", "legs"):
                if key not in uncertain:
                    uncertain.append({"hs": "头部", "body": "身体", "legs": "腿部"}[key])

    for text, score in lines:
        m = re.search(r"率先击败\D{0,8}(\d{1,2})", text)
        if m:
            stats["fb"] = int(m.group(1))
        m = re.search(r"回合伤害\D{0,8}(\d{1,4})", text)
        if m:
            stats["adr"] = int(m.group(1))

    return stats, uncertain


def capture_match(progress=None):
    """完整流程。返回 (stats_dict, log_lines, ok)。stats 里含 _uncertain 与 _shot。"""
    logs = []

    def log(msg):
        logs.append(msg)
        if progress:
            try:
                progress(msg)
            except Exception:
                pass

    hwnd = find_launcher()
    if not hwnd:
        return {}, logs, False
    log(f"找到登录器窗口: {hwnd}（最小化={is_minimized(hwnd)}）")

    was_min = is_minimized(hwnd)
    restore(hwnd)
    time.sleep(1.0)
    bring_front(hwnd)
    time.sleep(0.5)

    img = grab(hwnd)
    log(f"截图 {img.shape[1]}x{img.shape[0]}")
    shot = save_capture(img)
    if shot:
        log(f"截图已保留：{os.path.basename(shot)}")

    t0 = time.time()
    try:
        lines = ocr_engine.read(img)
    except Exception as exc:
        log(f"识别失败：{exc}")
        if was_min:
            minimize(hwnd)
        return {}, logs, False
    log(f"识别 {len(lines)} 行，用时 {time.time() - t0:.1f}s")

    stats, uncertain = parse(lines)
    stats["_uncertain"] = uncertain
    stats["_shot"] = shot
    log(f"解析结果：{ {k: v for k, v in stats.items() if not k.startswith('_')} }")
    if uncertain:
        log("待确认：" + "、".join(uncertain))

    if was_min:
        minimize(hwnd)
        time.sleep(0.4)
        log(f"已缩回托盘（min={is_minimized(hwnd)}）")

    return stats, logs, bool(stats)
